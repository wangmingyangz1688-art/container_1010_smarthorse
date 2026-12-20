"""watch_trace_stream 的测试。

只测纯函数（一行摘要的构造），不启动服务、不发请求。
"""

import unittest

import watch_trace_stream as watcher


class DescribeTests(unittest.TestCase):
    def test_describes_node_and_kind(self):
        event = {
            "event": "node_started",
            "duration_ms": None,
            "metadata": {"node": "intent_resolution"},
        }
        self.assertEqual(watcher.describe(event), "node=intent_resolution")

    def test_describes_tool_span_with_provider_and_duration(self):
        event = {
            "event": "span_completed",
            "duration_ms": 187.4,
            "metadata": {
                "kind": "tool",
                "provider": "amap",
                "operation": "search_poi",
            },
        }
        self.assertEqual(
            watcher.describe(event),
            "kind=tool · provider=amap · op=search_poi · dur=187.4ms",
        )

    def test_describes_quality_check(self):
        event = {
            "event": "planner_quality_checked",
            "duration_ms": None,
            "metadata": {"passed": False, "score": 82, "issue_count": 1},
        }
        self.assertEqual(
            watcher.describe(event),
            "passed=False · score=82 · issues=1",
        )

    def test_describes_provider_error_code(self):
        event = {
            "event": "span_completed",
            "duration_ms": 89.6,
            "metadata": {"provider": "amap", "tool_error_detail": "INVALID_USER_KEY"},
        }
        self.assertEqual(
            watcher.describe(event),
            "provider=amap · detail=INVALID_USER_KEY · dur=89.6ms",
        )

    def test_empty_metadata_does_not_crash(self):
        self.assertEqual(watcher.describe({"event": "run_started"}), "")
        self.assertEqual(
            watcher.describe({"event": "x", "duration_ms": None, "metadata": {}}),
            "",
        )


if __name__ == "__main__":
    unittest.main()
