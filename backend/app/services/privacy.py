"""日志隐私辅助函数。"""

from typing import Optional


def mask_phone(phone: Optional[str]) -> str:
    """返回可用于日志的脱敏电话，不回显异常短值。"""
    normalized = "".join(str(phone or "").split())
    if not normalized:
        return "未提供"
    if len(normalized) < 8:
        return "****"
    return f"{normalized[:3]}****{normalized[-4:]}"
