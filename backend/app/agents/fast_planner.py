"""Fast-mode candidate selection and deterministic plan construction.

The runtime is request-stateless.  It owns the fast planning domain algorithm,
while the main planner remains responsible for workflow orchestration and the
few policies shared with agent mode.
"""

import json
from dataclasses import dataclass
from typing import Any, Callable, List, Optional, Protocol

from .planner_poi_rules import (
    _candidate_price_fields,
    _candidate_matches_keyword,
    _derive_actual_poi_tags,
    _offset_location,
)


class FastPlannerHost(Protocol):
    """Minimal main-planner surface needed by fast plan construction."""

    planner_agent: Any

    def _annotate_timeline_hard_expectations(
        self,
        plan: dict,
        parsed_intent: dict,
    ) -> None: ...

    def _build_exception_strategies(
        self,
        weather_summary: str,
        parsed_intent: dict,
    ) -> List[dict]: ...


@dataclass(frozen=True, slots=True)
class FastPlannerServices:
    """Observable and time/id dependencies supplied by the composition root."""

    run_agent_observed: Callable[..., Any]
    safe_parse_json: Callable[[Any], Optional[dict]]
    default_date: Callable[[], str]
    new_plan_id: Callable[[str], str]


class FastPlannerRuntime:
    """Build a fast plan without owning request-specific mutable state."""

    def __init__(
        self,
        host: FastPlannerHost,
        *,
        services: FastPlannerServices,
    ) -> None:
        self._host = host
        self._services = services

    def create_plan(
        self,
        request: dict,
        parsed_intent: dict,
        scenario: dict,
        memory_context: dict,
        poi_candidates: dict,
        weather_response: str,
        availability_info: dict,
    ) -> dict:
        """Create the deterministic fast-mode timeline from real POIs."""
        if (parsed_intent.get("requirement_contract") or {}).get("requirements"):
            return self.create_contract_plan(request, parsed_intent, scenario, poi_candidates, weather_response)
        city = request.get("city") or "当前位置"
        district = request.get("district", "")
        date_str = request.get("date", self._services.default_date())
        start_time = request.get("start_time", "14:00")
        duration = int(request.get("duration_hours", 4) or 4)
        home_location = request.get("home_location")
        start_h, start_m = [int(x) for x in start_time.split(":", 1)]
        start_minutes = start_h * 60 + start_m

        def fmt(minutes: int) -> str:
            minutes = min(minutes, 23 * 60 + 59)
            return f"{minutes // 60:02d}:{minutes % 60:02d}"

        venues = poi_candidates.get("venues", []) or []
        restaurants = poi_candidates.get("restaurants", []) or []
        if not venues or not restaurants:
            return self.create_candidate_shortage_plan(
                request=request,
                parsed_intent=parsed_intent,
                scenario=scenario,
                weather_response=weather_response,
                venue_count=len(venues),
                restaurant_count=len(restaurants),
            )

        selection = self.select_candidates_with_llm(
            request=request,
            parsed_intent=parsed_intent,
            scenario=scenario,
            memory_context={"used_labels": []},
            venues=venues,
            restaurants=restaurants,
        )
        selection = self.enforce_hard_trip_selection(
            selection,
            parsed_intent,
            venues,
            restaurants,
        )

        def pick(items: List[dict], index: int) -> dict:
            safe_index = max(0, min(index, len(items) - 1))
            return items[safe_index]

        main_venue = pick(
            venues,
            int(selection.get("main_venue_index", 0) or 0),
        )
        extra_venue = pick(
            venues,
            int(selection.get("extra_venue_index", 1) or 1),
        )
        has_second_hard_venue = len([
            item
            for item in parsed_intent.get("hard_trip_items", [])
            if isinstance(item, dict) and item.get("kind") == "venue"
        ]) >= 2
        if (
            extra_venue.get("name") == main_venue.get("name")
            and not has_second_hard_venue
        ):
            extra_venue = next(
                (
                    item
                    for item in venues
                    if item.get("name") != main_venue.get("name")
                ),
                None,
            )
        if not extra_venue:
            extra_venue = main_venue
        restaurant = pick(
            restaurants,
            int(selection.get("restaurant_index", 0) or 0),
        )

        group_size = int(parsed_intent.get("group_size", 2) or 2)
        group_type = parsed_intent.get("group_type", "friends")
        experience_titles = [
            str(value).strip()
            for value in parsed_intent.get(
                "hard_experience_requirements",
                [],
            )
            if str(value).strip()
        ]
        main_activity_title = (
            "、".join(dict.fromkeys(experience_titles))
            if experience_titles
            else "游玩安排"
        )
        scenario_primary = scenario.get("primary", "")
        weather_summary = self.summarize_weather(weather_response)
        group_summary = self.build_group_summary(parsed_intent, scenario)

        t0 = start_minutes
        t1 = t0 + 20
        t2 = t1 + 90
        t3 = t2 + 15
        t4 = t3 + 75
        t5 = min(t0 + duration * 60, t4 + 45)

        llm_reasons = (
            selection.get("reasons", {})
            if isinstance(selection.get("reasons"), dict)
            else {}
        )
        play_reason = llm_reasons.get("play") or self.fast_reason(
            main_venue,
            "play",
            parsed_intent,
            scenario,
        )
        eat_reason = llm_reasons.get("eat") or self.fast_reason(
            restaurant,
            "eat",
            parsed_intent,
            scenario,
        )
        extra_reason = llm_reasons.get("extra") or self.fast_reason(
            extra_venue,
            "extra",
            parsed_intent,
            scenario,
        )
        dining_fallback_cost = 90 * max(group_size, 1)
        activity_fallback_cost = (
            60 * max(group_size, 1)
            if "免费" not in str(main_venue.get("type", ""))
            else 0
        )
        extras_fallback_cost = 30 * max(group_size, 1)
        activity_price = _candidate_price_fields(
            main_venue,
            activity_fallback_cost,
            group_size,
        )
        dining_price = _candidate_price_fields(
            restaurant,
            dining_fallback_cost,
            group_size,
        )
        extras_price = _candidate_price_fields(
            extra_venue,
            extras_fallback_cost,
            group_size,
        )
        activity_cost = activity_price["estimated_cost"]
        dining_cost = dining_price["estimated_cost"]
        extras_cost = extras_price["estimated_cost"]

        plan = {
            "plan_id": self._services.new_plan_id("fast"),
            "city": city,
            "district": district,
            "date": date_str,
            "group_type": group_type,
            "group_summary": group_summary,
            "start_time": fmt(t0),
            "end_time": fmt(t5),
            "timeline": [
                {
                    "order": 1,
                    "start_time": fmt(t0),
                    "end_time": fmt(t1),
                    "activity_type": "transport",
                    "title": "出发",
                    "description": f"从当前位置前往{main_venue.get('name')}",
                    "venue_name": "",
                    "venue_address": "",
                    "venue_location": _offset_location(home_location),
                    "transportation": "打车/步行",
                    "travel_minutes": 20,
                    "estimated_cost": 10,
                    "system_estimated_cost": 10,
                    "price_source": "system_estimate",
                    "price_unit": "total",
                    "tags": ["交通"],
                },
                {
                    "order": 2,
                    "start_time": fmt(t1),
                    "end_time": fmt(t2),
                    "activity_type": "play",
                    "title": main_activity_title,
                    "description": play_reason,
                    "venue_name": main_venue.get("name", ""),
                    "venue_address": main_venue.get("address", ""),
                    "venue_location": main_venue.get("location"),
                    "transportation": "",
                    "travel_minutes": 0,
                    **activity_price,
                    "tags": self.fast_tags(
                        "play",
                        parsed_intent,
                        scenario,
                        main_venue,
                    ),
                    "booking_available": True,
                    "booking_type": "activity_ticket",
                    "ticket_count": group_size,
                    "poi_id": main_venue.get("id", ""),
                    "venue_type": main_venue.get("type", ""),
                    "poi_type": main_venue.get("type", ""),
                    "poi_keyword": main_venue.get("keyword", ""),
                    "source_keyword": main_venue.get("keyword", ""),
                    "poi_category": main_venue.get("category", "venue"),
                },
                {
                    "order": 3,
                    "start_time": fmt(t2),
                    "end_time": fmt(t3),
                    "activity_type": "transport",
                    "title": "前往餐厅",
                    "description": f"转场到{restaurant.get('name')}，减少来回折返",
                    "venue_name": "",
                    "venue_address": "",
                    "venue_location": restaurant.get("location"),
                    "transportation": "步行/打车",
                    "travel_minutes": 15,
                    "estimated_cost": 10,
                    "system_estimated_cost": 10,
                    "price_source": "system_estimate",
                    "price_unit": "total",
                    "tags": ["交通"],
                },
                {
                    "order": 4,
                    "start_time": fmt(t3),
                    "end_time": fmt(t4),
                    "activity_type": "eat",
                    "title": "用餐安排",
                    "description": eat_reason,
                    "venue_name": restaurant.get("name", ""),
                    "venue_address": restaurant.get("address", ""),
                    "venue_location": restaurant.get("location"),
                    "transportation": "",
                    "travel_minutes": 0,
                    **dining_price,
                    "tags": self.fast_tags(
                        "eat",
                        parsed_intent,
                        scenario,
                        restaurant,
                    ),
                    "booking_available": True,
                    "booking_type": "restaurant",
                    "party_size": group_size,
                    "queue_status": "建议提前预约",
                    "restaurant_features": ["可预约", "转场方便"],
                    "poi_id": restaurant.get("id", ""),
                    "venue_type": restaurant.get("type", ""),
                    "poi_type": restaurant.get("type", ""),
                    "poi_keyword": restaurant.get("keyword", ""),
                    "source_keyword": restaurant.get("keyword", ""),
                    "poi_category": restaurant.get(
                        "category",
                        "restaurant",
                    ),
                },
                {
                    "order": 5,
                    "start_time": fmt(t4),
                    "end_time": fmt(t5),
                    "activity_type": "extra",
                    "title": "轻松收尾",
                    "description": extra_reason,
                    "venue_name": extra_venue.get("name", ""),
                    "venue_address": extra_venue.get("address", ""),
                    "venue_location": extra_venue.get("location"),
                    "transportation": "步行",
                    "travel_minutes": 5,
                    **extras_price,
                    "tags": self.fast_tags(
                        "extra",
                        parsed_intent,
                        scenario,
                        extra_venue,
                    ),
                    "poi_id": extra_venue.get("id", ""),
                    "venue_type": extra_venue.get("type", ""),
                    "poi_type": extra_venue.get("type", ""),
                    "poi_keyword": extra_venue.get("keyword", ""),
                    "source_keyword": extra_venue.get("keyword", ""),
                    "poi_category": extra_venue.get("category", "venue"),
                },
            ],
            "weather_summary": weather_summary,
            "budget": {
                "activities": activity_cost,
                "dining": dining_cost,
                "transportation": 20,
                "extras": extras_cost,
                "total": activity_cost + dining_cost + extras_cost + 20,
            },
            "executable_actions": [
                {
                    "action_id": "act_fast_restaurant",
                    "action_type": "book_restaurant",
                    "description": (
                        f"预约{restaurant.get('name')} "
                        f"{group_size}人 {fmt(t3)}"
                    ),
                    "params": {
                        "restaurant_name": restaurant.get("name"),
                        "party_size": group_size,
                        "time": fmt(t3),
                        "contact_phone": "待填写",
                    },
                    "is_optional": False,
                    "estimated_cost": 0,
                }
            ],
            "share_message": (
                f"安排好了，{fmt(t0)}出发，先去{main_venue.get('name')}，"
                f"再到{restaurant.get('name')}吃饭，最后去"
                f"{extra_venue.get('name')}轻松收尾。"
            ),
            "overall_tips": self.fast_overall_tips(
                scenario_primary,
                weather_summary,
            ),
            "exception_strategies": (
                self._host._build_exception_strategies(
                    weather_summary,
                    parsed_intent,
                )
            ),
            "parsed_intent": parsed_intent,
            "availability_snapshot": availability_info,
            "fast_llm_selection": selection,
        }
        if not has_second_hard_venue:
            plan["timeline"] = [i for i in plan["timeline"] if i.get("activity_type") != "extra"]
            plan["end_time"] = fmt(t4)
            plan["budget"]["extras"] = 0
            plan["budget"]["total"] -= extras_cost
            plan["share_message"] = f"安排好了，{fmt(t0)}出发，先去{main_venue.get('name')}，再到{restaurant.get('name')}吃饭。其余时间自由安排。"
        self._host._annotate_timeline_hard_expectations(
            plan,
            parsed_intent,
        )
        if main_venue.get("id"):
            plan["executable_actions"].append({
                "action_id": "act_fast_ticket",
                "action_type": "book_activity",
                "description": (
                    f"购买{main_venue.get('name')}门票 x{group_size}"
                ),
                "params": {
                    "venue_name": main_venue.get("name"),
                    "ticket_count": group_size,
                    "time": fmt(t1),
                },
                "is_optional": True,
                "estimated_cost": activity_cost,
            })
        return plan

    def create_contract_plan(self, request, intent, scenario, pools, weather_response):
        """Build only requested slots; reuse candidates to cover compatible goals."""
        from app.domain.requirement_contract import compile_requirements
        from app.domain.activity_capabilities import candidate_supports
        from .planner_poi_rules import _apply_candidate_to_plan_item, _has_valid_location
        entries = (intent.get("requirement_contract") or compile_requirements(request))["requirements"]
        active = [e for e in entries if e["scope"] == "all" and e["values"]]
        goals = [e for e in active if e["strength"] == "required"]
        if not goals:
            goals = [e for e in active if e["kind"] in {"food", "activity"}][:1]
        # A kind not yet managed by the contract may still come from raw intent.
        for kind, field in (("food", "hard_food_keywords"), ("activity", "hard_activity_keywords")):
            if not any(e["kind"] == kind for e in active):
                goals.extend({"kind": kind, "values": [v], "operator": "all", "verification": "place_capability",
                              "requirement_id": "legacy:" + v} for v in intent.get(field, []))
        selected = []
        for goal in goals:
            if goal["kind"] == "preference":
                continue
            category = "restaurants" if goal["kind"] == "food" else "venues"
            candidates = [c for c in pools.get(category, []) if c.get("id") and c.get("name")
                          and c.get("address") and _has_valid_location(c.get("location"))]
            relevant = [e for e in active if (e["kind"] == "food") == (goal["kind"] == "food")]
            candidates = [c for c in candidates if not any(candidate_supports(e, x, c) for e in relevant for x in e["excluded"])]
            if not candidates:
                return self.create_candidate_shortage_plan(request=request, parsed_intent=intent, scenario=scenario,
                    weather_response=weather_response, venue_count=len(pools.get("venues", [])), restaurant_count=len(pools.get("restaurants", [])))
            groups = [[v] for v in goal["values"]] if goal["verification"] == "place_capability" and goal["operator"] == "all" else [goal["values"]]
            for values in groups:
                def score(c):
                    goal_match = any(candidate_supports(goal, v, c) for v in values) if goal["verification"] == "place_capability" else True
                    preferred = sum((10 if e["strength"] == "required" else 1) * int(any(candidate_supports(e, v, c) for v in e["values"]))
                                    for e in relevant if e["verification"] == "place_capability")
                    return (goal_match, preferred)
                candidate = max(candidates, key=score)
                existing = next((s for s in selected if s["candidate"]["id"] == candidate["id"] and s["kind"] == goal["kind"]), None)
                if existing:
                    existing["requirement_ids"].append(goal["requirement_id"])
                else:
                    selected.append({"candidate": candidate, "kind": goal["kind"], "requirement_ids": [goal["requirement_id"]]})
        if not selected:
            return self.create_candidate_shortage_plan(request=request, parsed_intent=intent, scenario=scenario,
                weather_response=weather_response, venue_count=len(pools.get("venues", [])), restaurant_count=len(pools.get("restaurants", [])))
        # Respect the explicit ordered legacy projection without inventing new slots.
        ordered = intent.get("hard_trip_items", [])
        remaining = list(selected)
        selected = []
        for trip in ordered:
            kind = "food" if trip.get("kind") == "restaurant" else "activity"
            match = next((s for s in remaining if (s["kind"] == "food") == (kind == "food")
                          and (not trip.get("keyword") or _candidate_matches_keyword(s["candidate"], trip["keyword"]))), None)
            if match:
                selected.append(match)
                remaining.remove(match)
        selected.extend(remaining)
        start = request.get("start_time") or "14:00"
        hour, minute = map(int, start.split(":"))
        cursor = hour * 60 + minute
        window = min(int(request.get("duration_hours") or 4) * 60, 24 * 60 - 1 - cursor)
        stay = min(90, (window - 20 - 15 * (len(selected) - 1)) // len(selected))
        if stay < 30:
            raise ValueError("当前时长不足以安排已确认活动和交通，请减少活动或延长时间")
        def clock(value):
            return f"{value // 60:02d}:{value % 60:02d}"
        timeline = []
        party = int(request.get("group_size") or intent.get("group_size") or 1)
        for index, selection in enumerate(selected):
            candidate = selection["candidate"]
            travel = 20 if index == 0 else 15
            timeline.append({"order": len(timeline) + 1, "activity_type": "transport", "title": "前往下一站",
                "description": "前往" + candidate["name"], "start_time": clock(cursor), "end_time": clock(cursor + travel),
                "travel_minutes": travel, "transportation": "交通待核实", "route_source": "system_estimate",
                "estimated_cost": 10, "price_source": "system_estimate"})
            cursor += travel
            kind = "eat" if selection["kind"] == "food" else "play"
            price = _candidate_price_fields(candidate, (60 if kind == "eat" else 50) * party, party)
            stop = {"order": len(timeline) + 1, "activity_type": kind, "title": "用餐安排" if kind == "eat" else "活动安排",
                    "start_time": clock(cursor), "end_time": clock(cursor + stay),
                    "description": "根据已确认需求选择的真实地点；能力依据见质检，不代表已预约。",
                    "requirement_ids": selection["requirement_ids"], "poi_grounding_status": "locked",
                    "requirement_match_status": "not_required", "party_size": party, "queue_status": "待确认", **price}
            _apply_candidate_to_plan_item(stop, candidate, party)
            timeline.append(stop)
            cursor += stay
        budget = {key: sum(i.get("estimated_cost", 0) for i in timeline if i["activity_type"] == kind)
                  for key, kind in (("activities", "play"), ("dining", "eat"), ("transportation", "transport"), ("extras", "extra"))}
        budget["total"] = sum(budget.values())
        return {"plan_id": self._services.new_plan_id("fast"), "city": request.get("city", ""),
                "district": request.get("district", ""), "date": request.get("date", self._services.default_date()),
                "start_time": start, "end_time": clock(cursor), "timeline": timeline, "budget": budget,
                "group_type": intent.get("group_type", "friends"), "group_summary": self.build_group_summary(intent, scenario),
                "weather_summary": self.summarize_weather(weather_response), "parsed_intent": intent,
                "executable_actions": [], "share_message": " → ".join(s["candidate"]["name"] for s in selected),
                "overall_tips": "仅安排已确认的活动，其余时间留白；快速模式交通为估算，出发前核实。",
                "exception_strategies": self._host._build_exception_strategies(weather_response, intent)}

    def select_candidates_with_llm(
        self,
        request: dict,
        parsed_intent: dict,
        scenario: dict,
        memory_context: dict,
        venues: List[dict],
        restaurants: List[dict],
    ) -> dict:
        """Let the lightweight LLM select only from the real POI pool."""
        fallback = self.select_candidates_by_rules(
            parsed_intent,
            scenario,
            venues,
            restaurants,
        )
        if not venues and not restaurants:
            return fallback

        def compact(items: List[dict]) -> List[dict]:
            compacted = []
            for idx, item in enumerate(items[:8]):
                compacted.append({
                    "index": idx,
                    "name": item.get("name", ""),
                    "type": item.get("type", ""),
                    "address": item.get("address", ""),
                    "keyword": item.get("keyword", ""),
                    "average_cost": item.get("average_cost"),
                })
            return compacted

        prompt = f"""
你是本地生活活动规划的轻量选择器。只能从候选 POI 里选择索引，不能编造地点。

用户需求：{request.get("message", "")}
本次显式活动硬需求：{parsed_intent.get("hard_activity_keywords", [])}
本次显式餐饮硬需求：{parsed_intent.get("hard_food_keywords", [])}
当前场景：{scenario.get("primary")}，语气：{scenario.get("tone", "")}
场景偏好：{scenario.get("prefer", [])}
历史记忆命中（仅弱提示，不能覆盖本次显式需求）：{memory_context.get("used_labels", [])}

玩乐/活动候选：
{json.dumps(compact(venues), ensure_ascii=False)}

餐厅候选：
{json.dumps(compact(restaurants), ensure_ascii=False)}

请输出 JSON：
{{
  "main_venue_index": 0,
  "restaurant_index": 0,
  "extra_venue_index": 1,
  "reasons": {{
    "play": "为什么主活动适合当前用户",
    "eat": "为什么餐厅适合当前用户",
    "extra": "为什么收尾点适合当前用户"
  }}
}}

要求：
- 索引必须来自候选列表范围。
- 如果用户是约会/女朋友/拍照，优先出片、氛围、转场少、适合聊天。
- 如果用户明确说电影，优先影院/影城。
- 如果用户明确说烧烤，餐厅必须优先选择烧烤候选。
- 本次显式需求优先级高于历史记忆和通用场景偏好。
- 理由要具体，不要写“不错”“环境好”这种空话。
"""
        try:
            response = self._services.run_agent_observed(
                self._host.planner_agent,
                prompt,
                component="planner.llm.fast_selection",
                purpose="fast_candidate_selection",
            )
            parsed = self._services.safe_parse_json(response) or {}
            if not isinstance(parsed, dict):
                return fallback
            parsed["main_venue_index"] = self.bounded_index(
                parsed.get("main_venue_index"),
                len(venues),
                fallback.get("main_venue_index", 0),
            )
            parsed["restaurant_index"] = self.bounded_index(
                parsed.get("restaurant_index"),
                len(restaurants),
                fallback.get("restaurant_index", 0),
            )
            parsed["extra_venue_index"] = self.bounded_index(
                parsed.get("extra_venue_index"),
                len(venues),
                fallback.get("extra_venue_index", 1),
            )
            if not isinstance(parsed.get("reasons"), dict):
                parsed["reasons"] = fallback.get("reasons", {})
            parsed["source"] = "fast_llm"
            return parsed
        except Exception as exc:
            print(
                "  [WARN] 极速模式轻量 LLM 选择失败，"
                f"使用规则候选评分: {exc}"
            )
            return fallback

    @staticmethod
    def bounded_index(value: Any, length: int, fallback: int) -> int:
        """Clamp the lightweight LLM index to the candidate pool."""
        if length <= 0:
            return 0
        try:
            index = int(value)
        except Exception:
            index = int(fallback or 0)
        return max(0, min(index, length - 1))

    @staticmethod
    def select_candidates_by_rules(
        parsed_intent: dict,
        scenario: dict,
        venues: List[dict],
        restaurants: List[dict],
    ) -> dict:
        """Score candidates when the lightweight LLM is unavailable."""
        preferred = [
            str(item)
            for item in parsed_intent.get("preferred_activities", [])
        ]
        scenario_prefer = [
            str(item)
            for item in scenario.get("prefer", [])
        ]
        hard_activity_keywords = [
            str(item)
            for item in parsed_intent.get("hard_activity_keywords", [])
            if item
        ]
        hard_food_keywords = [
            str(item)
            for item in parsed_intent.get("hard_food_keywords", [])
            if item
        ]
        wants_movie = any(
            "电影" in item or "影院" in item or "影城" in item
            for item in preferred
        )

        def score(item: dict, kind: str) -> int:
            text = (
                f"{item.get('name', '')} {item.get('type', '')} "
                f"{item.get('address', '')} {item.get('keyword', '')}"
            )
            value = 0
            for pref in preferred + scenario_prefer:
                if pref and pref in text:
                    value += 6
            hard_keywords = (
                hard_food_keywords
                if kind == "restaurant"
                else hard_activity_keywords
            )
            for hard in hard_keywords:
                if hard and hard in text:
                    value += 30
            if wants_movie and any(
                word in text
                for word in ["影院", "影城", "电影", "IMAX"]
            ):
                value += 20
            if (
                kind == "restaurant"
                and any("烧烤" in item for item in hard_food_keywords)
                and "烧烤" in text
            ):
                value += 30
            if (
                scenario.get("primary") == "couple_date"
                and any(
                    word in text
                    for word in [
                        "拍照",
                        "网红",
                        "夜景",
                        "商场",
                        "咖啡",
                        "艺术",
                        "影城",
                        "影院",
                    ]
                )
            ):
                value += 8
            if (
                kind == "restaurant"
                and any(
                    word in text
                    for word in ["餐厅", "西餐", "日料", "咖啡", "商场"]
                )
            ):
                value += 5
            if any(
                word in text
                for word in ["公司", "银行", "停车场", "厕所"]
            ):
                value -= 10
            return value

        venue_ranked = sorted(
            enumerate(venues),
            key=lambda pair: score(pair[1], "venue"),
            reverse=True,
        )
        restaurant_ranked = sorted(
            enumerate(restaurants),
            key=lambda pair: score(pair[1], "restaurant"),
            reverse=True,
        )
        main_idx = venue_ranked[0][0] if venue_ranked else 0
        extra_idx = next(
            (idx for idx, _ in venue_ranked if idx != main_idx),
            1 if len(venues) > 1 else 0,
        )
        restaurant_idx = (
            restaurant_ranked[0][0]
            if restaurant_ranked
            else 0
        )
        return {
            "source": "fast_rules",
            "main_venue_index": main_idx,
            "restaurant_index": restaurant_idx,
            "extra_venue_index": extra_idx,
            "reasons": {},
        }

    @staticmethod
    def find_candidate_index_for_keyword(
        candidates: List[dict],
        keyword: str,
        exclude: Optional[set[int]] = None,
    ) -> Optional[int]:
        """Pick a real POI that satisfies a specific hard requirement."""
        exclude = exclude or set()
        for idx, candidate in enumerate(candidates):
            if idx in exclude:
                continue
            if _candidate_matches_keyword(candidate, keyword):
                return idx
        for idx, candidate in enumerate(candidates):
            if idx in exclude:
                continue
            if keyword and keyword in str(candidate.get("keyword", "")):
                return idx
        return None

    def enforce_hard_trip_selection(
        self,
        selection: dict,
        parsed_intent: dict,
        venues: List[dict],
        restaurants: List[dict],
    ) -> dict:
        """Cover ordered hard items instead of dropping requested stops."""
        selection = dict(selection or {})
        trip_items = [
            item
            for item in parsed_intent.get("hard_trip_items", [])
            if (
                isinstance(item, dict)
                and item.get("kind") in ("venue", "restaurant")
            )
        ]
        venue_items = [
            item for item in trip_items if item.get("kind") == "venue"
        ]
        restaurant_items = [
            item
            for item in trip_items
            if item.get("kind") == "restaurant"
        ]

        used_venues: set[int] = set()
        if venue_items:
            first_idx = self.find_candidate_index_for_keyword(
                venues,
                venue_items[0]["keyword"],
                used_venues,
            )
            if first_idx is not None:
                selection["main_venue_index"] = first_idx
                used_venues.add(first_idx)
        if len(venue_items) >= 2:
            second_idx = self.find_candidate_index_for_keyword(
                venues,
                venue_items[1]["keyword"],
                used_venues,
            )
            if second_idx is not None:
                selection["extra_venue_index"] = second_idx
                used_venues.add(second_idx)
        elif venue_items:
            current_main = int(
                selection.get("main_venue_index", 0) or 0
            )
            used_venues.add(current_main)
            existing_extra = int(
                selection.get("extra_venue_index", 1) or 1
            )
            if existing_extra == current_main:
                fallback_extra = next(
                    (
                        idx
                        for idx in range(len(venues))
                        if idx not in used_venues
                    ),
                    current_main,
                )
                selection["extra_venue_index"] = fallback_extra

        if restaurant_items:
            restaurant_idx = self.find_candidate_index_for_keyword(
                restaurants,
                restaurant_items[0]["keyword"],
            )
            if restaurant_idx is not None:
                selection["restaurant_index"] = restaurant_idx

        selection["hard_trip_enforced"] = bool(trip_items)
        return selection

    def create_candidate_shortage_plan(
        self,
        request: dict,
        parsed_intent: dict,
        scenario: dict,
        weather_response: str,
        venue_count: int,
        restaurant_count: int,
    ) -> dict:
        """Return an explicit low-quality plan instead of inventing POIs."""
        city = request.get("city") or "当前位置"
        date_str = request.get("date", self._services.default_date())
        start_time = request.get("start_time", "14:00")
        duration = int(request.get("duration_hours", 4) or 4)
        start_h = int(start_time.split(":", 1)[0])
        return {
            "plan_id": self._services.new_plan_id("shortage"),
            "city": city,
            "district": request.get("district", ""),
            "date": date_str,
            "group_type": parsed_intent.get("group_type", "friends"),
            "group_summary": self.build_group_summary(
                parsed_intent,
                scenario,
            ),
            "start_time": start_time,
            "end_time": f"{min(start_h + duration, 23):02d}:00",
            "timeline": [],
            "weather_summary": self.summarize_weather(weather_response),
            "budget": {
                "activities": 0,
                "dining": 0,
                "transportation": 0,
                "extras": 0,
                "total": 0,
            },
            "executable_actions": [],
            "share_message": "",
            "overall_tips": (
                "真实 POI 候选不足，建议换一个区域、放宽距离"
                "或切换深度思考模式重新规划。"
            ),
            "exception_strategies": (
                self._host._build_exception_strategies(
                    "",
                    parsed_intent,
                )
            ),
            "parsed_intent": parsed_intent,
            "scenario": scenario,
            "poi_candidate_summary": {
                "venue_count": venue_count,
                "restaurant_count": restaurant_count,
                "location_locked": False,
                "low_candidate_quality": True,
            },
            "quality_report": {
                "passed": False,
                "score": 40,
                "error_count": 1,
                "warning_count": 0,
                "issues": [
                    {
                        "severity": "error",
                        "category": "poi_candidate",
                        "message": (
                            "真实 POI 候选不足："
                            f"场所 {venue_count} 个，"
                            f"餐厅 {restaurant_count} 个"
                        ),
                        "repair_hint": (
                            "换区域、放宽距离或切换深度思考模式，"
                            "但不要生成虚构地点。"
                        ),
                    }
                ],
            },
        }

    @staticmethod
    def summarize_weather(weather_response: str) -> str:
        """Summarize weather without another LLM call."""
        try:
            data = json.loads(weather_response) if weather_response else []
            if isinstance(data, list) and data:
                first = data[0]
                return (
                    f"{first.get('day_weather', '天气未知')}，"
                    f"{first.get('day_temp', '')}°C/"
                    f"{first.get('night_temp', '')}°C，"
                    "出门前留意天气变化"
                )
        except Exception:
            pass
        return "天气数据暂不完整，建议出发前再确认一次"

    @staticmethod
    def build_group_summary(
        parsed_intent: dict,
        scenario: dict,
    ) -> str:
        """Build the display group summary from the detected scenario."""
        group_size = parsed_intent.get("group_size", 2)
        primary = scenario.get("primary", "")
        if primary == "couple_date":
            return f"{group_size}人情侣约会"
        if primary in ("family_kid", "family_mixed"):
            return f"{group_size}人家庭出游"
        if primary == "family_elderly":
            return f"{group_size}人家庭长辈出行"
        if primary == "solo_healing":
            return "1人散心放松"
        if primary.startswith("friend"):
            return f"{group_size}人朋友聚会"
        return f"{group_size}人本地活动"

    @staticmethod
    def fast_reason(
        candidate: dict,
        activity_type: str,
        parsed_intent: dict,
        scenario: dict,
    ) -> str:
        """Build a deterministic, scenario-aware recommendation reason."""
        name = candidate.get("name", "这里")
        primary = scenario.get("primary", "")
        if activity_type == "eat":
            if primary in ("family_kid", "family_mixed"):
                return (
                    f"{name}转场方便，适合一家人坐下来休息，"
                    "用餐安排更稳妥"
                )
            if primary == "couple_date":
                return (
                    f"{name}适合两个人边吃边聊，"
                    "能把约会节奏放慢一点"
                )
            if primary == "friend_drink":
                return (
                    f"{name}适合朋友喝点东西聊聊天，"
                    "后续转场也方便"
                )
            if primary == "solo_healing":
                return (
                    f"{name}一个人用餐压力小，"
                    "适合安静坐一会儿缓缓心情"
                )
            return f"{name}距离上一站近，口味和转场都比较稳妥"
        if primary in ("family_kid", "family_mixed"):
            return (
                f"{name}适合孩子活动放电，大人也能轻松陪伴，"
                "整体不太折腾"
            )
        if primary == "couple_date":
            return (
                f"{name}适合拍照和聊天，节奏轻松，"
                "能照顾两个人的约会体验"
            )
        if primary == "solo_healing":
            return (
                f"{name}节奏安静、不强社交，"
                "适合慢慢走走，把心情缓下来"
            )
        if primary.startswith("friend"):
            return (
                f"{name}适合朋友一起转转，互动感强，"
                "后面吃饭也方便"
            )
        return (
            f"{name}转场方便、活动强度适中，"
            "适合作为今天的主要安排"
        )

    @staticmethod
    def fast_tags(
        activity_type: str,
        parsed_intent: dict,
        scenario: dict,
        candidate: Optional[dict] = None,
    ) -> List[str]:
        """Build display tags from real POI facts and scenario metadata."""
        tags = _derive_actual_poi_tags(
            candidate or {},
            activity_type,
            [],
        )
        if not tags and activity_type != "transport":
            tags = ["真实POI"]
        primary = scenario.get("primary", "")
        if primary in ("family_kid", "family_mixed"):
            tags.append("亲子友好")
        if primary == "couple_date":
            tags.extend(["约会", "出片"])
        if primary == "solo_healing":
            tags.extend(["安静", "慢节奏"])
        if primary.startswith("friend"):
            tags.append("朋友")
        return list(dict.fromkeys(tags))

    @staticmethod
    def fast_overall_tips(
        scenario_primary: str,
        weather_summary: str,
    ) -> str:
        """Build overall tips without another LLM call."""
        if scenario_primary in ("family_kid", "family_mixed"):
            return (
                "建议带好水和纸巾，餐厅提前预约减少等待；"
                f"{weather_summary}"
            )
        if scenario_primary == "couple_date":
            return (
                "建议提前预约餐厅，拍照点可留一点弹性时间；"
                f"{weather_summary}"
            )
        if scenario_primary == "solo_healing":
            return (
                "路线不必赶，觉得累可以直接缩短最后一站；"
                f"{weather_summary}"
            )
        return (
            "建议提前预约餐厅，按现场排队情况微调最后一站；"
            f"{weather_summary}"
        )
