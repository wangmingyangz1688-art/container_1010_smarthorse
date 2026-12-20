import asyncio
import json
import unittest

from app.services.run_trace import RunTrace, bind_run_trace
from app.services.tool_gateway import (
    TOOL_EXECUTION_FAILED,
    TOOL_TIMEOUT,
    ToolCall,
    ToolGateway,
    ToolOperationError,
    ToolPolicy,
)


class _Clock:
    def __init__(self, *values):
        self._values = iter(values)

    def __call__(self):
        return next(self._values)


class ToolGatewayTests(unittest.TestCase):
    def test_call_and_policy_reject_invalid_contracts(self):
        for field_name in ("provider", "transport", "operation"):
            values = {
                "provider": "amap",
                "transport": "rest",
                "operation": "search_poi",
            }
            values[field_name] = "  "
            with self.subTest(field=field_name):
                with self.assertRaises(ValueError):
                    ToolCall(**values)

        for invalid in (0, -1):
            with self.subTest(timeout=invalid):
                with self.assertRaises(ValueError):
                    ToolPolicy(timeout_seconds=invalid)

    def test_success_executes_once_and_forwards_transport_timeout(self):
        gateway = ToolGateway(monotonic_clock=_Clock(10.0, 10.125))
        timeouts = []

        result = gateway.execute(
            ToolCall("amap", "rest", "search_poi"),
            ToolPolicy(timeout_seconds=3.0),
            lambda timeout: timeouts.append(timeout) or ["poi"],
        )

        self.assertTrue(result.success)
        self.assertEqual(result.data, ["poi"])
        self.assertIsNone(result.error_code)
        self.assertFalse(result.retryable)
        self.assertEqual(result.attempts, 1)
        self.assertEqual(result.duration_ms, 125.0)
        self.assertEqual(timeouts, [3.0])

    def test_stable_operation_failure_is_returned_without_retry(self):
        gateway = ToolGateway(monotonic_clock=_Clock(20.0, 20.01))
        attempts = []

        def fail(_timeout):
            attempts.append(1)
            raise ToolOperationError(TOOL_TIMEOUT, retryable=True)

        result = gateway.execute(
            ToolCall("amap", "rest", "search_poi"),
            ToolPolicy(timeout_seconds=3.0),
            fail,
        )

        self.assertFalse(result.success)
        self.assertIsNone(result.data)
        self.assertEqual(result.error_code, TOOL_TIMEOUT)
        self.assertTrue(result.retryable)
        self.assertEqual(result.attempts, 1)
        self.assertEqual(attempts, [1])

    def test_unexpected_exception_maps_to_execution_failed(self):
        gateway = ToolGateway(monotonic_clock=_Clock(30.0, 30.002))

        def fail(_timeout):
            raise LookupError("provider internals")

        result = gateway.execute(
            ToolCall("local", "python", "lookup"),
            ToolPolicy(timeout_seconds=1.0),
            fail,
        )

        self.assertEqual(result.error_code, TOOL_EXECUTION_FAILED)
        self.assertFalse(result.retryable)
        self.assertEqual(result.attempts, 1)

    def test_failure_trace_uses_stable_code_without_arguments_or_secret(self):
        trace = RunTrace(log_events=False)
        gateway = ToolGateway()
        secret = "amap-secret-must-not-appear"

        def fail(_timeout):
            self.assertTrue(secret)
            raise ToolOperationError(TOOL_TIMEOUT, retryable=True)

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
        ]
        self.assertEqual(len(completed), 1)
        event = completed[0]
        self.assertEqual(event["component"], "tool.amap.rest.search_poi")
        self.assertEqual(event["status"], "error")
        self.assertEqual(event["error_code"], TOOL_TIMEOUT)
        self.assertEqual(event["metadata"]["tool_error_code"], TOOL_TIMEOUT)
        self.assertEqual(event["metadata"]["attempt"], 1)
        self.assertEqual(event["metadata"]["observed_retries"], 0)
        self.assertNotIn("arguments", event["metadata"])
        self.assertNotIn("keywords", event["metadata"])
        self.assertNotIn(secret, json.dumps(trace.snapshot()))
        self.assertEqual(result.error_code, TOOL_TIMEOUT)
        summary = trace.observability_summary()
        self.assertEqual(summary["tool"]["call_count"], 1)
        self.assertEqual(summary["tool"]["error_count"], 1)

    def test_success_trace_records_provider_call_scope(self):
        trace = RunTrace(log_events=False)
        with bind_run_trace(trace):
            result = ToolGateway().execute(
                ToolCall("amap", "rest", "search_poi"),
                ToolPolicy(timeout_seconds=3.0),
                lambda _timeout: [],
            )

        event = trace.snapshot()[-1]
        self.assertTrue(result.success)
        self.assertEqual(event["status"], "ok")
        self.assertEqual(event["metadata"]["scope"], "provider_call")
        self.assertEqual(event["metadata"]["outcome"], "success")
        self.assertEqual(event["metadata"]["retryable"], False)


class AsyncToolGatewayTests(unittest.IsolatedAsyncioTestCase):
    async def test_success_executes_once_and_forwards_transport_timeout(self):
        gateway = ToolGateway(monotonic_clock=_Clock(40.0, 40.25))
        timeouts = []

        async def succeed(timeout):
            timeouts.append(timeout)
            return ["photo"]

        result = await gateway.execute_async(
            ToolCall("amap", "rest", "get_poi_photos"),
            ToolPolicy(timeout_seconds=10.0),
            succeed,
        )

        self.assertTrue(result.success)
        self.assertEqual(result.data, ["photo"])
        self.assertEqual(result.attempts, 1)
        self.assertEqual(result.duration_ms, 250.0)
        self.assertEqual(timeouts, [10.0])

    async def test_stable_async_failure_is_returned_without_retry(self):
        gateway = ToolGateway(monotonic_clock=_Clock(50.0, 50.01))
        attempts = []

        async def fail(_timeout):
            attempts.append(1)
            raise ToolOperationError(TOOL_TIMEOUT, retryable=True)

        result = await gateway.execute_async(
            ToolCall("amap", "rest", "get_poi_photos"),
            ToolPolicy(timeout_seconds=10.0),
            fail,
        )

        self.assertEqual(result.error_code, TOOL_TIMEOUT)
        self.assertTrue(result.retryable)
        self.assertEqual(result.attempts, 1)
        self.assertEqual(attempts, [1])

    async def test_unexpected_async_exception_maps_to_execution_failed(self):
        async def fail(_timeout):
            raise LookupError("provider internals")

        result = await ToolGateway().execute_async(
            ToolCall("local", "asyncio", "lookup"),
            ToolPolicy(timeout_seconds=1.0),
            fail,
        )

        self.assertEqual(result.error_code, TOOL_EXECUTION_FAILED)
        self.assertFalse(result.retryable)
        self.assertEqual(result.attempts, 1)

    async def test_caller_cancellation_propagates_without_conversion(self):
        async def cancel(_timeout):
            raise asyncio.CancelledError()

        with self.assertRaises(asyncio.CancelledError):
            await ToolGateway().execute_async(
                ToolCall("amap", "rest", "get_poi_photos"),
                ToolPolicy(timeout_seconds=10.0),
                cancel,
            )


if __name__ == "__main__":
    unittest.main()
