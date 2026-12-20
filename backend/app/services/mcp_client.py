"""Project-owned FastMCP client boundary with real timeout and lifecycle."""

from __future__ import annotations

import asyncio
import concurrent.futures
from dataclasses import dataclass
import json
import threading
from typing import Any, Callable, Coroutine, Dict, Optional, TypeVar

from fastmcp import Client
from fastmcp.client.transports import UvxStdioTransport

from .tool_gateway import (
    TOOL_DETAIL_DISCOVERY_INCOMPLETE,
    TOOL_DETAIL_PROCESS_START_FAILED,
    TOOL_INVALID_RESPONSE,
    TOOL_PROVIDER_REJECTED,
    TOOL_TIMEOUT,
    TOOL_UNAVAILABLE,
    ToolOperationError,
)


MCPValue = TypeVar("MCPValue")
MCPClientFactory = Callable[[], Any]


@dataclass(frozen=True, slots=True)
class MCPToolInfo:
    """Public, provider-neutral subset of one discovered MCP tool."""

    name: str
    description: str
    input_schema: Dict[str, Any]


class MCPClientAdapter:
    """Expose one reusable async FastMCP session through sync/async façades."""

    def __init__(
        self,
        *,
        tool_name: str,
        from_package: Optional[str] = None,
        env: Optional[Dict[str, str]] = None,
        init_timeout_seconds: float = 20.0,
        discovery_timeout_seconds: float = 20.0,
        close_timeout_seconds: float = 8.0,
        bridge_grace_seconds: float = 2.0,
        client_factory: Optional[MCPClientFactory] = None,
    ) -> None:
        for field_name, value in (
            ("init_timeout_seconds", init_timeout_seconds),
            ("discovery_timeout_seconds", discovery_timeout_seconds),
            ("close_timeout_seconds", close_timeout_seconds),
            ("bridge_grace_seconds", bridge_grace_seconds),
        ):
            if value <= 0:
                raise ValueError(f"{field_name} must be greater than zero")
        if not tool_name.strip():
            raise ValueError("tool_name must not be empty")

        self._tool_name = tool_name
        self._from_package = from_package
        self._env = dict(env or {})
        self._init_timeout_seconds = init_timeout_seconds
        self._discovery_timeout_seconds = discovery_timeout_seconds
        self._close_timeout_seconds = close_timeout_seconds
        self._bridge_grace_seconds = bridge_grace_seconds
        self._client_factory = client_factory or self._create_default_client

        self._state_lock = threading.Lock()
        self._loop: Optional[asyncio.AbstractEventLoop] = None
        self._thread: Optional[threading.Thread] = None
        self._closing = False
        self._closed = False

        # The following fields are accessed only on the dedicated event loop.
        self._client: Any = None
        self._connect_lock: Optional[asyncio.Lock] = None
        self._inflight: set[asyncio.Task[Any]] = set()
        self._tools: tuple[MCPToolInfo, ...] = ()

    def _create_default_client(self) -> Client:
        transport = UvxStdioTransport(
            tool_name=self._tool_name,
            from_package=self._from_package,
            env_vars=self._env or None,
            keep_alive=True,
        )
        return Client(
            transport,
            # FastMCP also applies the session read timeout to the initialize
            # request.  Give a cold uvx process the full handshake budget;
            # discovery and provider calls keep their own shorter guards below.
            timeout=self._init_timeout_seconds,
            init_timeout=self._init_timeout_seconds,
        )

    def list_tools(self) -> tuple[MCPToolInfo, ...]:
        """Discover tools through the public client API."""
        return self._wait_sync(
            self._list_tools,
            timeout_seconds=(
                self._init_timeout_seconds
                + self._discovery_timeout_seconds
                + self._bridge_grace_seconds
            ),
        )

    async def list_tools_async(self) -> tuple[MCPToolInfo, ...]:
        """Async discovery façade with cancellation propagation."""
        future = self._schedule(self._list_tools)
        timeout_seconds = (
            self._init_timeout_seconds
            + self._discovery_timeout_seconds
            + self._bridge_grace_seconds
        )
        try:
            return await asyncio.wait_for(
                asyncio.wrap_future(future),
                timeout=timeout_seconds,
            )
        except asyncio.CancelledError:
            future.cancel()
            raise
        except asyncio.TimeoutError as exc:
            future.cancel()
            raise ToolOperationError(
                TOOL_TIMEOUT,
                retryable=True,
            ) from exc

    def call_tool_text(
        self,
        tool_name: str,
        arguments: Dict[str, Any],
        *,
        timeout_seconds: float,
    ) -> str:
        """Call one tool with an MCP-native timeout and return parseable text."""
        self._validate_call(tool_name, timeout_seconds)
        # Cold uvx startup/discovery has its own bounded budget. Complete it
        # before applying the shorter provider-call bridge guard below.
        self.list_tools()
        return self._wait_sync(
            lambda: self._call_tool_text(
                tool_name,
                arguments,
                timeout_seconds=timeout_seconds,
            ),
            timeout_seconds=timeout_seconds + self._bridge_grace_seconds,
        )

    async def call_tool_text_async(
        self,
        tool_name: str,
        arguments: Dict[str, Any],
        *,
        timeout_seconds: float,
    ) -> str:
        """Async façade that propagates caller cancellation to the MCP task."""
        self._validate_call(tool_name, timeout_seconds)
        await self.list_tools_async()
        future = self._schedule(
            lambda: self._call_tool_text(
                tool_name,
                arguments,
                timeout_seconds=timeout_seconds,
            )
        )
        try:
            return await asyncio.wait_for(
                asyncio.wrap_future(future),
                timeout=timeout_seconds + self._bridge_grace_seconds,
            )
        except asyncio.CancelledError:
            future.cancel()
            raise
        except asyncio.TimeoutError as exc:
            future.cancel()
            raise ToolOperationError(
                TOOL_TIMEOUT,
                retryable=True,
            ) from exc

    @property
    def closed(self) -> bool:
        with self._state_lock:
            return self._closed

    def close(self) -> None:
        """Idempotently cancel active calls, close transport, loop, and thread."""
        with self._state_lock:
            if self._closed or self._closing:
                return
            self._closing = True
            loop = self._loop
            thread = self._thread

        close_error: Optional[BaseException] = None
        if loop is not None and loop.is_running():
            future = asyncio.run_coroutine_threadsafe(
                self._close_client(),
                loop,
            )
            try:
                future.result(timeout=self._close_timeout_seconds)
            except Exception as exc:
                future.cancel()
                close_error = exc
            finally:
                loop.call_soon_threadsafe(loop.stop)

        if thread is not None:
            thread.join(timeout=self._close_timeout_seconds)
            if thread.is_alive() and close_error is None:
                close_error = TimeoutError("MCP event loop thread did not stop")

        with self._state_lock:
            self._closed = True
            self._closing = False
            self._loop = None
            self._thread = None

        if close_error is not None:
            raise ToolOperationError(
                TOOL_UNAVAILABLE,
                retryable=False,
            ) from close_error

    def _validate_call(self, tool_name: str, timeout_seconds: float) -> None:
        if not tool_name.strip():
            raise ValueError("tool_name must not be empty")
        if timeout_seconds <= 0:
            raise ValueError("timeout_seconds must be greater than zero")

    def _wait_sync(
        self,
        operation: Callable[[], Coroutine[Any, Any, MCPValue]],
        *,
        timeout_seconds: float,
    ) -> MCPValue:
        future = self._schedule(operation)
        try:
            return future.result(timeout=timeout_seconds)
        except concurrent.futures.TimeoutError as exc:
            future.cancel()
            raise ToolOperationError(
                TOOL_TIMEOUT,
                retryable=True,
            ) from exc
        except ToolOperationError:
            raise
        except Exception as exc:
            raise ToolOperationError(
                TOOL_UNAVAILABLE,
                retryable=True,
            ) from exc

    def _schedule(
        self,
        operation: Callable[[], Coroutine[Any, Any, MCPValue]],
    ) -> concurrent.futures.Future[MCPValue]:
        with self._state_lock:
            if self._closed or self._closing:
                raise ToolOperationError(
                    TOOL_UNAVAILABLE,
                    retryable=False,
                )
            if self._loop is None:
                loop = asyncio.new_event_loop()
                thread = threading.Thread(
                    target=self._run_loop,
                    args=(loop,),
                    name="smart-horse-mcp",
                    daemon=True,
                )
                self._loop = loop
                self._thread = thread
                thread.start()
            loop = self._loop
            return asyncio.run_coroutine_threadsafe(operation(), loop)

    @staticmethod
    def _run_loop(loop: asyncio.AbstractEventLoop) -> None:
        asyncio.set_event_loop(loop)
        try:
            loop.run_forever()
        finally:
            pending = asyncio.all_tasks(loop)
            for task in pending:
                task.cancel()
            if pending:
                loop.run_until_complete(
                    asyncio.gather(*pending, return_exceptions=True)
                )
            loop.run_until_complete(loop.shutdown_asyncgens())
            loop.close()

    async def _ensure_client(self) -> Any:
        if self._client is not None:
            return self._client
        if self._connect_lock is None:
            self._connect_lock = asyncio.Lock()

        async with self._connect_lock:
            if self._client is not None:
                return self._client
            client = self._client_factory()
            # 启动（拉起 uvx 子进程 + initialize）与工具发现分开捕获，
            # 否则"子进程起不来"和"工具列表拿不到"会落进同一个 TOOL_UNAVAILABLE，
            # 无法排查。只做安全子分类，顶层错误码与 retryable 语义不变。
            try:
                await asyncio.wait_for(
                    client.__aenter__(),
                    timeout=self._init_timeout_seconds,
                )
            except asyncio.CancelledError:
                await self._safe_close(client)
                raise
            except (asyncio.TimeoutError, TimeoutError) as exc:
                await self._safe_close(client)
                raise ToolOperationError(
                    TOOL_TIMEOUT,
                    retryable=True,
                    detail=TOOL_DETAIL_PROCESS_START_FAILED,
                ) from exc
            except Exception as exc:
                await self._safe_close(client)
                raise ToolOperationError(
                    TOOL_UNAVAILABLE,
                    retryable=True,
                    detail=TOOL_DETAIL_PROCESS_START_FAILED,
                ) from exc

            try:
                raw_tools = await asyncio.wait_for(
                    client.list_tools(),
                    timeout=self._discovery_timeout_seconds,
                )
                self._tools = tuple(
                    MCPToolInfo(
                        name=str(getattr(tool, "name", "")),
                        description=str(
                            getattr(tool, "description", "") or ""
                        ),
                        input_schema=self._tool_input_schema(tool),
                    )
                    for tool in raw_tools
                    if str(getattr(tool, "name", "")).strip()
                )
            except asyncio.CancelledError:
                await self._safe_close(client)
                raise
            # Python 3.10 keeps asyncio.TimeoutError separate from the
            # built-in TimeoutError; Python 3.11+ aliases them.
            except (asyncio.TimeoutError, TimeoutError) as exc:
                await self._safe_close(client)
                raise ToolOperationError(
                    TOOL_TIMEOUT,
                    retryable=True,
                    detail=TOOL_DETAIL_DISCOVERY_INCOMPLETE,
                ) from exc
            except Exception as exc:
                await self._safe_close(client)
                raise ToolOperationError(
                    TOOL_UNAVAILABLE,
                    retryable=True,
                    detail=TOOL_DETAIL_DISCOVERY_INCOMPLETE,
                ) from exc
            self._client = client
            return client

    @staticmethod
    def _tool_input_schema(tool: Any) -> Dict[str, Any]:
        schema = getattr(tool, "inputSchema", None)
        if schema is None:
            schema = getattr(tool, "input_schema", None)
        return dict(schema) if isinstance(schema, dict) else {}

    async def _list_tools(self) -> tuple[MCPToolInfo, ...]:
        current_task = asyncio.current_task()
        if current_task is not None:
            self._inflight.add(current_task)
        try:
            await self._ensure_client()
            return self._tools
        finally:
            if current_task is not None:
                self._inflight.discard(current_task)

    async def _call_tool_text(
        self,
        tool_name: str,
        arguments: Dict[str, Any],
        *,
        timeout_seconds: float,
    ) -> str:
        current_task = asyncio.current_task()
        if current_task is not None:
            self._inflight.add(current_task)
        try:
            client = await self._ensure_client()
            try:
                result = await client.call_tool_mcp(
                    tool_name,
                    dict(arguments),
                    timeout=timeout_seconds,
                )
            except asyncio.CancelledError:
                raise
            except (asyncio.TimeoutError, TimeoutError) as exc:
                raise ToolOperationError(
                    TOOL_TIMEOUT,
                    retryable=True,
                ) from exc
            except Exception as exc:
                raise ToolOperationError(
                    TOOL_UNAVAILABLE,
                    retryable=True,
                ) from exc

            if bool(getattr(result, "isError", False)):
                raise ToolOperationError(
                    TOOL_PROVIDER_REJECTED,
                    retryable=False,
                )
            return self._result_text(result)
        finally:
            if current_task is not None:
                self._inflight.discard(current_task)

    @staticmethod
    def _result_text(result: Any) -> str:
        content = getattr(result, "content", None)
        text_parts = []
        if isinstance(content, list):
            for item in content:
                text = getattr(item, "text", None)
                if isinstance(text, str) and text:
                    text_parts.append(text)
        if text_parts:
            return "\n".join(text_parts)

        structured = getattr(result, "structuredContent", None)
        if structured is None:
            structured = getattr(result, "structured_content", None)
        if structured is not None:
            try:
                return json.dumps(structured, ensure_ascii=False)
            except (TypeError, ValueError) as exc:
                raise ToolOperationError(
                    TOOL_INVALID_RESPONSE,
                    retryable=False,
                ) from exc

        raise ToolOperationError(
            TOOL_INVALID_RESPONSE,
            retryable=False,
        )

    async def _close_client(self) -> None:
        active = [task for task in self._inflight if not task.done()]
        for task in active:
            task.cancel()
        if active:
            await asyncio.gather(*active, return_exceptions=True)

        client = self._client
        self._client = None
        self._tools = ()
        if client is not None:
            await client.close()

    @staticmethod
    async def _safe_close(client: Any) -> None:
        try:
            await client.close()
        except asyncio.CancelledError:
            raise
        except Exception:
            return
