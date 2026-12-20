"""Trace 观测查看器的定向测试。

覆盖四件事：
1. 失败可见性：声明式失败与工具失败都必须进入事件；
2. 节点状态可见：状态机转换与拒绝都产生非 span 事件；
3. 隐私红线：用户消息、地点身份、坐标不得进入存储与接口；
4. 契约不变：observability_summary() 的 node/llm/tool 口径不受影响。
"""

import json
import sqlite3
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.agents.run_state import AgentRunState
from app.api.routes import observability
from app.config import settings
from app.services.run_trace import (
    RunTrace,
    bind_run_trace,
    observed_span,
)
from app.services.trace_registry import (
    TraceStore,
    project_event,
    reset_trace_store_for_tests,
)
from app.services.trace_viewer_access import (
    TraceViewerAccessError,
    authorize_trace_viewer_access,
)


class _TempStoreMixin(unittest.TestCase):
    def setUp(self):
        reset_trace_store_for_tests()
        self._tmp = tempfile.TemporaryDirectory()
        self.db_path = Path(self._tmp.name) / "trace_viewer.db"
        # 默认关闭自动归档，让每个测试对归档时机有完全控制；
        # 自动归档行为由 TraceArchiveAutoTests 单独断言。
        self.store = TraceStore(
            self.db_path,
            max_runs=1000,
            auto_archive_enabled=False,
        )

    def tearDown(self):
        self.store.close()
        reset_trace_store_for_tests()
        self._tmp.cleanup()


class ToolErrorTaxonomyTests(unittest.TestCase):
    """第二批：安全子分类只细化观测，不改变对外错误码。"""

    def test_status_codes_map_to_safe_details(self):
        from app.services.tool_gateway import (
            TOOL_DETAIL_AUTH_REJECTED,
            TOOL_DETAIL_ENDPOINT_NOT_FOUND,
            TOOL_DETAIL_HTTP_STATUS_ERROR,
            TOOL_DETAIL_PROVIDER_UNAVAILABLE,
            TOOL_DETAIL_RATE_LIMITED,
            classify_http_status,
        )

        self.assertEqual(classify_http_status(401), TOOL_DETAIL_AUTH_REJECTED)
        self.assertEqual(classify_http_status(403), TOOL_DETAIL_AUTH_REJECTED)
        self.assertEqual(classify_http_status(404), TOOL_DETAIL_ENDPOINT_NOT_FOUND)
        self.assertEqual(classify_http_status(429), TOOL_DETAIL_RATE_LIMITED)
        self.assertEqual(classify_http_status(503), TOOL_DETAIL_PROVIDER_UNAVAILABLE)
        self.assertEqual(classify_http_status(418), TOOL_DETAIL_HTTP_STATUS_ERROR)

    def test_transport_exception_types_are_classified_by_type_only(self):
        from app.services.tool_gateway import (
            TOOL_DETAIL_CONNECT_TIMEOUT,
            TOOL_DETAIL_DNS_FAILURE,
            TOOL_DETAIL_READ_TIMEOUT,
            classify_transport_exception,
        )

        class ConnectTimeout(Exception):
            pass

        class ReadTimeout(Exception):
            pass

        class ConnectError(Exception):
            pass

        class Unrelated(Exception):
            pass

        self.assertEqual(
            classify_transport_exception(ConnectTimeout("x")),
            TOOL_DETAIL_CONNECT_TIMEOUT,
        )
        self.assertEqual(
            classify_transport_exception(ReadTimeout("x")),
            TOOL_DETAIL_READ_TIMEOUT,
        )
        self.assertEqual(
            classify_transport_exception(ConnectError("x")),
            TOOL_DETAIL_DNS_FAILURE,
        )
        self.assertIsNone(classify_transport_exception(Unrelated("x")))

    def test_arbitrary_text_is_not_accepted_as_a_detail(self):
        """调用方不能把自由文本塞进 detail——否则它会随观测存储落盘。"""
        from app.services.tool_gateway import (
            ToolOperationError,
            normalize_error_detail,
        )

        self.assertIsNone(
            normalize_error_detail(
                "https://restapi.amap.com/v3/place/text?key=SECRET&keywords=玄武湖"
            )
        )
        self.assertIsNone(normalize_error_detail("some free text"))
        self.assertIsNone(normalize_error_detail(""))
        self.assertEqual(normalize_error_detail("READ_TIMEOUT"), "READ_TIMEOUT")

        error = ToolOperationError(
            "TOOL_UNAVAILABLE",
            retryable=True,
            detail="https://example.com?key=SECRET",
        )
        self.assertIsNone(error.detail)
        # 对外错误码不受 detail 影响
        self.assertEqual(error.error_code, "TOOL_UNAVAILABLE")
        self.assertTrue(error.retryable)

    def test_span_records_detail_without_leaking_exception_text(self):
        """回归：异常消息里的 URL 与 Key 绝不能进入 Trace。"""
        from app.services.tool_gateway import (
            ToolGateway,
            ToolCall,
            ToolOperationError,
            ToolPolicy,
        )

        trace = RunTrace(log_events=False)
        gateway = ToolGateway()
        leaky = "https://restapi.amap.com/v3/place/text?key=AMAP-SECRET-KEY&keywords=玄武湖"

        class FakeResponse:
            status_code = 429

        class RateLimited(Exception):
            pass

        def fail(_timeout):
            from app.services.tool_gateway import classify_transport_exception

            exc = ToolOperationError(
                "TOOL_UNAVAILABLE",
                retryable=True,
                detail=classify_transport_exception(FakeResponse()) or "RATE_LIMITED",
            )
            # 异常文本携带敏感 URL，但只有类型/状态码允许参与分类
            raise ToolOperationError(
                exc.error_code,
                retryable=exc.retryable,
                detail="RATE_LIMITED",
            ) from RateLimited(leaky)

        with bind_run_trace(trace):
            result = gateway.execute(
                ToolCall("amap", "rest", "search_poi"),
                ToolPolicy(timeout_seconds=3.0),
                fail,
            )

        completed = [
            event
            for event in trace.snapshot()
            if event["event"] == "span_completed"
        ][0]
        self.assertEqual(completed["status"], "error")
        self.assertEqual(completed["error_code"], "TOOL_UNAVAILABLE")
        self.assertEqual(completed["metadata"]["tool_error_detail"], "RATE_LIMITED")
        self.assertEqual(result.error_code, "TOOL_UNAVAILABLE")

        serialized = str(trace.snapshot())
        self.assertNotIn("AMAP-SECRET-KEY", serialized)
        self.assertNotIn("玄武湖", serialized)
        self.assertNotIn("restapi.amap.com", serialized)

    def test_detail_histogram_is_exposed_by_derived(self):
        derived = observability.build_derived(
            {"run": {"run_id": "run-1"}},
            [
                {
                    "sequence": 1,
                    "event": "span_completed",
                    "component": "tool.amap.rest.search_poi",
                    "status": "error",
                    "error_code": "TOOL_UNAVAILABLE",
                    "duration_ms": 187.0,
                    "metadata": {
                        "provider": "amap",
                        "operation": "search_poi",
                        "tool_error_detail": "READ_TIMEOUT",
                    },
                },
                {
                    "sequence": 2,
                    "event": "span_completed",
                    "component": "tool.amap.rest.search_poi",
                    "status": "error",
                    "error_code": "TOOL_UNAVAILABLE",
                    "duration_ms": 204.0,
                    "metadata": {
                        "provider": "amap",
                        "operation": "search_poi",
                        "tool_error_detail": "CONNECT_TIMEOUT",
                    },
                },
            ],
        )

        self.assertEqual(derived["error_code_histogram"], {"TOOL_UNAVAILABLE": 2})
        self.assertEqual(
            derived["error_detail_histogram"],
            {"READ_TIMEOUT": 1, "CONNECT_TIMEOUT": 1},
        )
        self.assertEqual(
            derived["failed_provider_operations"]["amap"]["search_poi"], 2
        )


    def test_provider_error_code_is_extracted_only_when_well_formed(self):
        """供应商错误码只在整体符合形状时保留；含用户内容的文本一律丢弃。"""
        from app.services.tool_gateway import extract_provider_code

        accepted = {
            "INVALID_USER_KEY": "INVALID_USER_KEY",
            "CUQPS_HAS_EXCEEDED_THE_LIMIT": "CUQPS_HAS_EXCEEDED_THE_LIMIT",
            "DAILY_QUERY_OVER_LIMIT": "DAILY_QUERY_OVER_LIMIT",
            "  INVALID_USER_KEY  ": "INVALID_USER_KEY",
        }
        for raw, expected in accepted.items():
            with self.subTest(raw=raw):
                self.assertEqual(extract_provider_code(raw), expected)

        # 这些是高德可能回显请求参数的情形，绝不能进入 Trace
        rejected = [
            "INVALID_USER_KEY，关键词=玄武湖",
            "keywords=玄武湖&city=南京",
            "玄武湖",
            "https://restapi.amap.com/v3/place/text?key=SECRET",
            "invalid_user_key",
            "INVALID-USER-KEY",
            "A" * 60,
            "",
            None,
            123,
        ]
        for raw in rejected:
            with self.subTest(raw=raw):
                self.assertIsNone(extract_provider_code(raw))

    def test_provider_code_takes_precedence_over_generic_detail(self):
        from app.services.tool_gateway import (
            ToolOperationError,
            resolve_error_detail,
        )

        self.assertEqual(
            resolve_error_detail(
                provider_code="INVALID_USER_KEY",
                detail="PROVIDER_REJECTED",
            ),
            "INVALID_USER_KEY",
        )
        # 供应商码不可用时回落到通用子分类
        self.assertEqual(
            resolve_error_detail(provider_code="玄武湖", detail="PROVIDER_REJECTED"),
            "PROVIDER_REJECTED",
        )
        # 两者都不可用则不留 detail
        self.assertIsNone(
            resolve_error_detail(provider_code="任意文本", detail="free text")
        )

        error = ToolOperationError(
            "TOOL_PROVIDER_REJECTED",
            retryable=False,
            detail="PROVIDER_REJECTED",
            provider_code="CUQPS_HAS_EXCEEDED_THE_LIMIT",
        )
        self.assertEqual(error.detail, "CUQPS_HAS_EXCEEDED_THE_LIMIT")
        self.assertEqual(error.error_code, "TOOL_PROVIDER_REJECTED")

    def test_provider_code_reaches_the_span_and_survives_storage(self):
        """端到端：供应商码要能穿过 span → 派生统计，且不泄漏关键词。"""
        from app.services.tool_gateway import (
            ToolCall,
            ToolGateway,
            ToolOperationError,
            ToolPolicy,
        )

        trace = RunTrace(log_events=False)
        gateway = ToolGateway()

        def fail(_timeout):
            raise ToolOperationError(
                "TOOL_PROVIDER_REJECTED",
                retryable=False,
                detail="PROVIDER_REJECTED",
                provider_code="CUQPS_HAS_EXCEEDED_THE_LIMIT",
            )

        with bind_run_trace(trace):
            gateway.execute(
                ToolCall("amap", "rest", "search_poi"),
                ToolPolicy(timeout_seconds=3.0),
                fail,
            )

        completed = [
            event
            for event in trace.snapshot()
            if event["event"] == "span_completed"
        ][0]
        self.assertEqual(completed["error_code"], "TOOL_PROVIDER_REJECTED")
        self.assertEqual(
            completed["metadata"]["tool_error_detail"],
            "CUQPS_HAS_EXCEEDED_THE_LIMIT",
        )

        derived = observability.build_derived(
            {"run": {"run_id": "run-1"}},
            [{**completed, "duration_ms": 89.6}],
        )
        self.assertEqual(
            derived["error_detail_histogram"],
            {"CUQPS_HAS_EXCEEDED_THE_LIMIT": 1},
        )

    def test_echoed_keywords_in_provider_info_never_reach_storage(self):
        """回归：高德回显关键词时，落库内容里不能出现它。"""
        from app.services.tool_gateway import (
            ToolCall,
            ToolGateway,
            ToolOperationError,
            ToolPolicy,
        )

        trace = RunTrace(log_events=False)
        gateway = ToolGateway()

        def fail(_timeout):
            raise ToolOperationError(
                "TOOL_PROVIDER_REJECTED",
                retryable=False,
                detail="PROVIDER_REJECTED",
                # 高德把请求参数拼进 info 的情形
                provider_code="INVALID_USER_KEY，keywords=玄武湖&city=南京",
            )

        with bind_run_trace(trace):
            gateway.execute(
                ToolCall("amap", "rest", "search_poi"),
                ToolPolicy(timeout_seconds=3.0),
                fail,
            )

        completed = [
            event
            for event in trace.snapshot()
            if event["event"] == "span_completed"
        ][0]
        # 过滤后回落到通用子分类，而不是把整段文本留下
        self.assertEqual(
            completed["metadata"]["tool_error_detail"], "PROVIDER_REJECTED"
        )
        serialized = str(trace.snapshot())
        self.assertNotIn("玄武湖", serialized)
        self.assertNotIn("南京", serialized)

        stored = project_event(completed)
        self.assertNotIn("玄武湖", str(stored))


class SpanFailureVisibilityTests(unittest.TestCase):
    def test_declared_error_code_marks_span_failed(self):
        trace = RunTrace(log_events=False)

        with bind_run_trace(trace):
            with observed_span("tool.amap.rest.search_poi", kind="tool") as details:
                details.update(
                    {
                        "outcome": "error",
                        "error_code": "TOOL_UNAVAILABLE",
                        "retryable": True,
                    }
                )

        completed = [
            event
            for event in trace.snapshot()
            if event["event"] == "span_completed"
        ][0]
        self.assertEqual(completed["status"], "error")
        self.assertEqual(completed["error_code"], "TOOL_UNAVAILABLE")

    def test_successful_span_stays_ok_and_exception_semantics_unchanged(self):
        trace = RunTrace(log_events=False)

        with bind_run_trace(trace):
            with observed_span("tool.amap.rest.search_poi", kind="tool") as details:
                details.update({"outcome": "success", "retryable": False})

        completed = trace.snapshot()[-1]
        self.assertEqual(completed["status"], "ok")
        self.assertNotIn("error_code", completed)

        with self.assertRaisesRegex(RuntimeError, "boom"):
            with bind_run_trace(trace):
                with observed_span("planner.failure"):
                    raise RuntimeError("boom")
        self.assertEqual(trace.snapshot()[-1]["error_code"], "RuntimeError")

    def test_observability_summary_contract_is_unchanged(self):
        """新增失败可见性不得改变 node/llm/tool 与 retry 口径。"""
        trace = RunTrace(log_events=False)

        with bind_run_trace(trace):
            with observed_span("planner.context", kind="node"):
                pass
            with observed_span("tool.amap.rest.search_poi", kind="tool") as details:
                details.update(
                    {
                        "error_code": "TOOL_UNAVAILABLE",
                        "observed_retries": 0,
                    }
                )

        summary = trace.observability_summary()
        self.assertEqual(summary["node"]["call_count"], 1)
        self.assertEqual(summary["tool"]["call_count"], 1)
        self.assertEqual(summary["llm"]["call_count"], 0)
        self.assertEqual(summary["tool"]["error_count"], 1)
        self.assertEqual(summary["observed_retry_count"], 0)


class NodeStateVisibilityTests(unittest.TestCase):
    def test_state_machine_transitions_are_observable(self):
        events = []
        state = AgentRunState.create(
            run_id="run-node-state",
            request={"execution_mode": "agent"},
        )
        state.set_observer(events.append)

        state.mark_running()
        state.mark_node_started("intent_resolution")
        state.mark_node_completed("intent_resolution")
        state.mark_node_started("context_collection")
        state.mark_node_completed("context_collection")
        state.mark_success({"plan_id": "plan-1"})

        names = [event["event"] for event in events]
        self.assertEqual(
            names,
            [
                "run_state_changed",
                "node_started",
                "node_completed",
                "node_started",
                "node_completed",
                "run_state_changed",
            ],
        )
        self.assertEqual(events[1]["metadata"]["node"], "intent_resolution")
        self.assertEqual(events[1]["metadata"]["node_index"], 1)
        self.assertEqual(events[1]["metadata"]["node_total"], 5)
        self.assertEqual(events[-1]["status"], "success")
        self.assertEqual(
            events[-1]["metadata"]["completed_nodes"],
            ["intent_resolution", "context_collection"],
        )

    def test_rejected_transition_is_observable(self):
        events = []
        state = AgentRunState.create(
            run_id="run-rejected",
            request={"execution_mode": "fast"},
        )
        state.set_observer(events.append)
        state.mark_running()

        with self.assertRaises(RuntimeError):
            state.mark_node_started("poi_grounding")

        rejected = [event for event in events if event["event"] == "node_rejected"]
        self.assertEqual(len(rejected), 1)
        self.assertEqual(rejected[0]["error_code"], "NODE_MODE_NOT_SUPPORTED")
        self.assertEqual(rejected[0]["status"], "error")
        self.assertEqual(rejected[0]["metadata"]["node"], "poi_grounding")

    def test_observer_failure_never_breaks_the_state_machine(self):
        def broken_observer(_event):
            raise RuntimeError("observer is broken")

        state = AgentRunState.create(
            run_id="run-broken-observer",
            request={"execution_mode": "fast"},
        )
        state.set_observer(broken_observer)
        state.mark_running()
        state.mark_node_started("intent_resolution")
        state.mark_node_completed("intent_resolution")

        self.assertEqual(state.status, "running")
        self.assertEqual(state.completed_nodes, ["intent_resolution"])

    def test_node_events_do_not_change_node_span_counts(self):
        """节点生命周期事件不是 span，不进入 node/llm/tool 计数。"""
        trace = RunTrace(log_events=False)
        state = AgentRunState.create(
            run_id="run-counts",
            request={"execution_mode": "fast"},
        )

        def observer(event):
            trace.emit(
                event["event"],
                event["component"],
                status=event.get("status", "ok"),
                error_code=event.get("error_code"),
                metadata=event["metadata"],
            )

        state.set_observer(observer)
        state.mark_running()
        state.mark_node_started("intent_resolution")
        state.mark_node_completed("intent_resolution")
        state.mark_success({"plan_id": "plan-counts"})

        summary = trace.observability_summary()
        self.assertEqual(summary["node"]["call_count"], 0)
        self.assertEqual(summary["llm"]["call_count"], 0)
        self.assertEqual(summary["tool"]["call_count"], 0)


class RegistryProjectionTests(unittest.TestCase):
    def test_unknown_event_and_metadata_keys_are_dropped(self):
        stored = project_event(
            {
                "run_id": "run-1",
                "sequence": 3,
                "event": "node_completed",
                "component": "run_state",
                "status": "ok",
                "metadata": {
                    "node": "validation",
                    "brand_new_field": "value",
                    "poi_name": "某电影院",
                },
            }
        )

        self.assertEqual(stored["event"], "node_completed")
        self.assertEqual(stored["metadata"], {"node": "validation"})

    def test_disallowed_event_family_is_rejected(self):
        self.assertIsNone(
            project_event(
                {
                    "run_id": "run-1",
                    "event": "some_future_event",
                    "component": "x",
                    "status": "ok",
                }
            )
        )

    def test_user_content_and_place_identity_never_reach_storage(self):
        """回归：即使上游把敏感值塞进允许的键，也不得原样落库。"""
        stored = project_event(
            {
                "run_id": "run-1",
                "event": "span_completed",
                "component": "planner.context",
                "status": "ok",
                "metadata": {
                    "message": "带爸妈去玄武湖，我手机 13800138000",
                    "provider": "amap",
                    "reason_code": "某烧烤店\u0000坐标 32.06,118.79 很长的一段文本" * 4,
                },
            }
        )

        serialized = str(stored)
        self.assertNotIn("13800138000", serialized)
        self.assertNotIn("玄武湖", serialized)
        self.assertNotIn("烧烤店", serialized)
        self.assertEqual(stored["metadata"]["provider"], "amap")

    def test_long_or_multiline_values_are_dropped(self):
        stored = project_event(
            {
                "run_id": "run-1",
                "event": "span_completed",
                "component": "planner.context",
                "status": "ok",
                "metadata": {"reason_code": "line one\nline two"},
            }
        )
        self.assertIsNone(stored.get("metadata"))


class TraceStoreTests(_TempStoreMixin):
    def test_events_and_summary_are_persisted(self):
        trace = RunTrace(run_id="run-persist", event_sink=self.store.publish)
        trace.emit(
            "run_started",
            "api.activity.plan",
            metadata={"execution_mode": "agent"},
        )
        with bind_run_trace(trace):
            with observed_span("planner.validator", kind="node"):
                pass
        trace.emit(
            "planner_quality_checked",
            "planner.validator",
            status="error",
            error_code="hard_requirement",
            metadata={"passed": False, "score": 82, "issue_count": 1},
        )
        trace.finalize()

        self.assertTrue(self.store.flush())

        runs = self.store.list_runs()
        self.assertEqual(len(runs), 1)
        self.assertEqual(runs[0]["run_id"], "run-persist")
        self.assertEqual(runs[0]["execution_mode"], "agent")
        self.assertEqual(runs[0]["error_count"], 1)
        self.assertGreaterEqual(runs[0]["event_count"], 4)

        detail = self.store.get_run("run-persist")
        self.assertIsNotNone(detail)
        quality = [
            event
            for event in detail["events"]
            if event["event"] == "planner_quality_checked"
        ]
        self.assertEqual(len(quality), 1)
        self.assertEqual(quality[0]["error_code"], "hard_requirement")
        self.assertEqual(quality[0]["metadata"]["score"], 82)

    def test_incremental_read_returns_only_newer_events(self):
        trace = RunTrace(run_id="run-incremental", event_sink=self.store.publish)
        for index in range(3):
            trace.emit("planner_progress", "planner", metadata={"step": index})
        self.assertTrue(self.store.flush())

        tail = self.store.get_events_after("run-incremental", after_sequence=1)
        self.assertEqual([event["sequence"] for event in tail], [2, 3])

    def test_run_limit_archives_instead_of_deleting(self):
        # 上限设为 5，写入 7 次运行，因此有 2 次超限需要归档
        self.store.close()
        self.store = TraceStore(
            self.db_path,
            max_runs=5,
            auto_archive_enabled=False,
        )
        self._seed_archivable_runs()

        archived = self.store.archive_runs(export=False)
        self.assertEqual(archived, 2)
        visible = self.store.list_runs(limit=50)
        self.assertEqual(len(visible), 5)

        # 归档不是删除：原始行仍在，只是不再出现在默认列表里。
        with self.store._connect() as connection:
            total = connection.execute(
                "SELECT COUNT(*) FROM trace_runs"
            ).fetchone()[0]
        self.assertEqual(total, 7)

    def _seed_archivable_runs(self):
        for index in range(7):
            trace = RunTrace(
                run_id=f"run-archive-{index}",
                log_events=False,
                event_sink=self.store.publish,
            )
            trace.emit(
                "run_completed",
                "api.activity.plan",
                plan_id=f"plan-{index}",
                metadata={"execution_mode": "fast"},
            )
            trace.finalize()
        self.assertTrue(self.store.flush())


class TraceArchiveTests(_TempStoreMixin):
    """第三批：归档与保留策略（显式调用，上限给得很大以避免自动归档干扰）。"""

    def setUp(self):
        super().setUp()
        self.archive_path = Path(self._tmp.name) / "trace-archive.jsonl"
        self.store.close()
        self.store = TraceStore(
            self.db_path,
            max_runs=3,
            auto_archive_enabled=False,
            archive_path=self.archive_path,
        )

    def _seed(self, count: int):
        for index in range(count):
            trace = RunTrace(
                run_id=f"run-{index}",
                log_events=False,
                event_sink=self.store.publish,
            )
            trace.emit(
                "run_started",
                "api.activity.plan",
                metadata={"execution_mode": "fast"},
            )
            trace.emit(
                "node_started",
                "run_state",
                metadata={"node": "intent_resolution"},
            )
            trace.emit(
                "planner_quality_checked",
                "planner.validator",
                status="error",
                error_code="scenario_match",
                metadata={"passed": False, "score": 82},
            )
            trace.finalize(status="error")
        self.assertTrue(self.store.flush())

    def test_archived_runs_are_exported_with_full_events(self):
        self._seed(5)
        archived = self.store.archive_runs(export=True)
        self.assertEqual(archived, 2)

        self.assertTrue(self.archive_path.exists())
        lines = [
            json.loads(line)
            for line in self.archive_path.read_text(encoding="utf-8").splitlines()
            if line.strip()
        ]
        self.assertEqual(len(lines), 2)
        payload = lines[0]
        # 导出格式：run 摘要字段平铺 + 全部事件，便于离线检索
        self.assertEqual(payload["run_id"], "run-0")
        self.assertEqual(payload["status"], "error")
        self.assertIn("events", payload)
        self.assertTrue(payload["archived_at"])
        # 事件明细完整保留，仍可检索出失败与质检结论
        events = payload["events"]
        self.assertTrue(
            any(event["event"] == "planner_quality_checked" for event in events)
        )
        self.assertTrue(any(event["event"] == "node_started" for event in events))

    def test_archived_runs_leave_the_default_list_but_stay_in_the_table(self):
        self._seed(5)
        self.store.archive_runs(export=False)

        self.assertEqual(len(self.store.list_runs(limit=50)), 3)
        with self.store._connect() as connection:
            archived_count = connection.execute(
                "SELECT COUNT(*) FROM trace_runs WHERE archived_at IS NOT NULL"
            ).fetchone()[0]
            event_count = connection.execute(
                "SELECT COUNT(*) FROM trace_events"
            ).fetchone()[0]
        self.assertEqual(archived_count, 2)
        # 归档不删除事件：5 次运行 × 4 条事件（run_started/node_started/quality/run_finalized）
        self.assertEqual(event_count, 20)

    def test_archived_runs_are_still_readable_by_run_id_and_by_explicit_flag(self):
        self._seed(5)
        self.store.archive_runs(export=False)

        # 默认列表隐去归档运行
        self.assertEqual(len(self.store.list_runs(limit=50)), 3)
        # 显式请求可看到，并带 archived 标记
        everything = self.store.list_runs(limit=50, include_archived=True)
        self.assertEqual(len(everything), 5)
        self.assertEqual(sum(1 for run in everything if run["archived"]), 2)
        # 按 run_id 仍能打开归档运行，事件没有丢
        archived_id = next(run["run_id"] for run in everything if run["archived"])
        self.assertIsNotNone(self.store.get_run(archived_id))

    def test_export_disabled_still_marks_archive_and_creates_no_file(self):
        self._seed(5)
        archived = self.store.archive_runs(export=False)

        self.assertEqual(archived, 2)
        self.assertFalse(self.archive_path.exists())
        self.assertEqual(len(self.store.list_runs(limit=50)), 3)

    def test_delete_runs_is_explicit_and_targeted(self):
        """精确删除只作用于给定 run_id，不影响其它运行；不参与任何自动轮转。"""
        self._seed(3)
        runs = self.store.list_runs(limit=10)
        self.assertEqual(len(runs), 3)

        target = runs[0]["run_id"]
        deleted = self.store.delete_runs([target])
        self.assertEqual(deleted, 1)
        remaining = [run["run_id"] for run in self.store.list_runs(limit=10)]
        self.assertEqual(len(remaining), 2)
        self.assertNotIn(target, remaining)
        self.assertIsNone(self.store.get_run(target))
        # 事件也应一并删除，不留孤儿
        with self.store._connect() as connection:
            orphans = connection.execute(
                "SELECT COUNT(*) FROM trace_events WHERE run_id = ?",
                (target,),
            ).fetchone()[0]
        self.assertEqual(orphans, 0)

        # 未知 run_id 是空操作；空输入不报错
        self.assertEqual(self.store.delete_runs(["does-not-exist"]), 0)
        self.assertEqual(self.store.delete_runs([]), 0)
        self.assertEqual(len(self.store.list_runs(limit=10)), 2)

    def test_purge_is_explicit_and_only_touches_archived_runs(self):
        self._seed(5)
        self.store.archive_runs(export=False)

        purged = self.store.purge_archived_runs()
        self.assertEqual(purged, 2)
        with self.store._connect() as connection:
            remaining = connection.execute(
                "SELECT COUNT(*) FROM trace_runs"
            ).fetchone()[0]
        self.assertEqual(remaining, 3)

        # 没有归档记录时再清理是空操作，不会误删在保留期内的运行
        self.assertEqual(self.store.purge_archived_runs(), 0)


class TraceArchiveAutoTests(_TempStoreMixin):
    """收尾时的自动归档：只投递请求，实际归档在写线程内完成。"""

    def setUp(self):
        super().setUp()
        self.archive_path = Path(self._tmp.name) / "trace-archive.jsonl"
        self.store.close()
        self.store = TraceStore(
            self.db_path,
            max_runs=3,
            archive_path=self.archive_path,
        )

    def _seed(self, count: int):
        for index in range(count):
            trace = RunTrace(
                run_id=f"auto-{index}",
                log_events=False,
                event_sink=self.store.publish,
            )
            trace.emit(
                "run_completed",
                "api.activity.plan",
                metadata={"execution_mode": "fast"},
            )
            trace.finalize()

    def test_finalize_triggers_archive_without_blocking(self):
        self._seed(6)
        self.assertTrue(self.store.flush(timeout=10))

        for _ in range(60):
            if len(self.store.list_runs(limit=50)) <= 3:
                break
            time.sleep(0.05)
        self.assertEqual(len(self.store.list_runs(limit=50)), 3)

    def test_archive_file_is_written_by_the_automatic_path(self):
        self._seed(4)
        self.assertTrue(self.store.flush(timeout=10))
        for _ in range(60):
            if self.archive_path.exists():
                break
            time.sleep(0.05)

        self.assertTrue(self.archive_path.exists())
        lines = [
            json.loads(line)
            for line in self.archive_path.read_text(encoding="utf-8").splitlines()
            if line.strip()
        ]
        self.assertGreaterEqual(len(lines), 1)
        self.assertIn("events", lines[0])


class TraceSchemaMigrationTests(_TempStoreMixin):
    """既有库必须能被新代码继续使用，无需人工删库。"""

    def _build_legacy_db(self) -> Path:
        """构造"旧版本"库：trace_runs 没有 archived_at，trace_events 没有 duration_ms。"""
        legacy = Path(self._tmp.name) / "legacy.db"
        connection = sqlite3.connect(legacy)
        connection.executescript(
            """
            CREATE TABLE trace_runs (
                run_id TEXT PRIMARY KEY,
                started_at TEXT NOT NULL,
                execution_mode TEXT DEFAULT '',
                status TEXT DEFAULT 'running',
                final_event TEXT DEFAULT '',
                error_code TEXT DEFAULT '',
                plan_id TEXT DEFAULT '',
                event_count INTEGER DEFAULT 0,
                error_count INTEGER DEFAULT 0,
                duration_ms REAL,
                completed_nodes_json TEXT DEFAULT '[]',
                updated_ms REAL DEFAULT 0
            );
            CREATE TABLE trace_events (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                run_id TEXT NOT NULL,
                sequence INTEGER,
                timestamp TEXT DEFAULT '',
                elapsed_ms REAL,
                event TEXT NOT NULL,
                component TEXT DEFAULT '',
                status TEXT DEFAULT 'ok',
                error_code TEXT DEFAULT '',
                metadata_json TEXT DEFAULT '{}'
            );
            INSERT INTO trace_runs (
                run_id, started_at, status, event_count,
                completed_nodes_json, updated_ms
            ) VALUES ('legacy-run', '2026-09-01T10:00:00+00:00', 'success', 1, '[]', 0);
            INSERT INTO trace_events (run_id, sequence, event, component, status)
            VALUES ('legacy-run', 1, 'run_started', 'api.activity.plan', 'ok');
            """
        )
        connection.commit()
        connection.close()
        return legacy

    def test_legacy_database_is_migrated_instead_of_failing(self):
        legacy = self._build_legacy_db()

        # 迁移前：缺 archived_at 会让列查询直接抛 OperationalError
        store = TraceStore(legacy, max_runs=5, auto_archive_enabled=False)
        runs = store.list_runs(limit=10)
        self.assertEqual([run["run_id"] for run in runs], ["legacy-run"])
        self.assertFalse(runs[0]["archived"])
        # 归档路径同样可用
        self.assertEqual(store.archive_runs(export=False), 0)
        # 旧库里的既有事件仍可读
        self.assertEqual(len(store.get_run("legacy-run")["events"]), 1)
        store.close()

        # 迁移必须是幂等的：再开一次不报错，也不重复加列
        store = TraceStore(legacy, max_runs=5, auto_archive_enabled=False)
        self.assertEqual(len(store.list_runs()), 1)
        with store._connect() as connection:
            columns = [
                row["name"]
                for row in connection.execute("PRAGMA table_info(trace_runs)")
            ]
        self.assertEqual(columns.count("archived_at"), 1)
        store.close()

    def test_new_columns_are_added_not_dropped(self):
        legacy = self._build_legacy_db()
        store = TraceStore(legacy, max_runs=5, auto_archive_enabled=False)
        with store._connect() as connection:
            run_columns = {
                row["name"]
                for row in connection.execute("PRAGMA table_info(trace_runs)")
            }
            event_columns = {
                row["name"]
                for row in connection.execute("PRAGMA table_info(trace_events)")
            }
        store.close()

        # 旧列一个都不能少，新列要补上
        self.assertTrue(
            {
                "run_id",
                "started_at",
                "execution_mode",
                "status",
                "final_event",
                "error_code",
                "plan_id",
                "event_count",
                "error_count",
                "duration_ms",
                "completed_nodes_json",
                "updated_ms",
            }.issubset(run_columns)
        )
        self.assertIn("archived_at", run_columns)
        self.assertIn("duration_ms", event_columns)


class TraceEventLimitTests(_TempStoreMixin):
    """单次运行的事件上限：只约束中间态，失败与终态永不丢。"""

    def setUp(self):
        super().setUp()
        self.store.close()
        self.store = TraceStore(
            self.db_path,
            max_runs=100,
            max_events_per_run=5,
            auto_archive_enabled=False,
        )

    def test_middle_events_are_capped_but_failures_and_terminal_survive(self):
        trace = RunTrace(run_id="run-capped", log_events=False, event_sink=self.store.publish)
        trace.emit(
            "run_started",
            "api.activity.plan",
            metadata={"execution_mode": "fast"},
        )
        # 远超上限的中间态事件
        for index in range(20):
            trace.emit("planner_progress", "planner", metadata={"step": index})
        # 失败与非 span 诊断必须保住
        trace.emit(
            "planner_quality_checked",
            "planner.validator",
            status="error",
            error_code="scenario_match",
            metadata={"passed": False, "score": 82},
        )
        trace.emit(
            "span_completed",
            "tool.amap.rest.search_poi",
            status="error",
            error_code="TOOL_UNAVAILABLE",
            metadata={"provider": "amap", "kind": "tool"},
        )
        trace.finalize(status="error")
        self.assertTrue(self.store.flush(timeout=10))

        detail = self.store.get_run("run-capped")
        events = [event["event"] for event in detail["events"]]
        # 上限内：总事件数被压到上限附近，而不是 24 条
        self.assertLessEqual(len(events), 8)
        # 关键事件一条都不能少
        self.assertIn("run_started", events)
        self.assertIn("planner_quality_checked", events)
        self.assertIn("span_completed", events)
        self.assertIn("run_finalized", events)
        # 被丢弃的中间态被计数，页面可以如实显示
        self.assertGreater(self.store.dropped_event_count, 0)

    def test_cap_is_per_run_not_global(self):
        for index in range(3):
            trace = RunTrace(
                run_id=f"run-{index}",
                log_events=False,
                event_sink=self.store.publish,
            )
            for step in range(10):
                trace.emit("planner_progress", "planner", metadata={"step": step})
            trace.finalize()
        self.assertTrue(self.store.flush(timeout=10))

        for index in range(3):
            detail = self.store.get_run(f"run-{index}")
            self.assertIsNotNone(detail)
            self.assertLessEqual(len(detail["events"]), 8)


class TraceViewerAccessTests(unittest.TestCase):
    def test_disabled_endpoint_is_hidden(self):
        with self.assertRaises(TraceViewerAccessError) as caught:
            authorize_trace_viewer_access(
                enabled=False,
                expected_token="secret",
                provided_token="secret",
            )
        self.assertEqual(caught.exception.status_code, 404)

    def test_enabled_endpoint_requires_configured_token(self):
        with self.assertRaises(TraceViewerAccessError) as caught:
            authorize_trace_viewer_access(
                enabled=True,
                expected_token="",
                provided_token="anything",
            )
        self.assertEqual(caught.exception.status_code, 503)

    def test_missing_or_wrong_token_is_forbidden(self):
        for candidate in (None, "", "wrong"):
            with self.subTest(candidate=candidate):
                with self.assertRaises(TraceViewerAccessError) as caught:
                    authorize_trace_viewer_access(
                        enabled=True,
                        expected_token="right-token",
                        provided_token=candidate,
                    )
                self.assertEqual(caught.exception.status_code, 403)

    def test_matching_token_is_allowed(self):
        authorize_trace_viewer_access(
            enabled=True,
            expected_token="right-token",
            provided_token="right-token",
        )


class TraceViewerApiTests(_TempStoreMixin):
    def setUp(self):
        super().setUp()
        app = FastAPI()
        app.include_router(observability.router, prefix="/api")
        self.client = TestClient(app)
        self._patches = [
            patch.object(settings, "trace_viewer_enabled", True),
            patch.object(settings, "trace_viewer_token", "viewer-token"),
            patch(
                "app.api.routes.observability.get_trace_store",
                return_value=self.store,
            ),
        ]
        for item in self._patches:
            item.start()

    def tearDown(self):
        for item in self._patches:
            item.stop()
        super().tearDown()

    def _seed(self):
        trace = RunTrace(run_id="run-api", event_sink=self.store.publish)
        trace.emit(
            "run_started",
            "api.activity.plan",
            metadata={"execution_mode": "agent"},
        )
        trace.emit(
            "planner_degraded",
            "planner.exception",
            status="error",
            error_code="TimeoutError",
            metadata={"reason_code": "planner_exception", "completed_nodes": []},
        )
        trace.emit(
            "span_completed",
            "tool.amap.rest.search_poi",
            status="error",
            error_code="TOOL_UNAVAILABLE",
            duration_ms=187.0,
            metadata={
                "provider": "amap",
                "operation": "search_poi",
                "retryable": True,
                "kind": "tool",
            },
        )
        trace.finalize(status="error")
        self.assertTrue(self.store.flush())

    def test_capability_endpoint_needs_no_token(self):
        response = self.client.get("/api/observability/viewer")
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.json()["enabled"])

    def test_runs_require_token(self):
        self.assertEqual(self.client.get("/api/observability/runs").status_code, 403)
        self.assertEqual(
            self.client.get(
                "/api/observability/runs",
                headers={"X-Trace-Viewer-Token": "wrong"},
            ).status_code,
            403,
        )

    def test_run_detail_exposes_failures_and_derived_summary(self):
        self._seed()
        response = self.client.get(
            "/api/observability/runs/run-api",
            headers={"X-Trace-Viewer-Token": "viewer-token"},
        )
        self.assertEqual(response.status_code, 200)
        payload = response.json()

        self.assertEqual(payload["run"]["status"], "error")
        derived = payload["derived"]
        self.assertEqual(derived["error_code_histogram"].get("TimeoutError"), 1)
        self.assertEqual(derived["error_code_histogram"].get("TOOL_UNAVAILABLE"), 1)
        self.assertEqual(
            derived["failed_provider_operations"]["amap"]["search_poi"], 1
        )
        self.assertEqual(derived["average_failed_duration_ms"], 187.0)
        self.assertEqual(derived["retryable_failure_count"], 1)

    def test_unknown_run_is_not_found(self):
        response = self.client.get(
            "/api/observability/runs/run-missing",
            headers={"X-Trace-Viewer-Token": "viewer-token"},
        )
        self.assertEqual(response.status_code, 404)

    def test_viewer_disabled_returns_404_even_with_token(self):
        with patch.object(settings, "trace_viewer_enabled", False):
            response = self.client.get(
                "/api/observability/runs",
                headers={"X-Trace-Viewer-Token": "viewer-token"},
            )
        self.assertEqual(response.status_code, 404)

    def test_response_never_contains_user_message_or_place_identity(self):
        trace = RunTrace(run_id="run-privacy", event_sink=self.store.publish)
        trace.emit(
            "planner_progress",
            "planner",
            metadata={
                "step": 4,
                "message": "带爸妈去玄武湖，电话 13800138000",
                "poi_name": "南京某影院",
            },
        )
        trace.finalize()
        self.assertTrue(self.store.flush())

        response = self.client.get(
            "/api/observability/runs/run-privacy",
            headers={"X-Trace-Viewer-Token": "viewer-token"},
        )
        body = response.text
        self.assertNotIn("13800138000", body)
        self.assertNotIn("玄武湖", body)
        self.assertNotIn("南京某影院", body)


if __name__ == "__main__":
    unittest.main()
