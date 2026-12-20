"""Stateless POI normalization and hard-requirement rules for the Planner."""

from __future__ import annotations

import math
import re
from typing import Any, List, Optional

from app.domain.place_evidence import (
    is_avoided_place_name,
    is_specific_place_name,
    place_coordinates_valid,
    place_fields_match_keyword,
    place_keyword_aliases,
)


_HARD_REQUIREMENT_EQUIVALENT_GROUPS = (
    ("电影院", "影城", "影院", "电影", "看电影", "imax"),
    (
        "展览馆",
        "美术馆",
        "艺术馆",
        "博物馆",
        "展览",
        "看展",
    ),
    ("拍照打卡", "网红打卡", "网红打卡地", "拍照", "打卡"),
    ("日本料理", "日料", "寿司"),
    ("西餐厅", "西餐", "牛排"),
    ("轻食", "健康餐", "健康轻食", "低卡"),
    ("夜宵", "宵夜"),
    ("茶馆", "喝茶"),
    (
        "足疗按摩",
        "按摩足疗",
        "按摩",
        "按摩店",
        "足疗",
        "足浴",
        "足道",
        "推拿",
    ),
    (
        "公园",
        "公园散步",
        "城市公园",
        "逛公园",
        "散步",
        "户外散步",
        "休闲散步",
    ),
)

_STRUCTURAL_MEAL_KEYWORDS = {
    "早餐",
    "午餐",
    "晚餐",
    "吃饭",
    "用餐",
    "餐厅",
    "饭店",
}


def _offset_location(
    home_location: Optional[dict],
    lng_delta: float = 0.0,
    lat_delta: float = 0.0,
) -> dict:
    """2026-06-04: 备用方案坐标优先围绕用户定位生成，避免 fallback 地图跳到北京默认坐标。"""
    if home_location:
        try:
            return {
                "longitude": round(
                    float(home_location.get("longitude", 0)) + lng_delta,
                    6,
                ),
                "latitude": round(
                    float(home_location.get("latitude", 0)) + lat_delta,
                    6,
                ),
            }
        except Exception:
            pass
    return {"longitude": 0.0, "latitude": 0.0}


def _location_to_dict(location: Any) -> dict:
    """2026-06-04: 统一把 Pydantic Location 或普通 dict 转成前端可用坐标字典。"""
    if not location:
        return {"longitude": 0.0, "latitude": 0.0}
    if isinstance(location, dict):
        return {
            "longitude": float(
                location.get("longitude", location.get("lng", 0)) or 0
            ),
            "latitude": float(
                location.get("latitude", location.get("lat", 0)) or 0
            ),
        }
    return {
        "longitude": float(getattr(location, "longitude", 0) or 0),
        "latitude": float(getattr(location, "latitude", 0) or 0),
    }


def _poi_to_candidate(poi: Any, keyword: str, category: str) -> dict:
    """2026-06-04: 快速模式将高德 POI 规整为候选池，后续 Planner 只能从候选池选点。"""
    return {
        "provider": "amap",
        "id": str(getattr(poi, "id", "") or ""),
        "name": str(getattr(poi, "name", "") or ""),
        "type": str(getattr(poi, "type", "") or ""),
        "typecode": str(getattr(poi, "typecode", "") or ""),
        "address": str(getattr(poi, "address", "") or ""),
        "location": _location_to_dict(getattr(poi, "location", None)),
        "tel": getattr(poi, "tel", None),
        "rating": getattr(poi, "rating", None),
        "average_cost": getattr(poi, "average_cost", None),
        "province": getattr(poi, "province", None),
        "city": getattr(poi, "city", None),
        "district": getattr(poi, "district", None),
        "adcode": getattr(poi, "adcode", None),
        "business_area": getattr(poi, "business_area", None),
        "keyword": keyword,
        "category": category,
    }


def _has_valid_location(value: Any) -> bool:
    """2026-06-05: 判断地点坐标是否来自有效 POI，避免 0 坐标或空坐标被地图当真。"""
    location = _location_to_dict(value)
    return place_coordinates_valid(
        location.get("longitude", 0.0),
        location.get("latitude", 0.0),
    )


def _normalize_place_key(value: str) -> str:
    """2026-06-06: 统一地点名匹配，用于换站/重排时过滤旧 POI。"""
    return re.sub(
        r"[\s·・\-()（）【】\[\]店馆餐厅棋牌室麻将馆酒吧]",
        "",
        value or "",
    ).lower()


def _is_avoided_place(
    name: str,
    avoid_places: Optional[List[str]],
) -> bool:
    """2026-06-06: 判断候选 POI 是否命中用户显式要求避开的旧地点。"""
    return is_avoided_place_name(
        name,
        [str(value) for value in avoid_places or []],
    )


def _is_generic_place_name(name: str) -> bool:
    """2026-06-05: 识别 LLM 泛化地点名，深度模式需要重新绑定真实 POI 后才能展示。"""
    return not is_specific_place_name(name)


def _append_unique(values: List[str], items: List[str]) -> List[str]:
    """2026-06-05: 合并关键词列表并保持顺序，服务本次硬需求提取。"""
    result = [str(item) for item in values if item]
    for item in items:
        if item and item not in result:
            result.append(item)
    return result


def hard_requirement_keywords_equivalent(left: str, right: str) -> bool:
    """Match two intent keywords without treating them as separate stops."""

    left_aliases = hard_requirement_keyword_aliases(left)
    right_aliases = hard_requirement_keyword_aliases(right)
    return bool(left_aliases and right_aliases and left_aliases & right_aliases)


def hard_trip_item_covers_keyword(
    *,
    category: str,
    trip_keyword: str,
    keyword: str,
) -> bool:
    """Tell whether one message-backed trip slot already owns a model keyword."""

    normalized = "".join(str(keyword or "").casefold().split())
    if category == "restaurant" and normalized in _STRUCTURAL_MEAL_KEYWORDS:
        return True
    return bool(
        trip_keyword
        and hard_requirement_keywords_equivalent(trip_keyword, keyword)
    )


def reconcile_hard_keywords_with_trip(
    keywords: List[str],
    hard_trip_items: List[dict],
    *,
    category: str,
) -> List[str]:
    """Let ordered message-backed trip items own equivalent hard keywords."""

    canonical_items = [
        str(item.get("keyword") or "").strip()
        for item in hard_trip_items
        if isinstance(item, dict)
        and item.get("kind") == category
    ]
    result: List[str] = []
    for raw_keyword in keywords:
        keyword = str(raw_keyword or "").strip()
        if not keyword or any(
            hard_trip_item_covers_keyword(
                category=category,
                trip_keyword=canonical,
                keyword=keyword,
            )
            for canonical in canonical_items
        ):
            continue
        if keyword not in result:
            result.append(keyword)
    for keyword in canonical_items:
        if not keyword:
            continue
        if not any(
            hard_requirement_keywords_equivalent(keyword, existing)
            for existing in result
        ):
            result.append(keyword)
    return result


def hard_requirement_keyword_aliases(keyword: str) -> set[str]:
    """Return stable normalized aliases used across intent and adaptation."""

    normalized = "".join(str(keyword or "").casefold().split())
    aliases = set(place_keyword_aliases(keyword))
    for group in _HARD_REQUIREMENT_EQUIVALENT_GROUPS:
        normalized_group = {
            "".join(value.casefold().split()) for value in group
        }
        park_expression = (
            "公园" in normalized
            or normalized in {"散步", "户外散步", "休闲散步"}
        )
        if normalized in normalized_group or (
            "公园" in normalized_group and park_expression
        ):
            aliases.update(normalized_group)
            break
    return aliases


def _hard_requirement_covered(keyword: str, plan_text: str) -> bool:
    """2026-06-06: 判断用户显式硬需求是否被最终方案覆盖。"""
    keyword = str(keyword or "").strip()
    if not keyword:
        return True
    equivalent_groups = [
        ["棋牌室", "麻将馆", "麻将", "棋牌", "打麻将"],
        ["电影院", "影城", "影院", "电影", "IMAX", "imax"],
        ["烧烤", "烤肉", "烤串"],
        ["火锅", "涮锅"],
        ["KTV", "唱歌", "量贩"],
        ["咖啡馆", "咖啡"],
        ["酒吧", "清吧", "小酒馆", "喝酒"],
        ["剧本杀", "剧本"],
        ["密室逃脱", "密室"],
        ["电玩城", "电玩", "游戏厅"],
        ["台球厅", "台球"],
        ["桌游吧", "桌游"],
    ]
    for group in equivalent_groups:
        if keyword in group:
            return any(item in plan_text for item in group)
    return keyword in plan_text


def _keyword_aliases(keyword: str) -> List[str]:
    """2026-06-07: Canonical hard-requirement aliases shared by search, ranking and QA."""
    return list(place_keyword_aliases(keyword))


def _candidate_actual_text(candidate: dict) -> str:
    """2026-06-07: Text from the landed POI itself, excluding search keywords."""
    return " ".join(
        [
            str(candidate.get("name") or candidate.get("venue_name") or ""),
            str(
                candidate.get("type")
                or candidate.get("venue_type")
                or candidate.get("poi_type")
                or ""
            ),
            str(
                candidate.get("address")
                or candidate.get("venue_address")
                or ""
            ),
        ]
    )


def _candidate_matches_keyword(candidate: dict, keyword: str) -> bool:
    return place_fields_match_keyword(
        name=str(candidate.get("name") or candidate.get("venue_name") or ""),
        poi_type=str(
            candidate.get("type")
            or candidate.get("venue_type")
            or candidate.get("poi_type")
            or ""
        ),
        address=str(
            candidate.get("address")
            or candidate.get("venue_address")
            or ""
        ),
        required_keyword=keyword,
    )


def _plan_item_matches_keyword(item: dict, keyword: str) -> bool:
    """2026-06-07: Match requirements against the landed POI, not decorative tags."""
    candidate = {
        "name": item.get("venue_name") or item.get("title", ""),
        "type": item.get("venue_type") or item.get("poi_type") or "",
        "address": item.get("venue_address", ""),
    }
    return _candidate_matches_keyword(candidate, keyword)


_POI_TAG_GROUPS = [
    ("KTV", ["KTV", "量贩", "唱歌", "K歌"]),
    ("棋牌室", ["棋牌室", "棋牌馆", "棋牌", "麻将馆", "麻将", "麻馆"]),
    ("电影院", ["电影院", "影院", "影城", "电影", "IMAX", "imax"]),
    ("火锅", ["火锅", "涮锅"]),
    ("烧烤", ["烧烤", "烤肉", "烤串"]),
    ("小酒馆", ["小酒馆", "清吧", "酒吧", "喝酒"]),
    ("咖啡", ["咖啡馆", "咖啡"]),
    ("桌游", ["桌游吧", "桌游"]),
    ("台球", ["台球厅", "台球"]),
    ("电玩城", ["电玩城", "电玩", "游戏厅"]),
    ("密室", ["密室逃脱", "密室"]),
    ("剧本杀", ["剧本杀", "剧本"]),
]


def _is_poi_domain_tag(tag: str) -> bool:
    tag = str(tag or "").strip()
    if not tag:
        return False
    return any(
        tag == label or tag in aliases
        for label, aliases in _POI_TAG_GROUPS
    )


def _derive_actual_poi_tags(
    candidate: dict,
    activity_type: str,
    existing_tags: Optional[List[str]] = None,
) -> List[str]:
    """2026-06-07: Build visible tags from POI fields so labels match data."""
    tags: List[str] = []
    has_real_poi = bool(
        candidate.get("id")
        or candidate.get("poi_id")
        or _has_valid_location(
            candidate.get("location") or candidate.get("venue_location")
        )
    )
    if has_real_poi:
        tags.append("真实POI")
    if activity_type == "eat":
        tags.append("用餐")
    elif activity_type == "play":
        tags.append("玩乐")
    elif activity_type == "extra":
        tags.append("收尾")

    text = _candidate_actual_text(candidate)
    for label, aliases in _POI_TAG_GROUPS:
        if any(alias and alias in text for alias in aliases):
            tags.append(label)

    blocked = {"真实POI", "交通", "用餐", "玩乐", "收尾"}
    for tag in existing_tags or []:
        tag = str(tag or "").strip()
        if not tag or tag in blocked or _is_poi_domain_tag(tag):
            continue
        tags.append(tag)
    return list(dict.fromkeys(tags))


_ACTIVITY_TITLE_MARKERS = (
    "散步",
    "慢走",
    "漫步",
    "遛弯",
    "citywalk",
    "电影",
    "观影",
    "游玩",
    "参观",
    "逛",
    "打卡",
    "拍照",
    "唱歌",
    "桌游",
    "台球",
    "吃",
    "用餐",
    "早餐",
    "午餐",
    "晚餐",
    "喝",
    "咖啡",
    "火锅",
    "烧烤",
    "休息",
    "收尾",
)


def _activity_title_after_poi_binding(
    item: dict,
    candidate_name: str,
) -> str:
    """Keep the activity in title while venue_name owns POI identity."""
    title = str(item.get("title") or "").strip()
    old_venue_name = str(item.get("venue_name") or "").strip()
    for venue_name in (old_venue_name, candidate_name):
        if venue_name:
            title = title.replace(venue_name, "")
    title = re.sub(r"^[在去往到]+", "", title).strip(" -—·:：/（）()")

    generic_titles = {
        "",
        "活动",
        "游玩",
        "体验",
        "用餐",
        "吃饭",
        "餐厅",
        "收尾",
    }
    has_activity_meaning = any(
        marker.casefold() in title.casefold()
        for marker in _ACTIVITY_TITLE_MARKERS
    )
    if title not in generic_titles and has_activity_meaning:
        return title

    experience_tags = [
        str(tag).strip()
        for tag in item.get("experience_tags", []) or []
        if str(tag).strip()
    ]
    if experience_tags:
        return "、".join(dict.fromkeys(experience_tags))
    return {
        "eat": "用餐安排",
        "extra": "轻松收尾",
    }.get(item.get("activity_type"), "游玩安排")


def _safe_positive_price(value: Any) -> Optional[float]:
    """Normalize a candidate reference price; zero means free, None means no data."""
    try:
        price = float(value)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(price) or price < 0:
        return None
    return round(price, 2)


def _candidate_price_fields(
    candidate: dict,
    system_estimated_cost: Any,
    party_size: Any = 1,
) -> dict:
    """Build explicit price provenance for one selected POI.

    Amap ``cost`` is a per-person reference price for supported POI types.
    ``estimated_cost`` remains the total used by the plan budget.
    """
    try:
        fallback_total = max(int(round(float(system_estimated_cost or 0))), 0)
    except (TypeError, ValueError):
        fallback_total = 0
    try:
        participants = max(int(party_size or 1), 1)
    except (TypeError, ValueError):
        participants = 1

    result = {
        "estimated_cost": fallback_total,
        "system_estimated_cost": fallback_total,
        "price_source": "system_estimate",
        "price_unit": "total",
        "reference_unit_price": None,
        "price_party_size": None,
    }
    average_cost = _safe_positive_price(candidate.get("average_cost"))
    if average_cost is None:
        return result

    result.update({
        "estimated_cost": max(int(round(average_cost * participants)), 0),
        "price_source": "amap_reference",
        "price_unit": "per_person",
        "reference_unit_price": average_cost,
        "price_party_size": participants,
    })
    return result


def _apply_candidate_price_to_plan_item(
    item: dict,
    candidate: dict,
    default_party_size: Any = None,
) -> None:
    """Adopt provider reference price or restore the saved system estimate."""
    fallback_total = item.get("system_estimated_cost")
    if fallback_total is None:
        fallback_total = item.get("estimated_cost", 0)
    party_size = (
        item.get("party_size")
        or item.get("ticket_count")
        or default_party_size
        or 1
    )
    item.update(
        _candidate_price_fields(
            candidate,
            fallback_total,
            party_size,
        )
    )


def _recalculate_plan_budget(plan: dict) -> None:
    """Rebuild budget categories from the final timeline totals."""
    categories = {
        "play": "activities",
        "eat": "dining",
        "transport": "transportation",
        "extra": "extras",
    }
    totals = {
        "activities": 0,
        "dining": 0,
        "transportation": 0,
        "extras": 0,
    }
    for item in plan.get("timeline", []) or []:
        if not isinstance(item, dict):
            continue
        category = categories.get(str(item.get("activity_type") or ""))
        if not category:
            continue
        try:
            totals[category] += max(int(round(float(item.get("estimated_cost") or 0))), 0)
        except (TypeError, ValueError):
            continue
    budget = plan.get("budget")
    if not isinstance(budget, dict):
        budget = {}
        plan["budget"] = budget
    budget.update(totals)
    budget["total"] = sum(totals.values())


def _apply_candidate_to_plan_item(
    item: dict,
    candidate: dict,
    default_party_size: Any = None,
) -> None:
    """Copy real POI fields while keeping activity copy separate."""
    old_tags = item.get("tags") if isinstance(item.get("tags"), list) else []
    candidate_name = str(candidate.get("name") or "").strip()
    activity_title = _activity_title_after_poi_binding(
        item,
        candidate_name,
    )
    item["venue_name"] = candidate.get(
        "name",
        item.get("venue_name", ""),
    )
    item["venue_address"] = candidate.get(
        "address",
        item.get("venue_address", ""),
    )
    item["venue_location"] = candidate.get(
        "location",
        item.get("venue_location"),
    )
    item["poi_provider"] = candidate.get(
        "provider",
        item.get("poi_provider", "amap"),
    )
    item["poi_id"] = candidate.get("id", item.get("poi_id", ""))
    # Never retain a model-authored category when provider metadata is absent.
    item["poi_type"] = candidate.get("type") or candidate.get("poi_type") or ""
    item["venue_type"] = item["poi_type"]
    item["poi_keyword"] = candidate.get(
        "keyword",
        item.get("poi_keyword", ""),
    )
    item["source_keyword"] = candidate.get(
        "keyword",
        item.get("source_keyword", ""),
    )
    item["poi_category"] = candidate.get(
        "category",
        item.get("poi_category", ""),
    )
    item["poi_province"] = candidate.get(
        "province",
        item.get("poi_province", ""),
    )
    item["poi_city"] = candidate.get(
        "city",
        item.get("poi_city", ""),
    )
    item["poi_district"] = candidate.get(
        "district",
        item.get("poi_district", ""),
    )
    item["poi_adcode"] = candidate.get(
        "adcode",
        item.get("poi_adcode", ""),
    )
    _apply_candidate_price_to_plan_item(
        item,
        candidate,
        default_party_size,
    )
    item.pop("poi_lock_failed", None)
    item["title"] = activity_title
    item["tags"] = _derive_actual_poi_tags(
        candidate,
        item.get("activity_type", ""),
        old_tags,
    )


def _expected_hard_keyword_for_item(
    item: dict,
    parsed_intent: dict,
) -> str:
    """A query/LLM-authored label cannot override the confirmed contract."""
    kind = "food" if item.get("activity_type") == "eat" else "activity"
    entries = [e for e in (parsed_intent.get("requirement_contract") or {}).get("requirements", [])
               if e["kind"] == kind and e.get("scope", "all") in {"all", item.get("item_id")}]
    if entries:
        from app.domain.activity_capabilities import condition_for
        capabilities = list(dict.fromkeys(condition_for(e, v)["place_requirement"] for e in entries if e["strength"] == "required"
                             and e["verification"] == "place_capability" for v in e["values"]))
        text = " ".join(str(item.get(k) or "") for k in ("venue_name", "poi_type", "title"))
        for value in capabilities:
            if any(alias and alias in text for alias in _keyword_aliases(value)):
                return value
        return capabilities[0] if len(capabilities) == 1 else ""
    explicit = str(
        item.get("expected_keyword") or item.get("hard_requirement") or ""
    ).strip()
    if explicit:
        return explicit
    activity_type = item.get("activity_type")
    actual_kind = "restaurant" if activity_type == "eat" else "venue"
    text = " ".join(
        [
            str(item.get("expected_keyword") or ""),
            str(item.get("hard_requirement") or ""),
            str(item.get("title") or ""),
            str(item.get("venue_name") or ""),
            str(item.get("description") or ""),
            (
                " ".join(str(tag) for tag in item.get("tags", []))
                if isinstance(item.get("tags"), list)
                else ""
            ),
        ]
    )
    for trip_item in parsed_intent.get("hard_trip_items", []) or []:
        if (
            not isinstance(trip_item, dict)
            or trip_item.get("kind") not in ("venue", "restaurant")
        ):
            continue
        expected_kind = (
            "restaurant"
            if trip_item.get("kind") == "restaurant"
            else "venue"
        )
        if expected_kind != actual_kind:
            continue
        keyword = str(trip_item.get("keyword") or "")
        if keyword and any(
            alias and alias in text
            for alias in _keyword_aliases(keyword)
        ):
            return keyword
    hard_keywords = (
        parsed_intent.get("hard_food_keywords", [])
        if activity_type == "eat"
        else parsed_intent.get("hard_activity_keywords", [])
    )
    for keyword in [str(value) for value in hard_keywords if value]:
        if any(
            alias and alias in text
            for alias in _keyword_aliases(keyword)
        ):
            return keyword
    return ""


def _canonical_hard_trip_items(message: str) -> List[dict]:
    """2026-06-07: Preserve explicit order, e.g. mahjong -> hotpot -> KTV."""
    rules = [
        ("venue", ["麻将", "打麻将", "棋牌"], "棋牌室"),
        ("restaurant", ["火锅"], "火锅"),
        ("venue", ["KTV", "唱歌"], "KTV"),
        ("venue", ["电影", "看电影", "影院", "影城"], "电影院"),
        ("restaurant", ["烧烤", "烤肉"], "烧烤"),
        ("restaurant", ["喝酒", "酒吧", "清吧", "小酒馆"], "小酒馆"),
        ("venue", ["桌游"], "桌游吧"),
        ("venue", ["台球"], "台球厅"),
        ("venue", ["电玩", "游戏厅", "电玩城"], "电玩城"),
        ("venue", ["密室"], "密室逃脱"),
        ("venue", ["剧本杀"], "剧本杀"),
        ("venue", ["公园散步", "逛公园", "去公园", "公园"], "公园"),
        ("venue", ["博物馆"], "博物馆"),
        ("venue", ["展览馆", "美术馆", "艺术馆", "看展", "展览"], "展览馆"),
        ("venue", ["爬山", "登山", "徒步"], "爬山"),
        ("venue", ["按摩", "足疗", "洗脚", "足浴", "足道", "推拿"], "足疗按摩"),
    ]
    found: List[tuple[int, int, dict]] = []
    for rule_index, (kind, triggers, canonical) in enumerate(rules):
        positions = _positive_trigger_positions(message, triggers)
        if positions:
            found.append(
                (
                    min(positions),
                    rule_index,
                    {"kind": kind, "keyword": canonical},
                )
            )

    # A meal expression is structural: it requires a restaurant stop without
    # pretending the user named a cuisine. A concrete food keyword refines the
    # same slot, so "晚餐吃烧烤" remains one restaurant requirement.
    has_specific_restaurant = any(
        item.get("kind") == "restaurant" for _, _, item in found
    )
    if not has_specific_restaurant:
        meal_positions = _positive_trigger_positions(
            message,
            ["早餐", "午餐", "晚餐", "吃饭", "用餐", "餐厅"],
        )
        if meal_positions:
            found.append(
                (
                    min(meal_positions),
                    len(rules),
                    {"kind": "restaurant", "keyword": ""},
                )
            )
    found.sort(key=lambda value: (value[0], value[1]))
    ordered: List[dict] = []
    seen = set()
    for _, _, item in found:
        key = (item["kind"], item["keyword"])
        if key not in seen:
            seen.add(key)
            ordered.append(item)
    return ordered


_NEGATED_TRIGGER_PREFIX = re.compile(
    r"(?:不想|不去|不吃|不安排|不要|别|无需|不用|避免|取消|跳过|不|没)"
    r"(?:再|安排|去|吃|找)?(?:一家|一个|任何|附近的)?$"
)


def _positive_trigger_positions(message: str, triggers: List[str]) -> List[int]:
    """Return non-negated trigger positions without doing general NLP."""

    positions: List[int] = []
    for trigger in triggers:
        start = 0
        while trigger:
            position = message.find(trigger, start)
            if position < 0:
                break
            prefix = message[max(0, position - 12):position]
            if not _NEGATED_TRIGGER_PREFIX.search(prefix):
                positions.append(position)
            start = position + len(trigger)
    return positions


def _message_has_positive_trigger(message: str, triggers: List[str]) -> bool:
    """Tell intent rules whether at least one explicit trigger is affirmative."""

    return bool(_positive_trigger_positions(message, triggers))
