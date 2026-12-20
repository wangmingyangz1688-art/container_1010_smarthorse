"""Typed execution boundary for project-owned external tool calls."""

from __future__ import annotations

from dataclasses import dataclass
import re
import time
from typing import Awaitable, Callable, Generic, Optional, TypeVar

from .run_trace import observed_span


ToolData = TypeVar("ToolData")
MonotonicClock = Callable[[], float]

TOOL_CONFIGURATION_ERROR = "TOOL_CONFIGURATION_ERROR"
TOOL_EXECUTION_FAILED = "TOOL_EXECUTION_FAILED"
TOOL_INVALID_RESPONSE = "TOOL_INVALID_RESPONSE"
TOOL_PROVIDER_REJECTED = "TOOL_PROVIDER_REJECTED"
TOOL_TIMEOUT = "TOOL_TIMEOUT"
TOOL_UNAVAILABLE = "TOOL_UNAVAILABLE"

# ---------------------------------------------------------------------------
# 失败原因安全子分类（P6.0 第二批）
#
# 目的：把 TOOL_UNAVAILABLE / TOOL_TIMEOUT 这类聚合错误细化为可排查的原因，
# 同时**不改变**对外契约——ToolResult.error_code 仍是上面那组稳定顶层码，
# 子分类只作为附加诊断出现在 Trace 的 metadata 里。
#
# 安全约束：子分类只能由异常**类型**和 HTTP **状态码**推导，绝不从异常文本
# 里提取内容。异常消息可能包含完整请求 URL（含 API Key 查询参数）、供应商
# 原始响应或地点名称，一旦写入 Trace 就会随观测存储落盘。
# ---------------------------------------------------------------------------
TOOL_DETAIL_CONFIG_MISSING = "CONFIG_MISSING"
TOOL_DETAIL_AUTH_REJECTED = "AUTH_REJECTED"
TOOL_DETAIL_ENDPOINT_NOT_FOUND = "ENDPOINT_NOT_FOUND"
TOOL_DETAIL_RATE_LIMITED = "RATE_LIMITED"
TOOL_DETAIL_PROVIDER_UNAVAILABLE = "PROVIDER_UNAVAILABLE"
TOOL_DETAIL_PROVIDER_REJECTED = "PROVIDER_REJECTED"
TOOL_DETAIL_CONNECT_TIMEOUT = "CONNECT_TIMEOUT"
TOOL_DETAIL_READ_TIMEOUT = "READ_TIMEOUT"
TOOL_DETAIL_WRITE_TIMEOUT = "WRITE_TIMEOUT"
TOOL_DETAIL_POOL_TIMEOUT = "POOL_TIMEOUT"
TOOL_DETAIL_TLS_FAILURE = "TLS_FAILURE"
TOOL_DETAIL_DNS_FAILURE = "DNS_FAILURE"
TOOL_DETAIL_HTTP_STATUS_ERROR = "HTTP_STATUS_ERROR"
TOOL_DETAIL_INVALID_JSON = "INVALID_JSON"
TOOL_DETAIL_INVALID_SCHEMA = "INVALID_SCHEMA"
TOOL_DETAIL_PROCESS_START_FAILED = "PROCESS_START_FAILED"
TOOL_DETAIL_DISCOVERY_INCOMPLETE = "DISCOVERY_INCOMPLETE"

TOOL_ERROR_DETAILS = frozenset(
    {
        TOOL_DETAIL_CONFIG_MISSING,
        TOOL_DETAIL_AUTH_REJECTED,
        TOOL_DETAIL_ENDPOINT_NOT_FOUND,
        TOOL_DETAIL_RATE_LIMITED,
        TOOL_DETAIL_PROVIDER_UNAVAILABLE,
        TOOL_DETAIL_PROVIDER_REJECTED,
        TOOL_DETAIL_CONNECT_TIMEOUT,
        TOOL_DETAIL_READ_TIMEOUT,
        TOOL_DETAIL_WRITE_TIMEOUT,
        TOOL_DETAIL_POOL_TIMEOUT,
        TOOL_DETAIL_TLS_FAILURE,
        TOOL_DETAIL_DNS_FAILURE,
        TOOL_DETAIL_HTTP_STATUS_ERROR,
        TOOL_DETAIL_INVALID_JSON,
        TOOL_DETAIL_INVALID_SCHEMA,
        TOOL_DETAIL_PROCESS_START_FAILED,
        TOOL_DETAIL_DISCOVERY_INCOMPLETE,
    }
)

# 只有拿到真实异常对象时才会用到的类型名（httpx 是可选的导入，
# 避免该模块在无 httpx 环境下无法导入）。
_STATUS_DETAIL_MAP = {
    401: TOOL_DETAIL_AUTH_REJECTED,
    403: TOOL_DETAIL_AUTH_REJECTED,
    404: TOOL_DETAIL_ENDPOINT_NOT_FOUND,
    408: TOOL_DETAIL_CONNECT_TIMEOUT,
    429: TOOL_DETAIL_RATE_LIMITED,
}


def classify_http_status(status_code: int) -> str:
    """HTTP 状态码 → 安全子分类；不读取响应体。"""
    if status_code in _STATUS_DETAIL_MAP:
        return _STATUS_DETAIL_MAP[status_code]
    if status_code >= 500:
        return TOOL_DETAIL_PROVIDER_UNAVAILABLE
    return TOOL_DETAIL_HTTP_STATUS_ERROR


def classify_transport_exception(exc: BaseException) -> Optional[str]:
    """传输层异常 → 安全子分类。

    只使用异常类型，不使用 ``str(exc)``：该文本常包含完整 URL 与查询参数。
    """
    name = type(exc).__name__
    if name == "ConnectTimeout":
        return TOOL_DETAIL_CONNECT_TIMEOUT
    if name == "ReadTimeout":
        return TOOL_DETAIL_READ_TIMEOUT
    if name == "WriteTimeout":
        return TOOL_DETAIL_WRITE_TIMEOUT
    if name == "PoolTimeout":
        return TOOL_DETAIL_POOL_TIMEOUT
    if name == "ConnectError":
        # 连接阶段失败：DNS 解析失败与 TLS 握手失败在类型上不可区分
        # （httpx 共用 ConnectError），因此统一记为连接建立失败，
        # 不解析异常文本来猜测具体原因。
        return TOOL_DETAIL_DNS_FAILURE
    if name in {"HTTPStatusError", "HTTPError"}:
        status_code = getattr(getattr(exc, "response", None), "status_code", None)
        if isinstance(status_code, int):
            return classify_http_status(status_code)
        return TOOL_DETAIL_HTTP_STATUS_ERROR
    if name in {"ProxyError", "UnsupportedProtocol", "ProtocolError"}:
        return TOOL_DETAIL_HTTP_STATUS_ERROR
    if name in {"InvalidURL", "InvalidSchema"}:
        return TOOL_DETAIL_CONFIG_MISSING
    return None


def normalize_error_detail(detail: Optional[str]) -> Optional[str]:
    """只放行闭集内的子分类，防止调用方自由文本进入 Trace。"""
    if not detail:
        return None
    candidate = str(detail).strip()
    return candidate if candidate in TOOL_ERROR_DETAILS else None


# 供应商业务错误码的形状：大写字母、数字、下划线（如 INVALID_USER_KEY、
# DAILY_QUERY_OVER_LIMIT、CUQPS_HAS_EXCEEDED_THE_LIMIT）。
# 高德的 info 字段在某些错误下会回显请求参数（含用户关键词），因此这里只接受
# 严格匹配该形状的短串：任何中文、空格、标点、URL 或超长文本一律丢弃。
_PROVIDER_CODE_PATTERN = re.compile(r"^[A-Z][A-Z0-9_]{2,39}$")


def extract_provider_code(info: Any) -> Optional[str]:
    """从供应商错误信息里提取稳定错误码，提取不到就返回 None。

    这是隐私边界的一部分：只在文本**整体**符合供应商错误码形状时才保留，
    不做子串搜索，避免把"关键词 + 码"这类拼接文本中的用户内容带出来。
    """
    if info is None or not isinstance(info, str):
        return None
    candidate = info.strip()
    if not candidate:
        return None
    return candidate if _PROVIDER_CODE_PATTERN.match(candidate) else None


def resolve_error_detail(
    *,
    provider_code: Optional[str] = None,
    detail: Optional[str] = None,
) -> Optional[str]:
    """决定进入 Trace 的失败原因：供应商错误码优先于通用子分类。

    两者互斥而不是拼接：供应商码更能定性（INVALID_USER_KEY vs
    CUQPS_HAS_EXCEEDED_THE_LIMIT），而下游的展示与白名单只需处理一个字段。
    """
    return extract_provider_code(provider_code) or normalize_error_detail(detail)


@dataclass(frozen=True, slots=True)
class ToolCall:
    """Non-sensitive identity of one provider operation."""

    provider: str
    transport: str
    operation: str

    def __post_init__(self) -> None:
        for field_name in ("provider", "transport", "operation"):
            if not getattr(self, field_name).strip():
                raise ValueError(f"{field_name} must not be empty")

    @property
    def component(self) -> str:
        return f"tool.{self.provider}.{self.transport}.{self.operation}"


@dataclass(frozen=True, slots=True)
class ToolPolicy:
    """Transport policy applied by one adapter call."""

    timeout_seconds: float

    def __post_init__(self) -> None:
        if self.timeout_seconds <= 0:
            raise ValueError("timeout_seconds must be greater than zero")


@dataclass(frozen=True, slots=True)
class ToolResult(Generic[ToolData]):
    """Stable internal result without changing public service contracts."""

    data: Optional[ToolData]
    error_code: Optional[str]
    retryable: bool
    attempts: int
    duration_ms: float

    @property
    def success(self) -> bool:
        return self.error_code is None


class ToolOperationError(RuntimeError):
    """Adapter failure carrying a stable, provider-neutral reason.

    ``detail`` 是可选的**安全子分类**（闭集，见 ``TOOL_ERROR_DETAILS``），
    只用于观测，不参与对外错误码；非法值会被静默丢弃而不是原样透传。
    """

    def __init__(
        self,
        error_code: str,
        *,
        retryable: bool,
        detail: Optional[str] = None,
        provider_code: Optional[str] = None,
    ) -> None:
        if not error_code:
            raise ValueError("error_code must not be empty")
        self.error_code = error_code
        self.retryable = retryable
        # detail 最终只有一个值：供应商错误码优先，否则用通用子分类。
        self.detail = resolve_error_detail(
            provider_code=provider_code,
            detail=detail,
        )
        super().__init__(error_code)


class ToolGateway:
    """Execute exactly one adapter attempt with typed result and Trace."""

    def __init__(
        self,
        *,
        monotonic_clock: MonotonicClock = time.perf_counter,
    ) -> None:
        self._clock = monotonic_clock

    def execute(
        self,
        call: ToolCall,
        policy: ToolPolicy,
        operation: Callable[[float], ToolData],
    ) -> ToolResult[ToolData]:
        """Run one attempt; the adapter must apply the supplied timeout."""
        started = self._clock()
        try:
            with observed_span(
                call.component,
                kind="tool",
                metadata={
                    "provider": call.provider,
                    "transport": call.transport,
                    "operation": call.operation,
                    "scope": "provider_call",
                    "timeout_seconds": policy.timeout_seconds,
                    "attempt": 1,
                    "observed_retries": 0,
                },
            ) as details:
                try:
                    data = operation(policy.timeout_seconds)
                except ToolOperationError as exc:
                    # 保留 tool_error_code 供子调用方读取；顶层 error_code 由
                    # span 的异常分支写入，两者都要有。detail 是安全子分类，
                    # 只进观测，不改变对外错误码。
                    details.update(
                        {
                            "outcome": "error",
                            "tool_error_code": exc.error_code,
                            "tool_error_detail": exc.detail,
                            "retryable": exc.retryable,
                        }
                    )
                    raise
                except Exception as exc:
                    failure = ToolOperationError(
                        TOOL_EXECUTION_FAILED,
                        retryable=False,
                    )
                    details.update(
                        {
                            "outcome": "error",
                            "tool_error_code": failure.error_code,
                            "retryable": failure.retryable,
                        }
                    )
                    raise failure from exc

                details.update(
                    {
                        "outcome": "success",
                        "retryable": False,
                    }
                )
            return ToolResult(
                data=data,
                error_code=None,
                retryable=False,
                attempts=1,
                duration_ms=self._elapsed_ms(started),
            )
        except ToolOperationError as exc:
            return ToolResult(
                data=None,
                error_code=exc.error_code,
                retryable=exc.retryable,
                attempts=1,
                duration_ms=self._elapsed_ms(started),
            )

    async def execute_async(
        self,
        call: ToolCall,
        policy: ToolPolicy,
        operation: Callable[[float], Awaitable[ToolData]],
    ) -> ToolResult[ToolData]:
        """Await one attempt while preserving caller cancellation."""
        started = self._clock()
        try:
            with observed_span(
                call.component,
                kind="tool",
                metadata={
                    "provider": call.provider,
                    "transport": call.transport,
                    "operation": call.operation,
                    "scope": "provider_call",
                    "timeout_seconds": policy.timeout_seconds,
                    "attempt": 1,
                    "observed_retries": 0,
                },
            ) as details:
                try:
                    data = await operation(policy.timeout_seconds)
                except ToolOperationError as exc:
                    details.update(
                        {
                            "outcome": "error",
                            "tool_error_code": exc.error_code,
                            "tool_error_detail": exc.detail,
                            "retryable": exc.retryable,
                        }
                    )
                    raise
                except Exception as exc:
                    failure = ToolOperationError(
                        TOOL_EXECUTION_FAILED,
                        retryable=False,
                    )
                    details.update(
                        {
                            "outcome": "error",
                            "tool_error_code": failure.error_code,
                            "retryable": failure.retryable,
                        }
                    )
                    raise failure from exc

                details.update(
                    {
                        "outcome": "success",
                        "retryable": False,
                    }
                )
            return ToolResult(
                data=data,
                error_code=None,
                retryable=False,
                attempts=1,
                duration_ms=self._elapsed_ms(started),
            )
        except ToolOperationError as exc:
            return ToolResult(
                data=None,
                error_code=exc.error_code,
                retryable=exc.retryable,
                attempts=1,
                duration_ms=self._elapsed_ms(started),
            )

    def _elapsed_ms(self, started: float) -> float:
        return round((self._clock() - started) * 1000, 3)


_tool_gateway = ToolGateway()


def get_tool_gateway() -> ToolGateway:
    return _tool_gateway
