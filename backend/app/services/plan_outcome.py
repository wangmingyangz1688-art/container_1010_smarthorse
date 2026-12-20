"""规划结果对外投递语义。"""

from typing import Any, Mapping


DEGRADED_ERROR_CODE = "PLAN_DEGRADED"
DEGRADED_MESSAGE = "规划服务暂时无法生成可信方案，请稍后重试"


def is_degraded_plan(plan: Mapping[str, Any]) -> bool:
    """当前通用 fallback 未经过真实 POI grounding，不能作为正常方案交付。"""
    return bool(plan.get("is_fallback"))


def degraded_error_event() -> dict:
    """构造不会泄露内部异常的 SSE 降级事件。"""
    return {
        "type": "error",
        "success": False,
        "message": DEGRADED_MESSAGE,
        "error_code": DEGRADED_ERROR_CODE,
        "retryable": True,
    }
