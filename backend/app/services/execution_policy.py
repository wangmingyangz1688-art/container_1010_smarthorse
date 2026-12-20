"""Mock 执行动作的安全选择策略。"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any


class ActionSelectionError(ValueError):
    """请求动作范围与方案不一致。"""


def select_executable_action_ids(
    plan: Mapping[str, Any],
    requested_action_ids: Sequence[str] | None,
) -> list[str]:
    """返回本次允许执行的动作 ID。

    - 未传 action_ids 时只选择非 optional 动作；
    - 显式空列表表示不执行；
    - optional 只有出现在显式请求中才会被选择；
    - 重复或未知 ID 直接拒绝，避免含糊或重复副作用。
    """
    actions = plan.get("executable_actions") or []
    known_ids: list[str] = []
    required_ids: list[str] = []

    for action in actions:
        action_id = str(action.get("action_id") or "").strip()
        if not action_id:
            raise ActionSelectionError("方案包含缺少 action_id 的可执行动作")
        if action_id in known_ids:
            raise ActionSelectionError(f"方案包含重复 action_id: {action_id}")
        known_ids.append(action_id)
        if action.get("is_optional") is not True:
            required_ids.append(action_id)

    if requested_action_ids is None:
        return required_ids

    selected_ids = [str(action_id).strip() for action_id in requested_action_ids]
    if any(not action_id for action_id in selected_ids):
        raise ActionSelectionError("action_ids 不能包含空值")
    if len(selected_ids) != len(set(selected_ids)):
        raise ActionSelectionError("action_ids 不能重复")

    unknown_ids = [action_id for action_id in selected_ids if action_id not in known_ids]
    if unknown_ids:
        raise ActionSelectionError(f"未知 action_id: {', '.join(unknown_ids)}")

    return selected_ids
