"""Mock execution orchestration for confirmed activity-plan actions."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Callable, List, Optional, Protocol

from .planner_poi_rules import _is_avoided_place


class MockExecutionService(Protocol):
    """Operations required from the current Mock execution service."""

    def book_restaurant(self, **kwargs: Any) -> dict:
        ...

    def book_activity_tickets(self, **kwargs: Any) -> dict:
        ...

    def order_delivery(self, **kwargs: Any) -> dict:
        ...

    def check_queue_status(self, **kwargs: Any) -> dict:
        ...


@dataclass(frozen=True, slots=True)
class PlannerExecutionServices:
    """Process-level dependencies used by one stateless execution runtime."""

    get_mock_service: Callable[[], MockExecutionService]
    now: Callable[[], datetime]


class PlannerExecutionRuntime:
    """Execute confirmed Mock actions without retaining request-scoped state."""

    def __init__(
        self,
        *,
        services: PlannerExecutionServices,
    ) -> None:
        self._services = services

    def execute_actions(
        self,
        plan: dict,
        action_ids: Optional[List[str]] = None,
    ) -> dict:
        """Execute selected actions and preserve the existing result contract."""
        mock_service = self._services.get_mock_service()

        all_actions = plan.get("executable_actions", [])
        if action_ids is not None:
            actions_to_run = [
                action
                for action in all_actions
                if action.get("action_id") in action_ids
            ]
        else:
            actions_to_run = all_actions

        results: List[dict] = []
        all_success = True

        for action in actions_to_run:
            action_type = action.get("action_type", "")
            params = action.get("params", {})
            action_id = action.get("action_id", "unknown")
            description = action.get("description", "")
            started_at = self._services.now().isoformat(timespec="seconds")

            print(f"  [EXEC] 执行动作 [{action_id}]: {description}")

            try:
                result = self._execute_action(
                    mock_service,
                    action_type,
                    params,
                    plan,
                )
                completed_at = self._services.now().isoformat(
                    timespec="seconds"
                )
                success = result.get("success", False)
                status = "success" if success else "failed"
                status_text = "已完成" if success else "执行失败"
                fallback = (
                    build_fallback_action(action, plan, result)
                    if not success
                    else None
                )

                results.append(
                    {
                        "action_id": action_id,
                        "action_type": action_type,
                        "description": description,
                        "status": status,
                        "status_text": status_text,
                        "started_at": started_at,
                        "completed_at": completed_at,
                        "timeline": _execution_timeline(
                            started_at,
                            completed_at,
                            status,
                            status_text,
                        ),
                        "retryable": not success,
                        "fallback_action": (
                            fallback.get("action") if fallback else None
                        ),
                        "fallback_reason": (
                            fallback.get("reason") if fallback else None
                        ),
                        **result,
                    }
                )

                if not success:
                    all_success = False

            except Exception as exc:
                all_success = False
                completed_at = self._services.now().isoformat(
                    timespec="seconds"
                )
                fallback = build_fallback_action(
                    action,
                    plan,
                    {"message": str(exc)},
                )
                results.append(
                    {
                        "action_id": action_id,
                        "action_type": action_type,
                        "description": description,
                        "status": "failed",
                        "status_text": "执行异常",
                        "started_at": started_at,
                        "completed_at": completed_at,
                        "timeline": _execution_timeline(
                            started_at,
                            completed_at,
                            "failed",
                            "执行异常",
                        ),
                        "retryable": True,
                        "fallback_action": (
                            fallback.get("action") if fallback else None
                        ),
                        "fallback_reason": (
                            fallback.get("reason") if fallback else None
                        ),
                        "success": False,
                        "message": f"执行异常: {str(exc)}",
                    }
                )

        summary_parts = []
        for result in results:
            status = "[OK]" if result.get("success") else "[ERR]"
            summary_parts.append(
                f"{status} {result.get('description', '')}"
            )

        return {
            "plan_id": plan.get("plan_id", ""),
            "all_success": all_success,
            "results": results,
            "summary": "\n".join(summary_parts),
        }

    @staticmethod
    def _execute_action(
        mock_service: MockExecutionService,
        action_type: str,
        params: dict,
        plan: dict,
    ) -> dict:
        if action_type == "book_restaurant":
            return mock_service.book_restaurant(
                restaurant_name=params.get("restaurant_name", ""),
                city=plan.get("city", ""),
                party_size=params.get("party_size", 2),
                time=params.get("time", "17:00"),
                contact_name=params.get("contact_name", "用户"),
                contact_phone=params.get(
                    "contact_phone",
                    "13800138000",
                ),
            )
        if action_type == "book_activity":
            return mock_service.book_activity_tickets(
                venue_name=params.get("venue_name", ""),
                city=plan.get("city", ""),
                ticket_count=params.get("ticket_count", 1),
                time=params.get("time", "14:00"),
            )
        if action_type == "order_delivery":
            return mock_service.order_delivery(
                item_type=params.get("item_type", "cake"),
                item_name=params.get("item_name", "蛋糕"),
                delivery_address=params.get("delivery_address", ""),
                delivery_time=params.get("delivery_time", "17:30"),
            )
        if action_type == "check_queue":
            return mock_service.check_queue_status(
                restaurant_name=params.get("restaurant_name", ""),
                city=plan.get("city", ""),
            )
        return {
            "success": False,
            "message": f"未知动作类型: {action_type}",
        }


def _execution_timeline(
    started_at: str,
    completed_at: str,
    status: str,
    status_text: str,
) -> List[dict]:
    return [
        {
            "status": "pending",
            "text": "待确认",
            "time": started_at,
            "done": True,
        },
        {
            "status": "processing",
            "text": "执行中",
            "time": started_at,
            "done": True,
        },
        {
            "status": status,
            "text": status_text,
            "time": completed_at,
            "done": True,
        },
    ]


def build_fallback_action(
    action: dict,
    plan: dict,
    result: dict,
) -> Optional[dict]:
    """Build the existing retry or alternative action after a failure."""
    action_type = action.get("action_type", "")
    params = dict(action.get("params", {}) or {})
    message = result.get("message", "")
    original_description = (
        re.sub(
            r"^(重试)+",
            "",
            str(action.get("description", "该动作")),
        ).strip()
        or "该动作"
    )

    if action_type == "book_restaurant":
        original_name = params.get("restaurant_name", "原餐厅")
        party_size = params.get("party_size", 2)
        time = params.get("time", "17:00")
        fallback_name = pick_fallback_restaurant_name(
            plan,
            original_name,
        )
        fallback_action = {
            "action_id": f"{action.get('action_id', 'act')}_fallback",
            "action_type": "book_restaurant",
            "description": (
                f"改约{fallback_name} {party_size}人桌 {time}"
            ),
            "params": {
                **params,
                "restaurant_name": fallback_name,
                "party_size": party_size,
                "time": time,
            },
            "is_optional": False,
            "estimated_cost": action.get("estimated_cost", 0),
        }
        return {
            "action": fallback_action,
            "reason": (
                f"{original_name}当前不可订或无位，"
                f"已准备同城更稳妥的备选餐厅；"
                f"{message or '可直接改约。'}"
            ),
        }

    if action_type == "book_activity":
        venue_name = (
            params.get("venue_name")
            or action.get("params", {}).get("venue_name")
            or "原活动"
        )
        ticket_count = params.get("ticket_count", 1)
        fallback_venue = pick_activity_fallback_name(
            plan,
            venue_name,
        )
        fallback_action = {
            "action_id": (
                f"{action.get('action_id', 'act')}_fallback_free"
            ),
            "action_type": "book_activity",
            "description": (
                f"改为备选活动：{fallback_venue} x{ticket_count}"
            ),
            "params": {
                **params,
                "venue_name": fallback_venue,
                "ticket_count": ticket_count,
                "time": params.get("time", "14:00"),
                "ticket_mode": "free_or_no_reservation",
            },
            "is_optional": False,
            "estimated_cost": 0,
        }
        return {
            "action": fallback_action,
            "reason": (
                f"{venue_name}可能无票或预约名额不足，"
                "已准备不同于原地点的同类/低门槛备选活动。"
            ),
        }

    if action_type == "order_delivery":
        fallback_action = {
            **action,
            "action_id": f"{action.get('action_id', 'act')}_retry",
            "description": (
                "重试"
                f"{original_description if original_description != '该动作' else '配送下单'}"
            ),
        }
        return {
            "action": fallback_action,
            "reason": (
                "配送下单可重试；如果仍失败，"
                "建议改为到店自取或更换配送时间。"
            ),
        }

    return {
        "action": {
            **action,
            "action_id": f"{action.get('action_id', 'act')}_retry",
            "description": f"重试{original_description}",
        },
        "reason": "该动作失败后可以重试一次。",
    }


def pick_fallback_restaurant_name(
    plan: dict,
    original_name: str,
) -> str:
    """Choose a contextual restaurant alternative."""
    plan_text = json.dumps(plan, ensure_ascii=False)
    if any(word in plan_text for word in ["孩子", "亲子", "老婆"]):
        candidates = [
            "附近亲子友好餐厅",
            "轻松家庭餐厅",
            "有儿童座椅的邻近餐厅",
        ]
    elif any(
        word in plan_text
        for word in ["失恋", "散心", "一个人", "安静"]
    ):
        candidates = [
            "安静一人食餐厅",
            "附近安静咖啡简餐",
            "邻近轻食小馆",
        ]
    else:
        candidates = [
            "附近评价较稳餐厅",
            "邻近可预约餐厅",
            "转场方便的备选餐厅",
        ]

    for name in candidates:
        if name != original_name:
            return name
    return f"{original_name}附近备选餐厅"


def pick_activity_fallback_name(
    plan: dict,
    original_name: str,
) -> str:
    """Choose a different activity venue or a free alternative."""
    plan_text = json.dumps(plan, ensure_ascii=False)
    source_text = f"{original_name}{plan_text}"
    if any(word in source_text for word in ["棋牌", "麻将"]):
        candidates = [
            "附近另一家棋牌室",
            "同区麻将馆备选",
            "邻近可预约棋牌茶室",
        ]
    elif any(word in source_text for word in ["电影", "影院", "影城"]):
        candidates = [
            "附近另一家影城",
            "同区可购票电影院",
            "邻近商场影院",
        ]
    elif any(word in source_text for word in ["KTV", "唱歌"]):
        candidates = [
            "附近另一家KTV",
            "同区可预订量贩KTV",
            "邻近K歌房",
        ]
    else:
        candidates = []

    for name in candidates:
        if (
            name != original_name
            and not _is_avoided_place(name, [original_name])
        ):
            return name
    return pick_free_activity_name(plan, original_name)


def pick_free_activity_name(
    plan: dict,
    original_name: str,
) -> str:
    """Prefer an existing free/no-reservation item before generic options."""
    for item in plan.get("timeline", []):
        if item.get("activity_type") in ("play", "extra"):
            name = item.get("venue_name") or item.get("title")
            if (
                name
                and name != original_name
                and not item.get("booking_available")
            ):
                return name
    plan_text = json.dumps(plan, ensure_ascii=False)
    if any(word in plan_text for word in ["雨", "高温", "室内"]):
        return "附近室内商场/书店咖啡馆"
    if any(word in plan_text for word in ["约会", "女朋友", "拍照"]):
        return "附近商圈拍照散步点"
    if any(word in plan_text for word in ["孩子", "亲子"]):
        return "附近免费亲子公园"
    return "附近免费公园/商圈"
