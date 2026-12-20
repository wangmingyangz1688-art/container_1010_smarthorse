"""Parsing and degraded fallback contracts for planner responses."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Callable, Optional


@dataclass(frozen=True, slots=True)
class PlannerResponseServices:
    """Deterministic dependencies used while materializing plan responses."""

    safe_parse_json: Callable[[str], Optional[dict]]
    offset_location: Callable[..., dict]
    now: Callable[[], datetime]
    new_uuid_hex: Callable[[], str]


class PlannerResponseRuntime:
    """Materialize plan output without retaining request-scoped state."""

    def __init__(
        self,
        *,
        services: PlannerResponseServices,
    ) -> None:
        self._services = services

    def parse_plan_response(
        self,
        response: str,
        request: dict,
        parsed_intent: dict,
    ) -> dict:
        """Parse a planner response and preserve existing field defaults."""
        plan = self._services.safe_parse_json(response)

        if plan is not None:
            plan.setdefault("plan_id", self._new_plan_id())
            plan.setdefault("city", request.get("city", "北京"))
            plan.setdefault(
                "date",
                request.get(
                    "date",
                    self._services.now().strftime("%Y-%m-%d"),
                ),
            )
            plan.setdefault(
                "group_type",
                parsed_intent.get("group_type", "family"),
            )
            plan.setdefault("group_summary", "")
            plan.setdefault(
                "start_time",
                request.get("start_time", "14:00"),
            )
            plan.setdefault("end_time", "20:00")
            plan.setdefault("timeline", [])
            plan.setdefault("weather_summary", "")
            plan.setdefault(
                "budget",
                {
                    "activities": 0,
                    "dining": 0,
                    "transportation": 0,
                    "extras": 0,
                    "total": 0,
                },
            )
            plan.setdefault("executable_actions", [])
            plan.setdefault("share_message", "")
            plan.setdefault("overall_tips", "")
            print("  [OK] 方案解析成功")
            return plan

        print("  [WARN] 方案解析失败，使用备用方案")
        fallback_request = {
            **request,
            "fallback_reason": "planner_json_parse_failed",
        }
        return self.create_fallback_plan(fallback_request)

    def create_fallback_plan(self, request: dict) -> dict:
        """Create the existing generic plan marked explicitly as degraded."""
        city = request.get("city") or "当前位置"
        date_str = request.get(
            "date",
            self._services.now().strftime("%Y-%m-%d"),
        )
        start_time = request.get("start_time", "14:00")
        start_h = int(start_time.split(":")[0])
        duration = request.get("duration_hours", 4)
        home_location = request.get("home_location")

        plan_id = self._new_plan_id()

        return {
            "plan_id": plan_id,
            "is_fallback": True,
            "fallback_reason": request.get(
                "fallback_reason",
                "planner_failed_or_json_parse_failed",
            ),
            "city": city,
            "district": request.get("district", ""),
            "date": date_str,
            "group_type": request.get("group_type", "family"),
            "group_summary": "家庭出游",
            "start_time": start_time,
            "end_time": f"{min(start_h + duration, 23):02d}:00",
            "timeline": [
                {
                    "order": 1,
                    "start_time": start_time,
                    "end_time": f"{start_h}:20",
                    "activity_type": "transport",
                    "title": "出发",
                    "description": "从家出发前往目的地",
                    "venue_name": "",
                    "venue_address": "",
                    "venue_location": self._services.offset_location(
                        home_location
                    ),
                    "transportation": "步行",
                    "travel_minutes": 20,
                    "estimated_cost": 0,
                    "tags": ["交通"],
                },
                {
                    "order": 2,
                    "start_time": f"{start_h}:20",
                    "end_time": f"{start_h + 2}:00",
                    "activity_type": "play",
                    "title": f"{city}公园游玩",
                    "description": "在附近公园休闲游玩",
                    "venue_name": f"{city}公园",
                    "venue_address": f"{city}市",
                    "venue_location": self._services.offset_location(
                        home_location,
                        0.003,
                        0.003,
                    ),
                    "transportation": "",
                    "travel_minutes": 0,
                    "estimated_cost": 0,
                    "tags": ["休闲", "户外"],
                    "booking_available": False,
                },
                {
                    "order": 3,
                    "start_time": f"{start_h + 2}:00",
                    "end_time": f"{start_h + 2}:15",
                    "activity_type": "transport",
                    "title": "前往餐厅",
                    "description": "步行前往附近餐厅",
                    "venue_name": "",
                    "venue_address": "",
                    "venue_location": self._services.offset_location(
                        home_location,
                        0.004,
                        0.004,
                    ),
                    "transportation": "步行",
                    "travel_minutes": 15,
                    "estimated_cost": 0,
                    "tags": ["交通"],
                },
                {
                    "order": 4,
                    "start_time": f"{start_h + 2}:15",
                    "end_time": f"{start_h + 3}:30",
                    "activity_type": "eat",
                    "title": "用餐",
                    "description": "在附近餐厅用餐",
                    "venue_name": "附近餐厅",
                    "venue_address": f"{city}市",
                    "venue_location": self._services.offset_location(
                        home_location,
                        0.004,
                        0.004,
                    ),
                    "transportation": "",
                    "travel_minutes": 0,
                    "estimated_cost": 200,
                    "tags": ["用餐"],
                    "booking_available": True,
                    "booking_type": "restaurant",
                    "party_size": 3,
                },
                {
                    "order": 5,
                    "start_time": f"{start_h + 3}:30",
                    "end_time": (
                        f"{min(start_h + duration, 23)}:00"
                    ),
                    "activity_type": "extra",
                    "title": "饭后休闲",
                    "description": "在附近散步或逛商圈",
                    "venue_name": "附近商圈",
                    "venue_address": f"{city}市",
                    "venue_location": self._services.offset_location(
                        home_location,
                        0.005,
                        0.005,
                    ),
                    "transportation": "步行",
                    "travel_minutes": 5,
                    "estimated_cost": 50,
                    "tags": ["休闲"],
                },
            ],
            "weather_summary": "请关注当日天气预报",
            "budget": {
                "activities": 0,
                "dining": 200,
                "transportation": 0,
                "extras": 50,
                "total": 250,
            },
            "executable_actions": [
                {
                    "action_id": "act_fallback_001",
                    "action_type": "book_restaurant",
                    "description": "预约附近餐厅",
                    "params": {
                        "restaurant_name": "附近餐厅",
                        "party_size": 3,
                        "time": f"{start_h + 2}:15",
                        "contact_phone": "待填写",
                    },
                }
            ],
            "share_message": (
                f"今天下午{start_time}出发，先去公园逛逛，"
                "然后找个餐厅吃饭，最后随便逛逛~"
            ),
            "overall_tips": (
                "建议提前查看目的地开放时间，出行注意天气变化。"
            ),
        }

    def _new_plan_id(self) -> str:
        timestamp = self._services.now().strftime("%Y%m%d%H%M%S")
        suffix = self._services.new_uuid_hex()[:6]
        return f"plan_{timestamp}_{suffix}"
