import unittest
from concurrent.futures import ThreadPoolExecutor

from app.services.run_trace import (
    RunTrace,
    bind_run_trace,
    create_run_id,
    observed_span,
    propagate_run_trace,
)


class RunTraceTests(unittest.TestCase):
    def test_run_ids_are_unique_and_events_are_ordered(self):
        first_id = create_run_id()
        second_id = create_run_id()
        self.assertNotEqual(first_id, second_id)

        trace = RunTrace(first_id, log_events=False)
        trace.emit("started", "test")
        trace.emit("completed", "test", plan_id="plan-1")

        events = trace.snapshot()
        self.assertEqual([event["sequence"] for event in events], [1, 2])
        self.assertTrue(all(event["run_id"] == first_id for event in events))
        self.assertEqual(events[-1]["plan_id"], "plan-1")

    def test_sensitive_metadata_is_redacted(self):
        trace = RunTrace(log_events=False)
        trace.emit(
            "event",
            "test",
            metadata={
                "contact_phone": "13800138000",
                "message": "private request",
                "safe_count": 3,
                "nested": {"api_key": "secret", "mode": "fast"},
            },
        )

        metadata = trace.snapshot()[0]["metadata"]
        self.assertEqual(metadata["contact_phone"], "[REDACTED]")
        self.assertEqual(metadata["message"], "[REDACTED]")
        self.assertEqual(metadata["nested"]["api_key"], "[REDACTED]")
        self.assertEqual(metadata["nested"]["mode"], "fast")

    def test_spans_capture_parent_usage_and_thread_context(self):
        trace = RunTrace(log_events=False)

        def worker():
            with observed_span(
                "planner.tool.search",
                kind="tool",
                metadata={"observed_retries": 1},
            ):
                return "ok"

        with bind_run_trace(trace):
            with observed_span("planner.context", kind="node"):
                wrapped = propagate_run_trace(worker)
                with ThreadPoolExecutor(max_workers=1) as executor:
                    self.assertEqual(executor.submit(wrapped).result(), "ok")
                with observed_span(
                    "planner.llm.intent",
                    kind="llm",
                    metadata={
                        "usage_reported": False,
                        "total_tokens": None,
                    },
                ) as details:
                    details.update(
                        {
                            "usage_reported": True,
                            "prompt_tokens": 7,
                            "completion_tokens": 5,
                            "total_tokens": 12,
                        }
                    )

        completed = [
            event
            for event in trace.snapshot()
            if event["event"] == "span_completed"
        ]
        parent_id = next(
            event["metadata"]["span_id"]
            for event in completed
            if event["component"] == "planner.context"
        )
        child_events = [
            event
            for event in completed
            if event["component"] != "planner.context"
        ]
        self.assertTrue(
            all(
                event["metadata"]["parent_span_id"] == parent_id
                for event in child_events
            )
        )
        summary = trace.observability_summary()
        self.assertEqual(summary["node"]["call_count"], 1)
        self.assertEqual(summary["llm"]["token_count"], 12)
        self.assertEqual(summary["llm"]["usage_coverage"], 1.0)
        self.assertEqual(summary["tool"]["call_count"], 1)
        self.assertEqual(summary["observed_retry_count"], 1)

    def test_span_records_error_and_reraises(self):
        trace = RunTrace(log_events=False)

        with self.assertRaisesRegex(RuntimeError, "boom"):
            with bind_run_trace(trace):
                with observed_span("planner.failure"):
                    raise RuntimeError("boom")

        completed = trace.snapshot()[-1]
        self.assertEqual(completed["event"], "span_completed")
        self.assertEqual(completed["status"], "error")
        self.assertEqual(completed["error_code"], "RuntimeError")

    def test_token_counts_are_safe_but_auth_tokens_are_redacted(self):
        trace = RunTrace(log_events=False)
        trace.emit(
            "usage",
            "test",
            metadata={"token_count": 12, "auth_token": "secret"},
        )

        metadata = trace.snapshot()[0]["metadata"]
        self.assertEqual(metadata["token_count"], 12)
        self.assertEqual(metadata["auth_token"], "[REDACTED]")

    def test_partial_usage_keeps_token_and_cost_unknown(self):
        trace = RunTrace(log_events=False)

        with bind_run_trace(trace):
            with observed_span(
                "planner.llm.intent",
                kind="llm",
                metadata={
                    "usage_reported": True,
                    "total_tokens": 12,
                    "estimated_cost": 0.01,
                },
            ):
                pass
            with observed_span(
                "planner.llm.plan",
                kind="llm",
                metadata={"usage_reported": False},
            ):
                pass

        summary = trace.observability_summary()["llm"]
        self.assertEqual(summary["usage_coverage"], 0.5)
        self.assertIsNone(summary["token_count"])
        self.assertIsNone(summary["estimated_cost"])

    def test_concurrent_bound_traces_are_isolated(self):
        traces = [RunTrace(log_events=False), RunTrace(log_events=False)]

        def record(trace, component):
            with bind_run_trace(trace):
                with observed_span(component, kind="node"):
                    return trace.run_id

        with ThreadPoolExecutor(max_workers=2) as executor:
            futures = [
                executor.submit(record, traces[index], f"planner.request.{index}")
                for index in range(2)
            ]
            self.assertEqual(
                [future.result() for future in futures],
                [trace.run_id for trace in traces],
            )

        for index, trace in enumerate(traces):
            completed = [
                event
                for event in trace.snapshot()
                if event["event"] == "span_completed"
            ]
            self.assertEqual(len(completed), 1)
            self.assertEqual(
                completed[0]["component"],
                f"planner.request.{index}",
            )

if __name__ == "__main__":
    unittest.main()
