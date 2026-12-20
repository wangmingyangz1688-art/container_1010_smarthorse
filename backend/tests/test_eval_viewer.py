"""评测报告查看器的定向测试。

覆盖四件事：

1. **类型判定**：固定回放评测与在线路线实验必须被正确区分，未知结构不得瞎猜；
2. **元信息推导**：模式、用例数、运行数、重复次数、smoke/full 必须从结构推出；
3. **隐私红线**：``plan`` 与 ``trace`` 不得出现在出口，未命中列表不得带检索词；
4. **访问边界**：能力位免令牌；配置令牌后必须携带；关闭时返回 404；
   非法文件名（目录穿越）必须被拒绝。
"""

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api.routes import evaluation
from app.config import settings
from app.evaluation.metrics import explain_plan
from app.evaluation.models import EvalCase
from app.services import eval_report_store
from app.services.eval_report_store import (
    EVAL_PRIVACY_CONTRACT,
    FLOW_PRIVACY_CONTRACT,
    FLOW_SCHEMA_VERSION,
    REPORT_KIND_OFFLINE_REPLAY,
    REPORT_KIND_ROUTE_EXPERIMENT,
    REPORT_KIND_UNKNOWN,
    build_case_flow,
    classify_report,
    describe_report,
    is_valid_report_name,
    list_reports,
    load_fixture_by_id,
    load_report,
    project_report,
    project_run,
    reset_eval_report_cache_for_tests,
    resolve_reports_dir,
)


def _run(case_id: str, mode: str, *, accepted: bool = True) -> dict:
    return {
        "schema_version": "1.0",
        "run_id": f"run-{case_id}-{mode}",
        "case_id": case_id,
        "mode": mode,
        "repetition": 1,
        "case_tags": ["smoke", "scenario:family", "region:shenzhen_nanshan"],
        "status": "success",
        "plan_id": "plan-x",
        "error_code": None,
        "duration_ms": 1234.5,
        "metrics": {
            "expected_status_passed": accepted,
            "hard_constraints_passed": True,
            "keyword_hits": {"公园": True},
            "activity_type_hits": {"play": True},
            "budget_total": 380.0,
            "budget_passed": True,
            "grounded_poi_ratio": 1.0,
            "grounding_passed": True,
            "timeline_feasible": True,
            "validator_passed": True,
            "validator_score": 100,
            "acceptance_failures": [] if accepted else ["expected_status"],
            "acceptance_passed": accepted,
            "token_count": None,
            "estimated_cost": None,
        },
        "replay": {
            "fixture_id": "sz_v2",
            "configured_responses": 3,
            "used_responses": 3,
            "unused_responses": 0,
            # 未命中列表可能带检索词：出口必须只回传条数
            "misses": [{"query": "深圳 亲子 公园", "keyword": "公园"}],
            "search_calls": 2,
            "search_hits": 2,
            "zero_results": [{"query": "深圳 冷门"}],
            "discarded_memory_writes": 1,
        },
        "observability": {
            "node": {
                "call_count": 4,
                "error_count": 0,
                "duration_ms": 1200.0,
                "usage_coverage": 0.0,
                "token_count": None,
                "estimated_cost": None,
                "components": {
                    "planner.intent_parse": {
                        "call_count": 1,
                        "error_count": 0,
                        "duration_ms": 500.0,
                    }
                },
            },
            "llm": {
                "call_count": 2,
                "error_count": 0,
                "duration_ms": 1190.0,
                "usage_coverage": 0.0,
                "token_count": None,
                "estimated_cost": None,
                "components": {
                    "planner.llm.fast_intent": {
                        "call_count": 1,
                        "error_count": 0,
                        "duration_ms": 590.0,
                    }
                },
            },
            "tool": {
                "call_count": 0,
                "error_count": 0,
                "duration_ms": 0,
                "components": {},
            },
            "observed_retry_count": 0,
        },
        "constraint_shadow": {
            "status": "evaluated",
            "policy_version": "fast-shadow-v2",
            "selection_match_rate": 0.0,
            "violation_code_counts": {"BUDGET_EXCEEDED": 1},
            # 以下都含候选/身份信息，出口必须丢弃
            "production_candidate_ids": ["amap:B0FFF", "amap:B0ABC"],
            "problem": {"requirements": [{"keyword": "公园"}]},
            "solve_result": {"feasible": True},
        },
        # 最重要的一条：plan 含真实 POI 名称、地址与坐标
        "plan": {
            "city": "深圳市",
            "timeline": [
                {
                    "title": "深圳湾公园",
                    "venue_name": "深圳湾公园",
                    "venue_address": "深圳市南山区滨海大道",
                    "location": {"longitude": 113.9, "latitude": 22.5},
                }
            ],
        },
        "trace": {"events": [{"event": "run_started"}]},
    }


def _offline_report() -> dict:
    # 完整交叉：2 个用例 × 2 种模式 = 4 次运行，repetitions 才可被推导为 1
    runs = [
        _run("family_park_dinner_sz", "fast"),
        _run("family_park_dinner_sz", "agent"),
        _run("date_movie_dinner_cd", "fast", accepted=False),
        _run("date_movie_dinner_cd", "agent", accepted=False),
    ]
    return {
        "schema_version": "1.0",
        "suite_id": "smart_horse_p1_1b_baseline_v2",
        "generated_at": "2026-09-13T08:30:12+00:00",
        "results": runs,
        "aggregates": {
            "fast": {
                "run_count": 1,
                "acceptance_rate": 1.0,
                "success_rate": 1.0,
                "degraded_rate": 0.0,
                "error_rate": 0.0,
                "p50_latency_ms": 20985.0,
                "p95_latency_ms": 29938.0,
                "acceptance_failure_counts": {"expected_status": 0},
                "tag_slices": {"smoke": {"run_count": 1, "acceptance_rate": 1.0}},
            },
            "agent": {
                "run_count": 1,
                "acceptance_rate": 0.0,
                "success_rate": 1.0,
                "degraded_rate": 0.0,
                "error_rate": 0.0,
                "p50_latency_ms": 42293.0,
                "p95_latency_ms": 51856.0,
                "acceptance_failure_counts": {"expected_status": 1},
            },
        },
        "case_stability": {
            "fast": {
                "run_count": 1,
                "case_count": 1,
                "assessable_case_count": 0,
                "insufficient_repetition_case_count": 1,
                "stability_status_counts": {"INSUFFICIENT_REPETITIONS": 1},
                "cases": [{"case_id": "family_park_dinner_sz", "plan": {"x": 1}}],
            }
        },
        "limitations": ["Fixed replay removes map/MCP variance but not LLM variance."],
    }


def _route_report() -> dict:
    return {
        "schema_version": "1.0",
        "suite_id": "route_quality_v1",
        "profile": "smoke",
        "generated_at": "2026-09-13T09:00:00+00:00",
        "results": [{"case_id": "walk_a", "repetition": 1, "probe": {"route": {}}}],
        "limitations": ["Live providers retain external variance."],
    }


class NameValidationTests(unittest.TestCase):
    def test_accepts_plain_json_names(self):
        for name in ("smoke-01.json", "full_2026-09-13.json", "a.json"):
            self.assertTrue(is_valid_report_name(name), name)

    def test_rejects_traversal_and_separators(self):
        for name in (
            "",
            "..",
            "../secret.json",
            "sub/dir.json",
            "sub\\dir.json",
            "/etc/passwd",
            "report.json.bak",
            "report.txt",
            "..hidden.json",
        ):
            self.assertFalse(is_valid_report_name(name), name)


class ClassificationTests(unittest.TestCase):
    def test_offline_replay_is_detected(self):
        self.assertEqual(classify_report(_offline_report()), REPORT_KIND_OFFLINE_REPLAY)

    def test_route_experiment_is_detected(self):
        self.assertEqual(classify_report(_route_report()), REPORT_KIND_ROUTE_EXPERIMENT)

    def test_unknown_payload_is_not_guessed(self):
        self.assertEqual(classify_report({}), REPORT_KIND_UNKNOWN)
        self.assertEqual(
            classify_report({"suite_id": "x", "results": []}), REPORT_KIND_UNKNOWN
        )

    def test_empty_results_with_aggregates_is_offline(self):
        payload = _offline_report()
        payload["results"] = []
        self.assertEqual(classify_report(payload), REPORT_KIND_OFFLINE_REPLAY)


class DescribeTests(unittest.TestCase):
    def test_derives_modes_cases_runs_and_repetitions(self):
        payload = _offline_report()
        # 两个 run、两个 case、两种模式 → 每个组合各 1 次
        described = describe_report("r.json", payload, size_bytes=10, modified_at=1.0)
        self.assertEqual(described["modes"], ["agent", "fast"])
        self.assertEqual(described["case_count"], 2)
        self.assertEqual(described["run_count"], 4)
        self.assertEqual(described["repetitions"], 1)
        self.assertEqual(described["kind"], REPORT_KIND_OFFLINE_REPLAY)
        self.assertEqual(described["kind_label"], "离线固定回放评测")
        self.assertTrue(described["is_offline_replay"])
        self.assertTrue(described["profile_derived"])
        self.assertEqual(described["profile"], "smoke")
        self.assertFalse(described["stability_assessable"])
        self.assertEqual(described["acceptance"]["fast"]["acceptance_rate"], 1.0)

    def test_profile_is_full_when_some_case_lacks_smoke_tag(self):
        payload = _offline_report()
        payload["results"][0]["case_tags"] = ["scenario:family"]
        described = describe_report("r.json", payload, size_bytes=10, modified_at=1.0)
        self.assertEqual(described["profile"], "full")

    def test_route_experiment_keeps_explicit_profile(self):
        described = describe_report(
            "r.json", _route_report(), size_bytes=10, modified_at=1.0
        )
        self.assertEqual(described["profile"], "smoke")
        self.assertFalse(described["profile_derived"])
        self.assertEqual(described["kind"], REPORT_KIND_ROUTE_EXPERIMENT)


class PrivacyProjectionTests(unittest.TestCase):
    def test_projected_run_drops_plan_and_trace(self):
        projected = project_run(_run("c1", "fast"))
        self.assertNotIn("plan", projected)
        self.assertNotIn("trace", projected)
        blob = json.dumps(projected, ensure_ascii=False)
        for forbidden in ("深圳湾公园", "滨海大道", "113.9", "22.5"):
            self.assertNotIn(forbidden, blob)

    def test_metrics_and_tags_are_kept(self):
        projected = project_run(_run("c1", "fast"))
        self.assertEqual(projected["case_id"], "c1")
        self.assertEqual(projected["metrics"]["validator_score"], 100)
        self.assertIn("scenario:family", projected["case_tags"])
        self.assertEqual(projected["observability"]["llm"]["call_count"], 2)
        self.assertEqual(
            projected["observability"]["llm"]["components"]["planner.llm.fast_intent"][
                "duration_ms"
            ],
            590.0,
        )

    def test_replay_miss_queries_are_not_returned(self):
        projected = project_run(_run("c1", "fast"))
        replay = projected["replay"]
        self.assertNotIn("misses", replay)
        self.assertNotIn("zero_results", replay)
        self.assertEqual(replay["miss_count"], 1)
        self.assertEqual(replay["zero_result_count"], 1)
        self.assertNotIn("深圳 亲子 公园", json.dumps(projected, ensure_ascii=False))

    def test_shadow_keeps_scalars_and_code_tables_only(self):
        shadow = project_run(_run("c1", "fast"))["constraint_shadow"]
        self.assertEqual(shadow["selection_match_rate"], 0.0)
        self.assertEqual(shadow["violation_code_counts"], {"BUDGET_EXCEEDED": 1})
        for dropped in ("production_candidate_ids", "problem", "solve_result"):
            self.assertNotIn(dropped, shadow)

    def test_projected_report_drops_payload_level_plan(self):
        payload = _offline_report()
        payload["plan"] = {"timeline": [{"venue_name": "深圳湾公园"}]}
        projected = project_report(payload)
        self.assertNotIn("plan", projected)
        self.assertNotIn("深圳湾公园", json.dumps(projected, ensure_ascii=False))
        self.assertEqual(projected["privacy_contract"], EVAL_PRIVACY_CONTRACT)
        self.assertEqual(len(projected["results"]), 4)
        self.assertEqual(projected["limitations"], ["Fixed replay removes map/MCP variance but not LLM variance."])

    def test_stability_drops_per_case_details(self):
        projected = project_report(_offline_report())
        block = projected["case_stability"]["fast"]
        self.assertNotIn("cases", block)
        self.assertEqual(
            block["stability_status_counts"], {"INSUFFICIENT_REPETITIONS": 1}
        )


class StoreTests(unittest.TestCase):
    def setUp(self):
        reset_eval_report_cache_for_tests()
        self._tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self._tmp.name)
        (self.dir / "smoke-01.json").write_text(
            json.dumps(_offline_report()), encoding="utf-8"
        )
        (self.dir / "route-01.json").write_text(
            json.dumps(_route_report()), encoding="utf-8"
        )
        (self.dir / "broken.json").write_text("{not json", encoding="utf-8")
        (self.dir / "notes.txt").write_text("ignore me", encoding="utf-8")
        self._patch = patch.object(settings, "eval_reports_dir", str(self.dir))
        self._patch.start()

    def tearDown(self):
        self._patch.stop()
        reset_eval_report_cache_for_tests()
        self._tmp.cleanup()

    def test_resolve_reports_dir_uses_setting(self):
        self.assertEqual(resolve_reports_dir(), self.dir.resolve())

    def test_list_reports_skips_broken_and_non_json(self):
        names = {item["name"] for item in list_reports()}
        self.assertEqual(names, {"smoke-01.json", "route-01.json"})

    def test_load_report_returns_descriptor_and_projection(self):
        loaded = load_report("smoke-01.json")
        self.assertIsNotNone(loaded)
        self.assertEqual(loaded["descriptor"]["kind"], REPORT_KIND_OFFLINE_REPLAY)
        # 断言必须按键查，不能对序列化文本做子串搜索：
        # 组件名 planner.llm.* 里本来就含有 "plan" 子串，会造成假阳性。
        self.assertNotIn("plan", loaded["data"])
        self.assertNotIn("trace", loaded["data"])
        for run in loaded["data"]["results"]:
            self.assertNotIn("plan", run)
            self.assertNotIn("trace", run)
        self.assertNotIn("深圳湾公园", json.dumps(loaded["data"], ensure_ascii=False))

    def test_load_report_rejects_traversal_and_missing(self):
        self.assertIsNone(load_report("../backend/.env"))
        self.assertIsNone(load_report("missing.json"))
        self.assertIsNone(load_report("broken.json"))


class ApiTests(unittest.TestCase):
    def setUp(self):
        reset_eval_report_cache_for_tests()
        self._tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self._tmp.name)
        (self.dir / "smoke-01.json").write_text(
            json.dumps(_offline_report()), encoding="utf-8"
        )
        app = FastAPI()
        app.include_router(evaluation.router, prefix="/api")
        self.client = TestClient(app)
        self._patches = [
            patch.object(settings, "eval_reports_dir", str(self.dir)),
            patch.object(settings, "eval_viewer_enabled", True),
            patch.object(settings, "eval_viewer_token", ""),
        ]
        for p in self._patches:
            p.start()

    def tearDown(self):
        for p in self._patches:
            p.stop()
        reset_eval_report_cache_for_tests()
        self._tmp.cleanup()

    def test_capability_needs_no_token(self):
        resp = self.client.get("/api/evaluation/viewer")
        self.assertEqual(resp.status_code, 200)
        body = resp.json()
        self.assertTrue(body["enabled"])
        self.assertFalse(body["token_required"])
        self.assertEqual(body["report_count"], 1)
        self.assertEqual(body["privacy_contract"], EVAL_PRIVACY_CONTRACT)

    def test_open_mode_serves_projected_report_without_token(self):
        resp = self.client.get("/api/evaluation/reports/smoke-01.json")
        self.assertEqual(resp.status_code, 200)
        body = resp.json()
        self.assertEqual(body["report"]["kind"], REPORT_KIND_OFFLINE_REPLAY)
        # 按键断言，避免 "planner.*" 组件名造成的子串假阳性
        self.assertNotIn("plan", body["data"])
        for run in body["data"]["results"]:
            self.assertNotIn("plan", run)
        self.assertNotIn("深圳湾公园", resp.text)
        self.assertEqual(body["privacy_contract"], EVAL_PRIVACY_CONTRACT)

    def test_directory_traversal_is_rejected(self):
        resp = self.client.get("/api/evaluation/reports/..%2Fconfig.py")
        self.assertEqual(resp.status_code, 404)

    def test_token_is_required_when_configured(self):
        with patch.object(settings, "eval_viewer_token", "eval-token"):
            self.assertEqual(
                self.client.get("/api/evaluation/reports").status_code, 403
            )
            self.assertEqual(
                self.client.get(
                    "/api/evaluation/reports",
                    headers={"X-Eval-Viewer-Token": "wrong"},
                ).status_code,
                403,
            )
            ok = self.client.get(
                "/api/evaluation/reports",
                headers={"X-Eval-Viewer-Token": "eval-token"},
            )
            self.assertEqual(ok.status_code, 200)
            self.assertEqual(len(ok.json()["reports"]), 1)
        # 能力位始终不需要令牌
        self.assertEqual(self.client.get("/api/evaluation/viewer").status_code, 200)

    def test_disabled_returns_404_for_data_endpoints(self):
        with patch.object(settings, "eval_viewer_enabled", False):
            self.assertEqual(
                self.client.get("/api/evaluation/reports").status_code, 404
            )
            self.assertEqual(
                self.client.get("/api/evaluation/reports/smoke-01.json").status_code,
                404,
            )


# ---------------------------------------------------------------------------
# 教学面：单用例链路
# ---------------------------------------------------------------------------


def _minimal_case_suite() -> dict:
    return {
        "schema_version": "1.0",
        "suite_id": "unit_test_suite_v1",
        "cases": [
            {
                "case_id": "empty_place_unit",
                "description": "unit test case with no candidates",
                "tags": ["smoke", "outcome:degraded"],
                "fixture_id": "unit_empty_v1",
                "modes": ["fast", "agent"],
                "request": {
                    "planning_mode": "nearby_quick",
                    "message": "附近安排一个活动和吃饭",
                    "city": "上海",
                    "district": "浦东新区",
                    "date": "2026-08-01",
                    "start_time": "14:00",
                    "duration_hours": 4,
                    "budget_limit": 400,
                },
                "expected": {
                    "expected_status": "degraded",
                    "min_grounded_poi_ratio": 0.0,
                },
            }
        ],
    }


def _minimal_fixtures() -> dict:
    # 关键：两个 fixture 的 search_scope 完全相同，只有 fixture_id 不同。
    # 这是「按 ID 取、不能按城市+区域猜」的回归测试数据。
    return {
        "schema_version": "1.0",
        "fixtures": [
            {
                "fixture_id": "unit_decoy_v1",
                "search_scope": {"city": "上海", "district": "浦东新区"},
                "contexts": {
                    "fast": {
                        "venue_results": "诱饵：这里有候选",
                        "restaurant_results": "诱饵：这里有候选",
                        "poi_candidates": {
                            "venues": [{"name": "诱饵公园", "type": "公园"}],
                            "restaurants": [],
                        },
                    },
                    # agent 上下文只给文本候选（与真实 fixture 的形态一致）：
                    # 结构化候选为 0 不等于"没有候选"
                    "agent": {
                        "venue_results": "固定测试候选：诱饵公园、诱饵影城。",
                        "restaurant_results": "固定测试餐饮：诱饵烧烤店。",
                    },
                },
            },
            {
                "fixture_id": "unit_empty_v1",
                "search_scope": {"city": "上海", "district": "浦东新区"},
                "contexts": {
                    "fast": {
                        "venue_results": "固定测试场所候选为空",
                        "restaurant_results": "固定测试餐饮候选为空",
                        "poi_candidates": {"venues": [], "restaurants": []},
                        "availability_info": {
                            "available": True,
                            "source": "fixed_replay",
                        },
                    }
                },
                "memory_context": {"used_labels": []},
            },
        ],
    }


def _flow_run(*, stored_acceptance: bool = False) -> dict:
    return {
        "schema_version": "1.0",
        "run_id": "run-unit-1",
        "case_id": "empty_place_unit",
        "mode": "fast",
        "repetition": 1,
        "case_tags": ["smoke", "outcome:degraded"],
        "status": "success",
        "plan_id": "plan-unit",
        "error_code": None,
        "duration_ms": 100.0,
        "metrics": {
            "expected_status_passed": False,
            "hard_constraints_passed": True,
            "keyword_hits": {},
            "activity_type_hits": {},
            "budget_total": 0,
            "budget_passed": True,
            "grounded_poi_ratio": 0.0,
            "grounding_passed": True,
            "timeline_feasible": False,
            "validator_passed": False,
            "validator_score": 28,
            "acceptance_failures": ["expected_status"],
            "acceptance_passed": stored_acceptance,
            "token_count": None,
            "estimated_cost": None,
        },
        "replay": {
            "fixture_id": "unit_empty_v1",
            "configured_responses": 0,
            "used_responses": 0,
            "unused_responses": 0,
            "misses": [],
            "search_calls": 0,
            "search_hits": 0,
            "zero_results": [],
            "discarded_memory_writes": 0,
        },
        "observability": {
            "node": {"call_count": 4, "error_count": 0, "components": {}},
            "llm": {"call_count": 2, "error_count": 0, "components": {}},
            "tool": {"call_count": 0, "error_count": 0, "components": {}},
            "observed_retry_count": 0,
        },
        "constraint_shadow": {"status": "evaluated"},
        # 空时间轴 + 质检不通过，且**没有 is_fallback 键**——模拟候选不足方案
        "plan": {
            "city": "上海",
            "timeline": [],
            "budget": {"total": 0},
            "executable_actions": [],
            "quality_report": {
                "passed": False,
                "score": 28,
                "error_count": 3,
                "warning_count": 3,
                "issues": [
                    {"severity": "error", "category": "structure", "message": "timeline 为空"}
                ],
            },
        },
    }


def _flow_report(*, stored_acceptance: bool = False) -> dict:
    return {
        "schema_version": "1.0",
        "suite_id": "unit_test_suite_v1",
        "generated_at": "2026-09-13T00:00:00+00:00",
        "results": [_flow_run(stored_acceptance=stored_acceptance)],
        "aggregates": {"fast": {"run_count": 1, "acceptance_rate": 0.0}},
        "case_stability": {},
        "limitations": [],
    }


class CaseFlowTests(unittest.TestCase):
    def setUp(self):
        reset_eval_report_cache_for_tests()
        eval_report_store._SUITE_RAW_CACHE.clear()
        eval_report_store._FIXTURE_RAW_CACHE.clear()
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.reports_dir = self.root / "reports"
        self.evals_dir = self.root / "evals"
        (self.reports_dir).mkdir(parents=True)
        (self.evals_dir / "cases").mkdir(parents=True)
        (self.evals_dir / "fixtures").mkdir(parents=True)

        (self.reports_dir / "unit-01.json").write_text(
            json.dumps(_flow_report()), encoding="utf-8"
        )
        (self.evals_dir / "cases" / "unit_suite.json").write_text(
            json.dumps(_minimal_case_suite()), encoding="utf-8"
        )
        (self.evals_dir / "fixtures" / "unit_fixtures.json").write_text(
            json.dumps(_minimal_fixtures()), encoding="utf-8"
        )

        self._patches = [
            patch.object(settings, "eval_reports_dir", str(self.reports_dir)),
            patch.object(eval_report_store, "_EVALS_DIR", self.evals_dir),
        ]
        for item in self._patches:
            item.start()

    def tearDown(self):
        for item in self._patches:
            item.stop()
        reset_eval_report_cache_for_tests()
        eval_report_store._SUITE_RAW_CACHE.clear()
        eval_report_store._FIXTURE_RAW_CACHE.clear()
        self._tmp.cleanup()

    def test_fixture_lookup_is_by_id_not_scope(self):
        # 回归测试：两个 fixture 的 search_scope 相同，必须按 fixture_id 取到空的那个
        fixture = load_fixture_by_id("unit_empty_v1")
        self.assertIsNotNone(fixture)
        self.assertEqual(fixture["contexts"]["fast"]["venue_results"], "固定测试场所候选为空")
        decoy = load_fixture_by_id("unit_decoy_v1")
        self.assertEqual(decoy["contexts"]["fast"]["poi_candidates"]["venues"][0]["name"], "诱饵公园")

    def test_fixture_view_distinguishes_structured_and_text_channels(self):
        # 回归测试：agent 模式下结构化候选天然为 0，不能据此断言"候选为空"。
        # 该结论必须来自用例标签，而不是从 fixture 数据反推。
        decoy = load_fixture_by_id("unit_decoy_v1")
        agent_view = eval_report_store._fixture_view(decoy, "agent")
        self.assertEqual(agent_view["structured_candidate_total"], 0)
        # 结构化候选只出现在 fast，agent 只有文本
        self.assertEqual(agent_view["structured_modes"], ["fast"])
        self.assertTrue(agent_view["venue_results_text"])
        fast_view = eval_report_store._fixture_view(decoy, "fast")
        self.assertEqual(fast_view["structured_candidate_total"], 1)
        self.assertEqual(fast_view["structured_modes"], ["fast"])
        # 真正空的 fixture：两种模式下都没有结构化候选，也没有提供候选的文本
        empty_view = eval_report_store._fixture_view(
            load_fixture_by_id("unit_empty_v1"), "fast"
        )
        self.assertEqual(empty_view["structured_candidate_total"], 0)
        self.assertEqual(empty_view["structured_modes"], [])

    def test_flow_assembles_case_fixture_plan_and_gates(self):
        flow = build_case_flow("unit-01.json", "empty_place_unit", "fast")
        self.assertIsNotNone(flow)
        self.assertEqual(flow["case"]["case_id"], "empty_place_unit")
        self.assertEqual(flow["case"]["fixture_id"], "unit_empty_v1")
        # fixture 必须是空候选那一个，不能是诱饵
        self.assertEqual(flow["fixture"]["structured_candidate_total"], 0)
        self.assertEqual(flow["fixture"]["structured_modes"], [])
        self.assertEqual(flow["fixture"]["candidate_groups"][0]["count"], 0)
        self.assertEqual(len(flow["gates"]), 7)
        self.assertFalse(flow["verdict"]["acceptance_passed"])
        self.assertEqual(flow["verdict"]["acceptance_failures"], ["expected_status"])
        # 时间轴为空这一个信号必须被显式暴露
        self.assertTrue(flow["signals"]["timeline_is_empty"])
        self.assertFalse(flow["signals"]["quality_passed"])

    def test_flow_marks_contains_plan_explicitly(self):
        flow = build_case_flow("unit-01.json", "empty_place_unit", "fast")
        self.assertTrue(flow["contains_plan"])
        # 结构版本必须存在：前端靠它识别"后端比页面旧"
        self.assertEqual(flow["flow_schema_version"], FLOW_SCHEMA_VERSION)
        self.assertEqual(flow["data_scope"], "benchmark_fixture_data")
        self.assertEqual(flow["privacy_contract"], FLOW_PRIVACY_CONTRACT)
        self.assertIn("timeline", flow["plan"])

    def test_gate_states_cover_all_four_kinds(self):
        flow = build_case_flow("unit-01.json", "empty_place_unit", "fast")
        states = {gate["reason_code"]: gate["state"] for gate in flow["gates"]}
        self.assertEqual(states["expected_status"], "fail")
        self.assertEqual(states["required_keywords"], "none")
        self.assertEqual(states["required_activity_types"], "none")
        self.assertEqual(states["budget_limit"], "none")
        # 时间轴与 validator 原始为假，但用例未声明要求 → 豁免
        self.assertEqual(states["timeline_feasibility"], "waived")
        self.assertEqual(states["validator"], "waived")
        # 参与验收的门必须按「通过或失败」统计，不能只统计失败的门。
        # 本用例声明了 expected_status 与 min_grounded_poi_ratio（下限 0.0），
        # 因此参与数为 2：期望状态（失败）+ POI 落地（通过）。
        participating = [
            g["reason_code"] for g in flow["gates"] if g["participates_in_acceptance"]
        ]
        self.assertEqual(participating, ["expected_status", "grounded_poi_ratio"])
        failed = [g["reason_code"] for g in flow["gates"] if g["failed"]]
        self.assertEqual(failed, ["expected_status"])

    def test_status_decision_explains_missing_is_fallback(self):
        flow = build_case_flow("unit-01.json", "empty_place_unit", "fast")
        decision = flow["status_decision"]
        self.assertEqual(decision["taken_branch"], "default_success")
        self.assertFalse(decision["is_fallback_key_present"])
        self.assertIsNone(decision["is_fallback_value"])
        self.assertIn("质检结果完全不参与", decision["explanation"])
        taken = [b for b in decision["branches"] if b["taken"]]
        self.assertEqual(len(taken), 1)
        self.assertEqual(taken[0]["status"], "success")

    def test_status_decision_uses_fallback_branch_when_flag_true(self):
        payload = _flow_report()
        payload["results"][0]["plan"]["is_fallback"] = True
        payload["results"][0]["status"] = "degraded"
        (self.reports_dir / "unit-02.json").write_text(
            json.dumps(payload), encoding="utf-8"
        )
        reset_eval_report_cache_for_tests()
        flow = build_case_flow("unit-02.json", "empty_place_unit", "fast")
        self.assertEqual(flow["status_decision"]["taken_branch"], "fallback_plan")
        self.assertTrue(flow["status_decision"]["is_fallback_key_present"])

    def test_metrics_drift_is_detected(self):
        (self.reports_dir / "unit-03.json").write_text(
            json.dumps(_flow_report(stored_acceptance=True)), encoding="utf-8"
        )
        reset_eval_report_cache_for_tests()
        flow = build_case_flow("unit-03.json", "empty_place_unit", "fast")
        self.assertTrue(flow["metrics_drift"]["detected"])
        self.assertTrue(flow["metrics_drift"]["stored"]["acceptance_passed"])
        self.assertFalse(flow["metrics_drift"]["recomputed"]["acceptance_passed"])

    def test_unknown_case_mode_or_report_returns_none(self):
        self.assertIsNone(build_case_flow("unit-01.json", "no_such_case", "fast"))
        self.assertIsNone(build_case_flow("unit-01.json", "empty_place_unit", "agent"))
        self.assertIsNone(build_case_flow("missing.json", "empty_place_unit", "fast"))


class FlowApiTests(unittest.TestCase):
    def setUp(self):
        reset_eval_report_cache_for_tests()
        eval_report_store._SUITE_RAW_CACHE.clear()
        eval_report_store._FIXTURE_RAW_CACHE.clear()
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        reports_dir = self.root / "reports"
        evals_dir = self.root / "evals"
        reports_dir.mkdir(parents=True)
        (evals_dir / "cases").mkdir(parents=True)
        (evals_dir / "fixtures").mkdir(parents=True)
        (reports_dir / "unit-01.json").write_text(
            json.dumps(_flow_report()), encoding="utf-8"
        )
        (evals_dir / "cases" / "unit_suite.json").write_text(
            json.dumps(_minimal_case_suite()), encoding="utf-8"
        )
        (evals_dir / "fixtures" / "unit_fixtures.json").write_text(
            json.dumps(_minimal_fixtures()), encoding="utf-8"
        )
        app = FastAPI()
        app.include_router(evaluation.router, prefix="/api")
        self.client = TestClient(app)
        self._patches = [
            patch.object(settings, "eval_reports_dir", str(reports_dir)),
            patch.object(eval_report_store, "_EVALS_DIR", evals_dir),
            patch.object(settings, "eval_viewer_enabled", True),
            patch.object(settings, "eval_viewer_token", ""),
        ]
        for item in self._patches:
            item.start()

    def tearDown(self):
        for item in self._patches:
            item.stop()
        reset_eval_report_cache_for_tests()
        eval_report_store._SUITE_RAW_CACHE.clear()
        eval_report_store._FIXTURE_RAW_CACHE.clear()
        self._tmp.cleanup()

    def test_flow_endpoint_returns_teaching_payload(self):
        resp = self.client.get(
            "/api/evaluation/reports/unit-01.json/flow/empty_place_unit/fast"
        )
        self.assertEqual(resp.status_code, 200)
        body = resp.json()
        self.assertTrue(body["contains_plan"])
        self.assertEqual(len(body["gates"]), 7)
        self.assertEqual(body["privacy_contract"], FLOW_PRIVACY_CONTRACT)

    def test_flow_endpoint_rejects_bad_mode(self):
        resp = self.client.get(
            "/api/evaluation/reports/unit-01.json/flow/empty_place_unit/slow"
        )
        self.assertEqual(resp.status_code, 400)

    def test_flow_endpoint_404_for_missing_case(self):
        resp = self.client.get(
            "/api/evaluation/reports/unit-01.json/flow/nope/fast"
        )
        self.assertEqual(resp.status_code, 404)

    def test_flow_endpoint_requires_token_when_configured(self):
        with patch.object(settings, "eval_viewer_token", "eval-token"):
            self.assertEqual(
                self.client.get(
                    "/api/evaluation/reports/unit-01.json/flow/empty_place_unit/fast"
                ).status_code,
                403,
            )
            self.assertEqual(
                self.client.get(
                    "/api/evaluation/reports/unit-01.json/flow/empty_place_unit/fast",
                    headers={"X-Eval-Viewer-Token": "eval-token"},
                ).status_code,
                200,
            )


def _all_gates_case() -> EvalCase:
    """所有 7 道门都被声明的用例。"""
    return EvalCase.model_validate(
        {
            "case_id": "all_gates_unit",
            "description": "所有 7 道门都声明且全部通过",
            "tags": ["smoke"],
            "fixture_id": "unit_v1",
            "modes": ["fast"],
            "request": {
                "planning_mode": "detailed",
                "message": "去公园再吃饭",
                "city": "上海",
                "district": "浦东新区",
                "date": "2026-08-01",
                "start_time": "14:00",
                "duration_hours": 4,
                "budget_limit": 500,
            },
            "expected": {
                "expected_status": "success",
                "required_keywords": ["公园"],
                "required_activity_types": ["play", "eat"],
                "max_budget": 500,
                "min_grounded_poi_ratio": 1.0,
                "require_timeline_feasible": True,
                "require_validator_pass": True,
            },
        }
    )


def _all_gates_plan() -> dict:
    """一份在 7 道门上全部通过的方案。"""
    return {
        "city": "上海",
        "timeline": [
            {
                "title": "浦东公园散步",
                "activity_type": "play",
                "start_time": "14:00",
                "end_time": "16:00",
                "estimated_cost": 0,
                "venue_location": {"longitude": 121.5, "latitude": 31.2},
            },
            {
                "title": "公园旁晚餐",
                "activity_type": "eat",
                "start_time": "16:00",
                "end_time": "18:00",
                "estimated_cost": 120,
                "venue_location": {"longitude": 121.51, "latitude": 31.21},
            },
        ],
        "budget": {"total": 120},
        "quality_report": {
            "passed": True,
            "score": 100,
            "error_count": 0,
            "warning_count": 0,
            "issues": [],
        },
    }


class GateParticipationTests(unittest.TestCase):
    """回归：曾把「参与把关的门数」实现成「失败的门数」，导致全过的用例显示 0 道门。"""

    def test_all_seven_gates_participate_even_when_all_pass(self):
        result = explain_plan(_all_gates_case(), _all_gates_plan(), "success")
        self.assertTrue(result["acceptance_passed"])
        self.assertEqual(result["acceptance_failures"], [])
        self.assertEqual(result["participating_gate_count"], 7)
        self.assertEqual(len(result["participating_gates"]), 7)
        # 参与 ≠ 失败：一门都没失败，但 7 门全都参与了
        self.assertEqual([g["reason_code"] for g in result["gates"] if g["failed"]], [])
        self.assertEqual({g["state"] for g in result["gates"]}, {"ok"})

    def test_participation_shrinks_when_case_declares_less(self):
        case = EvalCase.model_validate(
            {
                "case_id": "only_status_unit",
                "fixture_id": "unit_v1",
                "modes": ["fast"],
                "request": {
                    "planning_mode": "detailed",
                    "message": "随便安排",
                    "city": "上海",
                    "date": "2026-08-01",
                    "start_time": "14:00",
                    "duration_hours": 4,
                },
                "expected": {"expected_status": "success", "min_grounded_poi_ratio": 0.0},
            }
        )
        result = explain_plan(case, _all_gates_plan(), "success")
        # 只声明了期望状态；落地率因为有默认下限 0.5（本例显式给 0.0）而始终参与
        self.assertEqual(
            result["participating_gates"], ["expected_status", "grounded_poi_ratio"]
        )
        self.assertEqual(result["participating_gate_count"], 2)

    def test_failed_flag_is_separate_from_participation(self):
        result = explain_plan(_all_gates_case(), _all_gates_plan(), "degraded")
        # 状态不一致 → 期望状态这一门失败；其余 6 门仍参与且通过
        self.assertEqual(result["participating_gate_count"], 7)
        failed = [g["reason_code"] for g in result["gates"] if g["failed"]]
        self.assertEqual(failed, ["expected_status"])


if __name__ == "__main__":
    unittest.main()
