"""Trace 观测查看器的最小访问边界。

与维护接口刻意分离：查看 Trace 与重建记忆是两种不同权限，
不复用维护令牌，也不共享错误类型命名。
"""

import secrets
from dataclasses import dataclass
from typing import Optional


@dataclass(frozen=True)
class TraceViewerAccessError(Exception):
    """Trace 查看器访问被拒绝。"""

    status_code: int
    detail: str


def authorize_trace_viewer_access(
    *,
    enabled: bool,
    expected_token: str,
    provided_token: Optional[str],
) -> None:
    """校验查看器开关与独立令牌。

    关闭时使用 404，避免把默认关闭的观测面暴露为可探测能力；
    令牌只允许通过 Header 传入，不接受 URL 参数。
    """
    if not enabled:
        raise TraceViewerAccessError(404, "接口不存在")

    configured_token = expected_token.strip()
    if not configured_token:
        raise TraceViewerAccessError(503, "Trace 查看器配置不完整")

    candidate = (provided_token or "").strip()
    if not candidate or not secrets.compare_digest(candidate, configured_token):
        raise TraceViewerAccessError(403, "Trace 查看器令牌无效")
