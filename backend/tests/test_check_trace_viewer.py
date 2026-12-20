"""Trace 观测查看器自检脚本的测试。

全部使用 mock：不启动服务、不发起真实网络请求、不产生真实规划。
"""

import unittest
from unittest.mock import patch

import check_trace_viewer as checker


def _ready(**overrides):
    checks = {
        "amap_configured": True,
        "llm_configured": True,
        "memory_storage_writable": True,
        "maintenance_config_valid": True,
        "trace_viewer_config_valid": True,
        "neo4j_optional_enabled": False,
    }
    checks.update(overrides)
    return {"ready": True, "status": "ready", "checks": checks}


def _detail(events=None, timeline=None):
    return {
        "run": {"run_id": "run-1", "status": "success", "error_count": 0},
        "events": events
        if events is not None
        else [
            {"sequence": 1, "event": "run_started", "status": "ok", "error_code": "", "metadata": {}},
            {"sequence": 2, "event": "node_started", "status": "ok", "error_code": "", "metadata": {"node": "intent_resolution"}},
            {"sequence": 3, "event": "node_completed", "status": "ok", "error_code": "", "metadata": {"node": "intent_resolution"}},
            {"sequence": 4, "event": "run_finalized", "status": "success", "error_code": "", "metadata": {}},
        ],
        "derived": {"node_timeline": timeline if timeline is not None else [{"event": "node_started", "node": "x"}]},
        "privacy_contract": "identity_free_scalars_only",
    }


class CheckReadyTests(unittest.TestCase):
    def test_missing_config_flag_means_stale_process(self):
        """readiness 里没有新字段，说明运行的是旧代码。"""
        body = _ready()
        del body["checks"]["trace_viewer_config_valid"]
        with patch.object(checker, "_request", return_value=(200, body)):
            with self.assertRaises(checker.CheckFailure) as caught:
                checker.check_ready("http://x")
        self.assertIn("重启", str(caught.exception))

    def test_invalid_token_config_is_reported(self):
        with patch.object(
            checker,
            "_request",
            return_value=(200, _ready(trace_viewer_config_valid=False)),
        ):
            with self.assertRaises(checker.CheckFailure) as caught:
                checker.check_ready("http://x")
        self.assertIn("TRACE_VIEWER_TOKEN", str(caught.exception))

    def test_not_ready_is_reported(self):
        with patch.object(
            checker,
            "_request",
            return_value=(200, {"ready": False, "checks": {}}),
        ):
            with self.assertRaises(checker.CheckFailure):
                checker.check_ready("http://x")

    def test_ready_passes(self):
        with patch.object(checker, "_request", return_value=(200, _ready())):
            self.assertTrue(checker.check_ready("http://x")["ready"])


class CapabilityTests(unittest.TestCase):
    def test_404_means_disabled_with_actionable_message(self):
        with patch.object(checker, "_request", return_value=(404, {"detail": "Not Found"})):
            with self.assertRaises(checker.CheckFailure) as caught:
                checker.check_capability("http://x")
        message = str(caught.exception)
        self.assertIn("TRACE_VIEWER_ENABLED=true", message)
        self.assertIn("重启", message)

    def test_disabled_capability_flag_fails(self):
        with patch.object(
            checker,
            "_request",
            return_value=(200, {"enabled": False, "privacy_contract": "x"}),
        ):
            with self.assertRaises(checker.CheckFailure):
                checker.check_capability("http://x")

    def test_token_gate_must_return_403(self):
        with patch.object(checker, "_request", return_value=(403, {})):
            checker.check_token_required("http://x")

        with patch.object(checker, "_request", return_value=(404, {})):
            with self.assertRaises(checker.CheckFailure) as caught:
                checker.check_token_required("http://x")
        self.assertIn("关闭", str(caught.exception))

        with patch.object(checker, "_request", return_value=(200, {})):
            with self.assertRaises(checker.CheckFailure):
                checker.check_token_required("http://x")


class RunsAndDetailTests(unittest.TestCase):
    def test_wrong_token_is_reported_clearly(self):
        with patch.object(checker, "_request", return_value=(403, {})):
            with self.assertRaises(checker.CheckFailure) as caught:
                checker.check_runs("http://x", "bad")
        self.assertIn("令牌无效", str(caught.exception))

    def test_missing_runs_array_is_reported(self):
        with patch.object(checker, "_request", return_value=(200, {"runs": None})):
            with self.assertRaises(checker.CheckFailure):
                checker.check_runs("http://x", "t")

    def test_detail_requires_node_and_finalize_events(self):
        events = [
            {"sequence": 1, "event": "run_started", "status": "ok", "error_code": "", "metadata": {}},
        ]
        with patch.object(checker, "_request", return_value=(200, _detail(events=events))):
            with self.assertRaises(checker.CheckFailure) as caught:
                checker.check_detail("http://x", "t", "run-1", attempts=2, delay_seconds=0)
        self.assertIn("可见性没生效", str(caught.exception))

    def test_detail_retries_until_terminal_event_lands(self):
        """终态事件在响应返回后才 emit，落盘是异步的，因此必须允许短暂重试。"""
        incomplete = [
            {"sequence": 1, "event": "run_started", "status": "ok", "error_code": "", "metadata": {}},
            {"sequence": 2, "event": "node_started", "status": "ok", "error_code": "", "metadata": {"node": "x"}},
            {"sequence": 3, "event": "node_completed", "status": "ok", "error_code": "", "metadata": {"node": "x"}},
        ]
        responses = [
            (200, _detail(events=incomplete)),
            (200, _detail(events=incomplete)),
            (200, _detail()),
        ]
        with patch.object(checker, "_request", side_effect=responses) as mocked:
            payload = checker.check_detail(
                "http://x", "t", "run-1", attempts=5, delay_seconds=0
            )
        self.assertEqual(payload["run"]["run_id"], "run-1")
        self.assertEqual(mocked.call_count, 3)

    def test_detail_gives_up_after_all_attempts(self):
        incomplete = [
            {"sequence": 1, "event": "run_started", "status": "ok", "error_code": "", "metadata": {}},
        ]
        with patch.object(
            checker,
            "_request",
            return_value=(200, _detail(events=incomplete)),
        ) as mocked:
            with self.assertRaises(checker.CheckFailure) as caught:
                checker.check_detail(
                    "http://x", "t", "run-1", attempts=3, delay_seconds=0
                )
        self.assertEqual(mocked.call_count, 3)
        self.assertIn("已重试 3 次", str(caught.exception))

    def test_detail_requires_non_empty_timeline(self):
        with patch.object(
            checker,
            "_request",
            return_value=(200, _detail(timeline=[])),
        ):
            with self.assertRaises(checker.CheckFailure) as caught:
                checker.check_detail("http://x", "t", "run-1")
        self.assertIn("时间轴", str(caught.exception))

    def test_detail_passes_with_full_events(self):
        with patch.object(checker, "_request", return_value=(200, _detail())):
            payload = checker.check_detail("http://x", "t", "run-1")
        self.assertEqual(payload["run"]["run_id"], "run-1")

    def test_plan_requires_run_id(self):
        with patch.object(checker, "_request", return_value=(200, {"success": True, "data": {}})):
            with self.assertRaises(checker.CheckFailure) as caught:
                checker.run_plan("http://x")
        self.assertIn("run_id", str(caught.exception))

    def test_plan_returns_run_id(self):
        with patch.object(
            checker,
            "_request",
            return_value=(200, {"success": True, "data": {"run_id": "run-42"}}),
        ):
            self.assertEqual(checker.run_plan("http://x"), "run-42")


class PrivacyAndIncrementalTests(unittest.TestCase):
    def test_user_input_in_response_is_caught(self):
        payload = _detail()
        payload["events"][0]["metadata"] = {"note": "下午想找个安静的地方走走"}
        with self.assertRaises(checker.CheckFailure) as caught:
            checker.check_privacy("http://x", "t", "run-1", payload)
        self.assertIn("疑似用户输入", str(caught.exception))

    def test_clean_response_passes(self):
        checker.check_privacy("http://x", "t", "run-1", _detail())

    def test_incremental_must_filter_by_after_seq(self):
        with patch.object(
            checker,
            "_request",
            return_value=(200, {"events": _detail()["events"]}),
        ):
            with self.assertRaises(checker.CheckFailure) as caught:
                checker.check_incremental("http://x", "t", "run-1", _detail())
        self.assertIn("after_seq", str(caught.exception))

    def test_incremental_passes_with_real_tail(self):
        with patch.object(
            checker,
            "_request",
            return_value=(200, {"events": [{"sequence": 3}, {"sequence": 4}]}),
        ):
            checker.check_incremental("http://x", "t", "run-1", _detail())


class MainFlowTests(unittest.TestCase):
    def test_disabled_viewer_exits_nonzero_with_actionable_step(self):
        def fake(url, **kwargs):
            if url.endswith("/ready"):
                return 200, _ready()
            if url.endswith("/viewer"):
                return 404, {"detail": "Not Found"}
            return 404, {}

        with patch.object(checker, "_request", side_effect=fake):
            code = checker.main(["--base-url", "http://x", "--token", "t"])
        self.assertEqual(code, 1)

    def test_missing_token_skips_but_exits_nonzero(self):
        def fake(url, **kwargs):
            if url.endswith("/ready"):
                return 200, _ready()
            if url.endswith("/viewer"):
                return 200, {"enabled": True, "privacy_contract": "x"}
            return 403, {}

        with patch.object(checker, "_request", side_effect=fake):
            code = checker.main(["--base-url", "http://x"])
        self.assertEqual(code, 1)

    def test_happy_path_exits_zero(self):
        def fake(url, **kwargs):
            if url.endswith("/ready"):
                return 200, _ready()
            if url.endswith("/viewer"):
                return 200, {"enabled": True, "privacy_contract": "x"}
            if url.endswith("/api/observability/runs"):
                if kwargs.get("headers"):
                    return 200, {"runs": [{"run_id": "run-1"}], "dropped_event_count": 0, "privacy_contract": "x"}
                return 403, {}
            if "/events?" in url:
                return 200, {"events": [{"sequence": 3}, {"sequence": 4}]}
            if "/api/observability/runs/" in url:
                return 200, _detail()
            if url.endswith("/api/activity/plan"):
                return 200, {"success": True, "data": {"run_id": "run-1"}}
            return 404, {}

        with patch.object(checker, "_request", side_effect=fake):
            code = checker.main(["--base-url", "http://x", "--token", "t"])
        self.assertEqual(code, 0)

    def test_skip_plan_avoids_planning_request(self):
        calls = []

        def fake(url, **kwargs):
            calls.append(url)
            if url.endswith("/ready"):
                return 200, _ready()
            if url.endswith("/viewer"):
                return 200, {"enabled": True, "privacy_contract": "x"}
            if url.endswith("/api/observability/runs"):
                if kwargs.get("headers"):
                    return 200, {"runs": [], "dropped_event_count": 0, "privacy_contract": "x"}
                return 403, {}
            return 404, {}

        with patch.object(checker, "_request", side_effect=fake):
            code = checker.main(["--base-url", "http://x", "--token", "t", "--skip-plan"])
        self.assertEqual(code, 0)
        self.assertFalse(any("/api/activity/plan" in url for url in calls))


if __name__ == "__main__":
    unittest.main()
