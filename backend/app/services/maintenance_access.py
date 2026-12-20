"""维护接口的最小访问边界。"""

import secrets
from dataclasses import dataclass
from typing import Optional


@dataclass(frozen=True)
class MaintenanceAccessError(Exception):
    """维护接口访问被拒绝。"""

    status_code: int
    detail: str


def authorize_maintenance_access(
    *,
    enabled: bool,
    expected_token: str,
    provided_token: Optional[str],
) -> None:
    """校验维护开关和管理令牌。

    关闭时使用 404，避免把默认关闭的维护面暴露为可探测能力。
    """
    if not enabled:
        raise MaintenanceAccessError(404, "接口不存在")

    configured_token = expected_token.strip()
    if not configured_token:
        raise MaintenanceAccessError(503, "维护接口配置不完整")

    candidate = (provided_token or "").strip()
    if not candidate or not secrets.compare_digest(candidate, configured_token):
        raise MaintenanceAccessError(403, "维护接口令牌无效")
