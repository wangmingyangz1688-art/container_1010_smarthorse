"""Pure post-generation plan quality rules.

These helpers annotate and trim plans, enrich weak copy, build visible
exception strategies, and validate the final plan.  They do not call external
services and do not own request-scoped state.
"""

import json
import re
from typing import List, Optional
from app.domain.action_consistency import booking_consistency_issues

from .planner_poi_rules import (
    hard_requirement_keywords_equivalent,
    _has_valid_location,
    _is_generic_place_name,
    _plan_item_matches_keyword,
    _recalculate_plan_budget,
)


_EXPERIENCE_ALIASES = {
    "散步": (
        "散步",
        "慢走",
        "漫步",
        "遛弯",
        "走一走",
        "走走",
        "citywalk",
    ),
}
_WALKING_PLACE_MARKERS = (
    "公园",
    "绿道",
    "步道",
    "滨江",
    "滨海",
    "江畔",
    "河畔",
    "湖畔",
    "海边",
    "广场",
    "街区",
    "商圈",
    "景区",
)


def _timeline_item_supports_experience(
    item: dict,
    requirement: str,
) -> bool:
    """Validate behavior separately from physical POI identity."""
    if not isinstance(item, dict) or item.get("activity_type") == "transport":
        return False
    aliases = _EXPERIENCE_ALIASES.get(requirement, (requirement,))
    structured_text = " ".join([
        str(item.get("title") or ""),
        " ".join(str(tag) for tag in item.get("tags", []) or []),
        " ".join(
            str(tag) for tag in item.get("experience_tags", []) or []
        ),
    ]).casefold()
    if any(alias.casefold() in structured_text for alias in aliases):
        return True
    description = str(item.get("description") or "").casefold()
    if not any(alias.casefold() in description for alias in aliases):
        return False
    place_text = " ".join([
        str(item.get("venue_name") or ""),
        str(item.get("venue_type") or item.get("poi_type") or ""),
        structured_text,
    ])
    return requirement != "散步" or any(
        marker in place_text for marker in _WALKING_PLACE_MARKERS
    )


def _hard_trip_category_label(item: dict) -> str:
    return "餐饮节点" if item.get("kind") == "restaurant" else "活动节点"


def _item_covers_hard_requirement(item: dict, keyword: str) -> bool:
    """Treat a locked-but-uncertain selection as coverage pending review."""

    if _plan_item_matches_keyword(item, keyword):
        return True
    if item.get("poi_grounding_status") != "locked":
        return False
    if item.get("requirement_match_status") not in {"matched", "uncertain"}:
        return False
    expected_keyword = str(
        item.get("expected_keyword") or item.get("hard_requirement") or ""
    ).strip()
    return bool(
        expected_keyword
        and hard_requirement_keywords_equivalent(
            expected_keyword,
            keyword,
        )
    )


def annotate_timeline_hard_expectations(
    plan: dict,
    parsed_intent: dict,
) -> None:
    """Map ordered hard requirements onto non-transport timeline nodes."""
    trip_items = [
        item
        for item in parsed_intent.get("hard_trip_items", [])
        if (
            isinstance(item, dict)
            and item.get("kind") in ("venue", "restaurant")
        )
    ]
    if not trip_items or not isinstance(plan.get("timeline"), list):
        return

    next_index = 0
    for item in plan.get("timeline", []):
        if (
            not isinstance(item, dict)
            or item.get("activity_type") == "transport"
        ):
            continue
        if next_index >= len(trip_items):
            break
        expected = trip_items[next_index]
        expected_kind = (
            "restaurant"
            if expected.get("kind") == "restaurant"
            else "venue"
        )
        actual_kind = (
            "restaurant"
            if item.get("activity_type") == "eat"
            else "venue"
        )
        if actual_kind != expected_kind:
            continue
        item["expected_keyword"] = str(expected.get("keyword") or "")
        item["hard_requirement"] = str(expected.get("keyword") or "")
        next_index += 1


def trim_extra_nodes_after_hard_trip(
    plan: dict,
    parsed_intent: dict,
) -> None:
    """Compatibility hook: an ordered subset is not a complete itinerary.

    Removing a suffix here can delete independently confirmed meals, breaks,
    and their route legs. Only an explicit, validated plan change may remove
    stops; never infer permission to delete from hard_trip_items.
    """
    return None


def build_exception_strategies(
    weather_summary: str,
    parsed_intent: dict,
) -> List[dict]:
    """Build visible fallback strategies for common execution failures."""
    strategies = [
        {
            "type": "restaurant_no_seat",
            "title": "餐厅无座",
            "trigger": "预约失败、排队过久或当前不可订",
            "strategy": "自动改约附近同类型餐厅，并保留原用餐时间和人数",
            "fallback_action": "book_restaurant",
        },
        {
            "type": "ticket_sold_out",
            "title": "门票无票",
            "trigger": "购票失败、余票不足或预约名额已满",
            "strategy": (
                "替换为附近免费/免预约活动，"
                "或改为现场购票/候补重试"
            ),
            "fallback_action": "book_activity",
        },
        {
            "type": "time_conflict",
            "title": "时间冲突/超时",
            "trigger": "总时长超出可用时间、交通过长或节点重叠",
            "strategy": (
                "自动压缩最后一站，减少停留时间，"
                "必要时删除可选活动"
            ),
            "fallback_action": "compress_plan",
        },
        {
            "type": "weather_bad",
            "title": "天气不适合",
            "trigger": "下雨、高温、强风或户外体验明显下降",
            "strategy": (
                "优先替换为室内商场、影院、展览、"
                "书店咖啡馆等备选"
            ),
            "fallback_action": "replace_indoor",
        },
    ]
    weather_text = weather_summary or ""
    if any(
        word in weather_text
        for word in ["雨", "雷", "高温", "强风", "暴晒", "紫外线强"]
    ):
        strategies[3]["active"] = True
        strategies[3]["strategy"] = (
            "本次天气可能影响户外体验，优先准备室内替代点"
        )
    else:
        strategies[3]["active"] = False
    return strategies


def _scenario_experience_text(plan: dict, timeline: list) -> str:
    """Serialize only actual itinerary and user-facing copy for scenario rules."""
    timeline_fields = (
        "title",
        "description",
        "venue_name",
        "venue_type",
        "poi_type",
        "tags",
        "restaurant_features",
    )
    timeline_content = [
        {
            field: item.get(field)
            for field in timeline_fields
            if field in item
        }
        for item in timeline
        if isinstance(item, dict)
    ]
    action_fields = (
        "action_type",
        "description",
        "params",
    )
    action_content = [
        {
            field: action.get(field)
            for field in action_fields
            if field in action
        }
        for action in plan.get("executable_actions", [])
        if isinstance(action, dict)
    ]
    return json.dumps(
        {
            "timeline": timeline_content,
            "executable_actions": action_content,
            "share_message": plan.get("share_message", ""),
            "overall_tips": plan.get("overall_tips", ""),
        },
        ensure_ascii=False,
    )


_NEGATED_SCENARIO_CLAUSE = re.compile(
    r"(?:避免|避开|不要|不去|不安排|不选择|不适合|拒绝|远离|没有|"
    r"不是|无需|无须)"
    r"[^，。；;！？!?\"\n]*",
    flags=re.IGNORECASE,
)


def _affirmative_scenario_hits(text: str, markers: List[str]) -> List[str]:
    """Match actual itinerary content without treating avoid-copy as content."""
    affirmative_text = _NEGATED_SCENARIO_CLAUSE.sub("", text or "")
    return [marker for marker in markers if marker in affirmative_text]


def validate_plan_rules(
    plan: dict,
    request: dict,
    parsed_intent: dict,
) -> dict:
    """Validate structure, time, grounding, constraints, and safety copy."""
    # Execution-time mutations/history cannot silently change the validation basis.
    snapshot = request.get("requirement_snapshot")
    if snapshot:
        from app.models.requirement_snapshot import snapshot_request
        from app.models.planning_requirements import apply_requirements_to_intent
        request = snapshot_request(snapshot)
        parsed_intent = apply_requirements_to_intent(parsed_intent, request)
    issues: List[dict] = []

    def add_issue(
        severity: str,
        category: str,
        message: str,
        repair_hint: str = "",
    ) -> None:
        issues.append({
            "severity": severity,
            "category": category,
            "message": message,
            "repair_hint": repair_hint,
        })

    # One assessment per requirement; search queries are never evidence.
    from app.domain.requirement_contract import compile_requirements, requirement_checks
    contract = compile_requirements(request)
    checks = requirement_checks(plan, request)
    owned_values = {v for entry in contract["requirements"] for v in entry["values"]}
    owned_values.update(c["place_requirement"] for e in contract["requirements"] for c in e["acceptance_conditions"])
    managed_kinds = {e["kind"] for e in contract["requirements"] if e["scope"] == "all"}
    for check in checks:
        if check["status"] == "satisfied":
            continue
        if check["strength"] != "required" and check["reason"] != "excluded_content":
            continue
        severity = "error" if check["status"] == "violated" else "warning"
        label = "、".join(check["values"]) or check["requirement_id"]
        message = ("方案包含用户明确排除的内容：" if check["reason"] == "excluded_content"
                   else "当前需求缺少对应行程环节：" if check["reason"] == "missing_activity"
                   else "当前需求尚缺可验证的证据：") + label
        if check["kind"] == "spatial":
            message = ("实际测量未满足距离要求：" if check["status"] == "violated" else "距离要求尚缺有效测量：") + label
        add_issue(severity, "session_requirement", message,
                  "补查地点详情或选择证据充分的候选；需要调整要求时先与用户确认")
        issues[-1].update(requirement_id=check["requirement_id"],
                          requirement_revision=(snapshot or {}).get("revision"),
                          evidence_status=check["status"], checked_item_ids=check["checked_item_ids"])


    if plan.get("is_fallback"):
        add_issue(
            "warning",
            "fallback",
            (
                "当前方案来自备用流程："
                f"{plan.get('fallback_reason', 'unknown')}"
            ),
            "建议重新生成或检查 Planner JSON 输出格式",
        )

    def parse_minutes(value: str) -> Optional[int]:
        if not value or ":" not in value:
            return None
        try:
            hour, minute = value.split(":", 1)
            return int(hour) * 60 + int(minute)
        except Exception:
            return None

    required_fields = [
        "city",
        "date",
        "start_time",
        "end_time",
        "timeline",
        "budget",
        "executable_actions",
        "share_message",
        "overall_tips",
    ]
    for field in required_fields:
        if field not in plan:
            add_issue(
                "error",
                "structure",
                f"缺少字段：{field}",
                "补齐活动方案基础字段",
            )

    timeline = plan.get("timeline", [])
    if not isinstance(timeline, list) or not timeline:
        add_issue(
            "error",
            "structure",
            "timeline 为空或格式不正确",
            "按已确认需求生成至少一个可执行的活动节点",
        )
        timeline = []

    action_types = {
        item.get("action_type")
        for item in plan.get("executable_actions", [])
        if isinstance(item, dict)
    }
    experience_text = _scenario_experience_text(plan, timeline)
    activity_types = [
        item.get("activity_type")
        for item in timeline
        if isinstance(item, dict)
    ]

    for idx, item in enumerate(timeline):
        if not isinstance(item, dict):
            add_issue(
                "error",
                "structure",
                f"第 {idx + 1} 个时间轴节点不是对象",
                "修复 timeline 节点格式",
            )
            continue
        for field in [
            "title",
            "start_time",
            "end_time",
            "activity_type",
        ]:
            if not item.get(field):
                add_issue(
                    "error",
                    "structure",
                    f"第 {idx + 1} 个节点缺少 {field}",
                    "补齐节点标题、时间和类型",
                )
        if (
            item.get("activity_type") != "transport"
            and not item.get("venue_name")
        ):
            add_issue(
                "warning",
                "structure",
                f"第 {idx + 1} 个非交通节点缺少 venue_name",
                "补充真实场所名称",
            )
        if item.get("activity_type") != "transport":
            name = item.get("venue_name", "")
            if item.get("poi_lock_failed"):
                add_issue(
                    "error",
                    "geo",
                    f"{item.get('title', '某节点')} 未能绑定真实高德 POI",
                    "重新搜索真实 POI 或换成有坐标的候选地点",
                )
            if _is_generic_place_name(name):
                add_issue(
                    "error",
                    "geo",
                    f"{item.get('title', '某节点')} 仍是泛化地点名",
                    "替换为具体商户/场馆名称",
                )
            if not _has_valid_location(item.get("venue_location")):
                add_issue(
                    "error",
                    "geo",
                    f"{item.get('title', '某节点')} 缺少有效坐标",
                    "从高德 POI 回填真实经纬度",
                )
            if (
                item.get("poi_grounding_status") == "locked"
                and item.get("requirement_match_status") == "uncertain"
                and ("food" if item.get("activity_type") == "eat" else "activity") not in managed_kinds
                and not any(e["scope"] == item.get("item_id") for e in contract["requirements"])
            ):
                expected_keyword = str(
                    item.get("expected_keyword")
                    or item.get("hard_requirement")
                    or "该活动"
                )
                add_issue(
                    "warning",
                    "requirement_match",
                    f"{name} 已锁定真实高德 POI，但是否满足“{expected_keyword}”仍需确认",
                    "出发前查看场所项目介绍或联系商户确认",
                )
        if item.get("activity_type") == "eat":
            if not item.get("venue_address"):
                add_issue(
                    "warning",
                    "structure",
                    "餐饮节点缺少餐厅地址",
                    "补充餐厅真实地址",
                )
            if (
                not item.get("party_size")
                and not item.get("queue_status")
            ):
                add_issue(
                    "warning",
                    "structure",
                    "餐饮节点缺少用餐人数或排队信息",
                    "补充 party_size 或 queue_status",
                )

    start = parse_minutes(plan.get("start_time", ""))
    end = parse_minutes(plan.get("end_time", ""))
    if start is not None and end is not None:
        duration = end - start
        if duration < 0:
            add_issue(
                "error",
                "time",
                "方案结束时间早于开始时间",
                "修正 start_time/end_time",
            )
        elif duration < 210 or duration > 390:
            add_issue(
                "warning",
                "time",
                "总时长不在 4-6 小时附近",
                "将路线控制在约 4-6 小时",
            )

    previous_end: Optional[int] = None
    for item in timeline:
        item_start = parse_minutes(item.get("start_time", ""))
        item_end = parse_minutes(item.get("end_time", ""))
        if item_start is None or item_end is None:
            continue
        if item_end <= item_start:
            add_issue(
                "error",
                "time",
                f"{item.get('title', '某节点')} 时间倒流或时长为 0",
                "修正该节点起止时间",
            )
        if previous_end is not None:
            gap = item_start - previous_end
            if gap < 0:
                add_issue(
                    "error",
                    "time",
                    f"{item.get('title', '某节点')} 与上一节点时间重叠",
                    "调整时间轴顺序",
                )
            elif gap > 45:
                add_issue(
                    "warning",
                    "time",
                    "时间轴存在超过 45 分钟空白",
                    (
                        "补充交通/休息说明，"
                        "情绪疗愈场景可保留适度留白"
                    ),
                )
        item_duration = item_end - item_start
        if (
            item.get("activity_type") == "eat"
            and (item_duration < 35 or item_duration > 130)
        ):
            add_issue(
                "warning",
                "time",
                "餐饮节点时长不够自然",
                "餐饮建议控制在 40-120 分钟",
            )
        if (
            item.get("activity_type") == "play"
            and item_duration > 180
        ):
            add_issue(
                "warning",
                "time",
                "单个玩乐节点过长",
                "拆分为休息或额外活动",
            )
        previous_end = item_end

    request_city = request.get("city", "")
    if (
        request_city
        and plan.get("city")
        and request_city not in plan.get("city", "")
        and plan.get("city", "") not in request_city
    ):
        add_issue(
            "error",
            "geo",
            "方案城市与用户输入城市不一致",
            "统一城市和搜索结果",
        )
    for item in timeline:
        if not request_city or item.get("activity_type") == "transport":
            continue
        poi_city = str(item.get("poi_city") or "").strip()
        poi_province = str(item.get("poi_province") or "").strip()
        if not poi_city and poi_province.endswith("市"):
            # Municipalities may expose the city only through pname.
            poi_city = poi_province
        if not poi_city:
            # Never infer a city from free-form street names. Grounded POIs
            # without administrative evidence are handled by geo evidence,
            # not by substring guessing.
            continue
        request_city_key = re.sub(r"市$", "", str(request_city).strip())
        poi_city_key = re.sub(r"市$", "", poi_city)
        if poi_city_key != request_city_key:
            add_issue(
                "warning",
                "geo",
                (
                    f"{item.get('title', '某地点')} 的 POI 城市为 "
                    f"{poi_city}，与用户城市 {request_city} 不一致"
                ),
                "根据 POI 行政区信息替换为同城地点",
            )

    # Composition follows explicit goals, not a mandatory play/eat/extra template.
    if not contract["requirements"] and "eat" not in activity_types and parsed_intent.get("hard_food_keywords"):
        add_issue("error", "composition", "方案缺少已要求的餐饮节点", "按已确认餐饮需求安排用餐")

    hard_trip_items = [
        item
        for item in parsed_intent.get("hard_trip_items", [])
        if (
            isinstance(item, dict)
            and item.get("kind") in ("venue", "restaurant")
        )
    ]
    missing_hard_requirements: List[str] = []
    if hard_trip_items:
        hard_index = 0
        for item in timeline:
            if (
                not isinstance(item, dict)
                or item.get("activity_type") == "transport"
            ):
                continue
            if hard_index >= len(hard_trip_items):
                break
            expected = hard_trip_items[hard_index]
            expected_kind = (
                "restaurant"
                if expected.get("kind") == "restaurant"
                else "venue"
            )
            actual_kind = (
                "restaurant"
                if item.get("activity_type") == "eat"
                else "venue"
            )
            keyword = str(expected.get("keyword") or "")
            if actual_kind == expected_kind and (
                not keyword or _item_covers_hard_requirement(item, keyword)
            ):
                hard_index += 1
        missing_hard_requirements = [
            str(item.get("keyword") or _hard_trip_category_label(item))
            for item in hard_trip_items[hard_index:]
        ]
    # Ordered requirements do not replace independent food/activity needs.
    hard_requirements = [
        str(item)
        for item in (
            parsed_intent.get("hard_activity_keywords", [])
            + parsed_intent.get("hard_food_keywords", [])
        )
        if item
    ]
    hard_requirements = [r for r in hard_requirements if r not in owned_values]
    missing_hard_requirements.extend([
        requirement
        for requirement in dict.fromkeys(hard_requirements)
        if not any(
            isinstance(timeline_item, dict)
            and timeline_item.get("activity_type") != "transport"
            and _item_covers_hard_requirement(
                timeline_item,
                requirement,
            )
            for timeline_item in timeline
        )
    ])
    missing_hard_requirements = list(dict.fromkeys(missing_hard_requirements))
    if missing_hard_requirements:
        add_issue(
            "error",
            "hard_requirement",
            (
                "方案遗漏用户本次明确需求："
                f"{', '.join(missing_hard_requirements)}"
            ),
            "重新规划时必须把这些需求作为时间轴节点或餐饮节点落地",
        )

    missing_experiences = [
        str(requirement)
        for requirement in dict.fromkeys(
            parsed_intent.get("hard_experience_requirements", []) or []
        )
        if requirement and requirement not in owned_values
        and not any(
            _timeline_item_supports_experience(item, str(requirement))
            for item in timeline
        )
    ]
    if missing_experiences:
        add_issue(
            "error",
            "experience_requirement",
            (
                "方案遗漏用户本次明确体验："
                f"{', '.join(missing_experiences)}"
            ),
            (
                "在非交通时间轴节点中安排对应体验并写入 "
                "experience_tags"
            ),
        )

    ticket_like = any(
        item.get("booking_available")
        and item.get("booking_type") in ("activity_ticket", "ticket")
        for item in timeline
    )
    if ticket_like and "book_activity" not in action_types:
        add_issue(
            "warning",
            "execution",
            "有可购票活动但缺少购票动作",
            "添加 book_activity executable_action",
        )
    for issue in booking_consistency_issues(plan):
        add_issue("error", "execution_consistency", issue["message"],
                  "根据最终行程修正预约或购票；不要执行与行程无关的动作")
    for action in plan.get("executable_actions", []):
        if not action.get("action_type") or not action.get("description"):
            add_issue(
                "error",
                "execution",
                "存在缺少类型或描述的可执行动作",
                "补齐 action_type 和 description",
            )

    mood_text = " ".join([
        str(parsed_intent.get("mood", "")),
        *[
            str(item)
            for item in parsed_intent.get("constraints", [])
        ],
        *[
            str(item)
            for item in parsed_intent.get("special_requests", [])
        ],
    ])
    if any(
        word in mood_text
        for word in ["情绪疗愈", "失恋", "散心", "心情不好"]
    ):
        forbidden = [
            "情侣",
            "约会",
            "KTV",
            "密室",
            "剧本杀",
            "生日蛋糕",
            "鲜花",
            "轰趴",
            "酒吧",
        ]
        hit = _affirmative_scenario_hits(experience_text, forbidden)
        if hit:
            add_issue(
                "error",
                "scenario_match",
                f"情绪疗愈场景出现不合适元素：{', '.join(hit)}",
                "替换为安静公园、书店、咖啡馆或水边散步",
            )
        if len(timeline) > 6:
            add_issue(
                "warning",
                "scenario_match",
                "情绪疗愈路线排得过满",
                "减少节点，保留散步和独处留白",
            )
    group_details = parsed_intent.get("group_details", {})
    if group_details.get("has_children"):
        forbidden = ["酒吧", "密室", "恐怖", "成人", "深夜"]
        hit = _affirmative_scenario_hits(experience_text, forbidden)
        if hit:
            add_issue(
                "error",
                "scenario_match",
                f"亲子场景出现不合适元素：{', '.join(hit)}",
                "替换为亲子友好、可休息的地点",
            )
    dietary = " ".join([
        str(item)
        for item in group_details.get("dietary_restrictions", [])
    ])
    if any(
        word in dietary
        for word in ["减肥", "减脂", "控体重"]
    ):
        hit = _affirmative_scenario_hits(
            experience_text,
            ["烧烤", "自助", "重油", "炸鸡", "火锅"],
        )
        if hit:
            add_issue(
                "warning",
                "scenario_match",
                f"健康饮食约束下出现偏重口餐饮：{', '.join(hit)}",
                "优先轻食、粤菜、日料或健康餐",
            )

    budget = plan.get("budget", {})
    if isinstance(budget, dict):
        parts = [
            budget.get("activities", 0) or 0,
            budget.get("dining", 0) or 0,
            budget.get("transportation", 0) or 0,
            budget.get("extras", 0) or 0,
        ]
        total = budget.get("total", 0) or 0
        if any(value < 0 for value in parts + [total]):
            add_issue(
                "error",
                "budget",
                "预算中出现负数",
                "修正预算金额",
            )
        if total and abs(sum(parts) - total) > max(30, total * 0.2):
            add_issue(
                "warning",
                "budget",
                "预算总额与分项合计差异较大",
                "同步预算分项和总额",
            )
        budget_limit = request.get("budget_limit")
        if budget_limit and total > budget_limit * 1.15:
            add_issue(
                "warning",
                "budget",
                "方案预算明显超过用户上限",
                "降低餐饮或活动费用",
            )

    if any(
        word in mood_text
        for word in ["情绪疗愈", "失恋", "散心", "心情不好"]
    ):
        unsafe_share = [
            word
            for word in ["失恋", "分手", "难过", "emo"]
            if word in str(plan.get("share_message", ""))
        ]
        if unsafe_share:
            add_issue(
                "warning",
                "copy_safety",
                "分享文案可能暴露用户敏感情绪",
                "改成温和中性的自我提醒或简短安排",
            )
    if (
        "保证" in experience_text
        and any(
            word in mood_text
            for word in ["情绪疗愈", "失恋", "心情不好"]
        )
    ):
        add_issue(
            "warning",
            "copy_safety",
            "情绪场景不应承诺保证疗愈效果",
            "使用温和陪伴式措辞",
        )

    error_count = sum(
        1 for item in issues if item["severity"] == "error"
    )
    warning_count = sum(
        1 for item in issues if item["severity"] == "warning"
    )
    scored_warnings = sum(1 for i in issues if i["severity"] == "warning" and i.get("evidence_status") != "unknown")
    score = max(0, 100 - error_count * 18 - scored_warnings * 6)
    return {
        "passed": error_count == 0,
        "requirements_verified": all(c["status"] == "satisfied" for c in checks if c["strength"] == "required"),
        "needs_requirement_review": any(c["status"] == "unknown" and c["strength"] == "required" for c in checks),
        "requirement_checks": checks,
        "score": score,
        "error_count": error_count,
        "warning_count": warning_count,
        "issues": issues,
    }


def enrich_plan_reasons(
    plan: dict,
    parsed_intent: dict,
    user_message: str,
) -> None:
    """Replace vague timeline descriptions with scenario-aware reasons."""
    group_details = parsed_intent.get("group_details", {}) or {}
    group_type = parsed_intent.get("group_type", "")
    dietary = " ".join([
        str(item)
        for item in group_details.get("dietary_restrictions", [])
    ])
    mood_text = " ".join([
        user_message,
        str(parsed_intent.get("mood", "")),
        *[
            str(item)
            for item in parsed_intent.get("constraints", [])
        ],
        *[
            str(item)
            for item in parsed_intent.get("special_requests", [])
        ],
    ])

    is_family = group_type == "family" or any(
        word in user_message
        for word in ["老婆", "孩子", "一家", "亲子", "爸妈", "父母"]
    )
    has_child = group_details.get("has_children") or any(
        word in user_message for word in ["孩子", "亲子", "娃"]
    )
    wants_relax = any(
        word in mood_text
        for word in ["放松", "散心", "休闲", "不折腾", "轻松"]
    )
    is_healing = any(
        word in mood_text
        for word in ["情绪疗愈", "失恋", "分手", "心情不好", "难过", "emo"]
    )
    diet_health = any(
        word in dietary or word in user_message
        for word in ["减肥", "减脂", "控体重", "健康", "低卡"]
    )

    vague_words = [
        "户外活动",
        "附近餐厅",
        "环境优美",
        "用餐",
        "休闲游玩",
        "附近散步",
        "适合群体需求",
        "餐厅用餐",
    ]

    def is_vague(text: str) -> bool:
        if not text or len(text.strip()) < 12:
            return True
        return any(word in text for word in vague_words)

    for item in plan.get("timeline", []):
        activity_type = item.get("activity_type")
        if activity_type == "transport":
            continue
        current = item.get("description", "")
        if not is_vague(current):
            continue

        venue_name = item.get("venue_name") or item.get("title", "这里")
        if activity_type == "play":
            if is_healing:
                reason = (
                    f"{venue_name}节奏安静、不强社交，"
                    "适合一个人慢慢走走，把心情缓下来"
                )
            elif has_child:
                reason = (
                    f"{venue_name}适合孩子跑跳放电，父母也能一起参与，"
                    "轻松增进亲子互动"
                )
            elif is_family:
                reason = (
                    f"{venue_name}节奏轻松不折腾，适合一家人边逛边聊，"
                    "放松半天刚好"
                )
            elif wants_relax:
                reason = (
                    f"{venue_name}离得近、节奏慢，适合随便转转，"
                    "不需要赶行程"
                )
            else:
                reason = (
                    f"{venue_name}转场方便，活动强度适中，"
                    "适合作为今天的主要玩乐点"
                )
        elif activity_type == "eat":
            if diet_health:
                reason = (
                    f"{venue_name}距离上一站近，适合家庭落座休息，"
                    "也方便选择清淡低负担菜品"
                )
            elif has_child:
                reason = (
                    f"{venue_name}离上一站近，亲子友好，"
                    "孩子休息吃饭都方便，少折腾"
                )
            elif is_healing:
                reason = (
                    f"{venue_name}一人用餐压力小，环境相对安静，"
                    "适合坐下来慢慢吃点东西"
                )
            else:
                reason = (
                    f"{venue_name}转场方便，适合边吃边聊，"
                    "招牌菜口味稳妥不容易踩雷"
                )
        else:
            if is_healing:
                reason = (
                    f"{venue_name}适合饭后慢慢散步，留一点独处时间，"
                    "不把行程排太满"
                )
            elif is_family:
                reason = (
                    f"{venue_name}适合饭后轻松走走，让孩子消食，"
                    "也给一家人留点聊天时间"
                )
            else:
                reason = (
                    f"{venue_name}离前一站近，适合收尾放松，"
                    "避免来回折返"
                )

        item["description"] = reason[:80]
