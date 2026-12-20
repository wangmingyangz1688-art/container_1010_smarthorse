import asyncio
from dataclasses import dataclass
import threading
import time
import unittest
from unittest.mock import Mock, patch

from fastmcp import Client, FastMCP

from app.services.mcp_client import MCPClientAdapter
from app.services.tool_gateway import (
    TOOL_INVALID_RESPONSE,
    TOOL_PROVIDER_REJECTED,
    TOOL_TIMEOUT,
    TOOL_UNAVAILABLE,
    ToolOperationError,
)


@dataclass
class _Tool:
    name: str
    description: str = ""


@dataclass
class _Text:
    text: str


@dataclass
class _Result:
    content: object = None
    structuredContent: object = None
    isError: bool = False


class _FakeClient:
    def __init__(self):
        self.enter_count = 0
        self.list_count = 0
        self.close_count = 0
        self.calls = []
        self.result = _Result(content=[_Text('{"ok": true}')])
        self.call_error = None
        self.enter_delay = 0.0
        self.call_delay = 0.0
        self.started = threading.Event()
        self.cancelled = threading.Event()
        self.close_error = None
        self.active = 0
        self.max_active = 0
        self.loop_ids = set()

    async def __aenter__(self):
        self.enter_count += 1
        self.loop_ids.add(id(asyncio.get_running_loop()))
        if self.enter_delay:
            await asyncio.sleep(self.enter_delay)
        return self

    async def list_tools(self):
        self.list_count += 1
        self.loop_ids.add(id(asyncio.get_running_loop()))
        return [_Tool("maps_text_search", "search")]

    async def call_tool_mcp(self, name, arguments, timeout=None):
        self.started.set()
        self.loop_ids.add(id(asyncio.get_running_loop()))
        self.calls.append((name, arguments, timeout))
        self.active += 1
        self.max_active = max(self.max_active, self.active)
        try:
            if self.call_error is not None:
                raise self.call_error
            if self.call_delay:
                await asyncio.sleep(self.call_delay)
            return self.result
        except asyncio.CancelledError:
            self.cancelled.set()
            raise
        finally:
            self.active -= 1

    async def close(self):
        self.close_count += 1
        self.loop_ids.add(id(asyncio.get_running_loop()))
        if self.close_error is not None:
            raise self.close_error


class MCPClientAdapterTests(unittest.TestCase):
    def setUp(self):
        self.clients = []

    def tearDown(self):
        for adapter in getattr(self, "adapters", []):
            try:
                adapter.close()
            except ToolOperationError:
                pass

    def _adapter(self, client=None, **kwargs):
        client = client or _FakeClient()
        self.clients.append(client)
        adapter = MCPClientAdapter(
            tool_name="amap-mcp-server",
            client_factory=lambda: client,
            init_timeout_seconds=0.5,
            discovery_timeout_seconds=0.5,
            close_timeout_seconds=0.5,
            bridge_grace_seconds=0.1,
            **kwargs,
        )
        if not hasattr(self, "adapters"):
            self.adapters = []
        self.adapters.append(adapter)
        return adapter, client

    def test_contract_validation(self):
        for field_name in (
            "init_timeout_seconds",
            "discovery_timeout_seconds",
            "close_timeout_seconds",
            "bridge_grace_seconds",
        ):
            values = {
                "init_timeout_seconds": 1.0,
                "discovery_timeout_seconds": 1.0,
                "close_timeout_seconds": 1.0,
                "bridge_grace_seconds": 1.0,
            }
            values[field_name] = 0
            with self.subTest(field=field_name):
                with self.assertRaises(ValueError):
                    MCPClientAdapter(tool_name="server", **values)
        with self.assertRaises(ValueError):
            MCPClientAdapter(tool_name="  ")

    def test_default_transport_uses_pinned_package_and_public_client(self):
        transport = Mock()
        client = Mock()
        with (
            patch(
                "app.services.mcp_client.UvxStdioTransport",
                return_value=transport,
            ) as transport_factory,
            patch(
                "app.services.mcp_client.Client",
                return_value=client,
            ) as client_factory,
        ):
            adapter = MCPClientAdapter(
                tool_name="amap-mcp-server",
                from_package="amap-mcp-server==0.1.11",
                env={"AMAP_MAPS_API_KEY": "secret"},
                init_timeout_seconds=90.0,
                discovery_timeout_seconds=20.0,
            )
            created = adapter._create_default_client()

        self.assertIs(created, client)
        transport_factory.assert_called_once_with(
            tool_name="amap-mcp-server",
            from_package="amap-mcp-server==0.1.11",
            env_vars={"AMAP_MAPS_API_KEY": "secret"},
            keep_alive=True,
        )
        client_factory.assert_called_once_with(
            transport,
            timeout=90.0,
            init_timeout=90.0,
        )

    def test_discovers_and_reuses_one_client_on_one_loop(self):
        adapter, client = self._adapter()

        tools = adapter.list_tools()
        first = adapter.call_tool_text(
            "maps_text_search",
            {"keywords": "park"},
            timeout_seconds=0.4,
        )
        second = adapter.call_tool_text(
            "maps_weather",
            {"city": "test"},
            timeout_seconds=0.3,
        )

        self.assertEqual(tools[0].name, "maps_text_search")
        self.assertEqual(first, '{"ok": true}')
        self.assertEqual(second, '{"ok": true}')
        self.assertEqual(client.enter_count, 1)
        self.assertEqual(client.list_count, 1)
        self.assertEqual([call[2] for call in client.calls], [0.4, 0.3])
        self.assertEqual(len(client.loop_ids), 1)

    def test_structured_result_and_invalid_result_are_distinct(self):
        adapter, client = self._adapter()
        client.result = _Result(structuredContent={"pois": []})
        self.assertEqual(
            adapter.call_tool_text("tool", {}, timeout_seconds=0.3),
            '{"pois": []}',
        )

        client.result = _Result()
        with self.assertRaises(ToolOperationError) as captured:
            adapter.call_tool_text("tool", {}, timeout_seconds=0.3)
        self.assertEqual(captured.exception.error_code, TOOL_INVALID_RESPONSE)

    def test_provider_error_is_not_transport_unavailable(self):
        adapter, client = self._adapter()
        client.result = _Result(
            content=[_Text("provider rejected")],
            isError=True,
        )

        with self.assertRaises(ToolOperationError) as captured:
            adapter.call_tool_text("tool", {}, timeout_seconds=0.3)

        self.assertEqual(captured.exception.error_code, TOOL_PROVIDER_REJECTED)
        self.assertFalse(captured.exception.retryable)

    def test_native_timeout_is_forwarded_and_stable(self):
        adapter, client = self._adapter()
        client.call_error = TimeoutError("slow provider")

        with self.assertRaises(ToolOperationError) as captured:
            adapter.call_tool_text("tool", {}, timeout_seconds=0.25)

        self.assertEqual(client.calls[0][2], 0.25)
        self.assertEqual(captured.exception.error_code, TOOL_TIMEOUT)
        self.assertTrue(captured.exception.retryable)

    def test_cold_start_budget_is_separate_from_call_timeout(self):
        client = _FakeClient()
        client.enter_delay = 0.08
        adapter = MCPClientAdapter(
            tool_name="amap-mcp-server",
            client_factory=lambda: client,
            init_timeout_seconds=0.2,
            discovery_timeout_seconds=0.2,
            close_timeout_seconds=0.5,
            bridge_grace_seconds=0.01,
        )
        if not hasattr(self, "adapters"):
            self.adapters = []
        self.adapters.append(adapter)

        result = adapter.call_tool_text(
            "maps_weather",
            {"city": "test"},
            timeout_seconds=0.02,
        )

        self.assertEqual(result, '{"ok": true}')
        self.assertEqual(client.enter_count, 1)
        self.assertEqual(client.calls[0][2], 0.02)

    def test_bridge_guard_cancels_a_stuck_coroutine(self):
        adapter, client = self._adapter()
        client.call_delay = 1.0

        with self.assertRaises(ToolOperationError) as captured:
            adapter.call_tool_text("tool", {}, timeout_seconds=0.01)

        self.assertEqual(captured.exception.error_code, TOOL_TIMEOUT)
        self.assertTrue(client.cancelled.wait(timeout=0.5))

    def test_concurrent_calls_share_client_without_serializing(self):
        adapter, client = self._adapter()
        client.call_delay = 0.08
        errors = []

        def invoke(index):
            try:
                adapter.call_tool_text(
                    "tool",
                    {"index": index},
                    timeout_seconds=0.4,
                )
            except Exception as exc:
                errors.append(exc)

        threads = [threading.Thread(target=invoke, args=(index,)) for index in range(3)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()

        self.assertEqual(errors, [])
        self.assertEqual(client.enter_count, 1)
        self.assertGreater(client.max_active, 1)

    def test_close_is_idempotent_and_rejects_new_calls(self):
        adapter, client = self._adapter()
        adapter.list_tools()

        adapter.close()
        adapter.close()

        self.assertTrue(adapter.closed)
        self.assertEqual(client.close_count, 1)
        with self.assertRaises(ToolOperationError) as captured:
            adapter.list_tools()
        self.assertEqual(captured.exception.error_code, TOOL_UNAVAILABLE)
        self.assertFalse(captured.exception.retryable)

    def test_close_failure_is_stable_and_still_stops_adapter(self):
        adapter, client = self._adapter()
        adapter.list_tools()
        client.close_error = RuntimeError("close failed")

        with self.assertRaises(ToolOperationError) as captured:
            adapter.close()

        self.assertEqual(captured.exception.error_code, TOOL_UNAVAILABLE)
        self.assertFalse(captured.exception.retryable)
        self.assertTrue(adapter.closed)

    def test_close_cancels_an_active_mcp_call(self):
        adapter, client = self._adapter()
        client.call_delay = 10.0
        errors = []

        def invoke():
            try:
                adapter.call_tool_text(
                    "tool",
                    {},
                    timeout_seconds=5.0,
                )
            except Exception as exc:
                errors.append(exc)

        worker = threading.Thread(target=invoke)
        worker.start()
        self.assertTrue(client.started.wait(timeout=0.5))

        adapter.close()
        worker.join(timeout=0.5)

        self.assertFalse(worker.is_alive())
        self.assertTrue(client.cancelled.is_set())
        self.assertEqual(len(errors), 1)
        self.assertIsInstance(errors[0], ToolOperationError)
        self.assertEqual(errors[0].error_code, TOOL_UNAVAILABLE)

    def test_fastmcp_in_memory_public_contract(self):
        server = FastMCP("adapter-test")

        @server.tool()
        def echo(value: str) -> dict:
            return {"value": value}

        adapter = MCPClientAdapter(
            tool_name="unused-for-in-memory",
            client_factory=lambda: Client(server),
            init_timeout_seconds=1.0,
            discovery_timeout_seconds=1.0,
            close_timeout_seconds=1.0,
            bridge_grace_seconds=0.2,
        )
        if not hasattr(self, "adapters"):
            self.adapters = []
        self.adapters.append(adapter)

        tools = adapter.list_tools()
        result = adapter.call_tool_text(
            "echo",
            {"value": "hello"},
            timeout_seconds=0.5,
        )

        self.assertEqual([tool.name for tool in tools], ["echo"])
        self.assertIn("value", tools[0].input_schema.get("properties", {}))
        self.assertIn("hello", result)


class MCPClientAdapterAsyncTests(unittest.IsolatedAsyncioTestCase):
    async def test_async_cancellation_reaches_background_mcp_task(self):
        client = _FakeClient()
        client.call_delay = 10.0
        adapter = MCPClientAdapter(
            tool_name="amap-mcp-server",
            client_factory=lambda: client,
            init_timeout_seconds=0.5,
            discovery_timeout_seconds=0.5,
            close_timeout_seconds=0.5,
            bridge_grace_seconds=0.1,
        )
        try:
            task = asyncio.create_task(
                adapter.call_tool_text_async(
                    "tool",
                    {},
                    timeout_seconds=5.0,
                )
            )
            started = await asyncio.to_thread(client.started.wait, 0.5)
            self.assertTrue(started)
            task.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await task
            cancelled = await asyncio.to_thread(client.cancelled.wait, 0.5)
            self.assertTrue(cancelled)
        finally:
            await asyncio.to_thread(adapter.close)


if __name__ == "__main__":
    unittest.main()
