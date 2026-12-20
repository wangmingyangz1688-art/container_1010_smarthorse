"""Check booking actions against the final itinerary, without guessing targets."""
from __future__ import annotations

import re


def _minute(value):
    match = re.fullmatch(r"(\d{1,2}):(\d{2})", str(value or ""))
    if not match:
        return None
    hour, minute = map(int, match.groups())
    return hour * 60 + minute if hour < 24 and minute < 60 else None


def capture_booking_links(plan: dict) -> list[tuple]:
    """Capture only already-consistent links before POI grounding renames stops."""
    from .plan_identity import ensure_timeline_item_ids
    ensure_timeline_item_ids(plan)
    links = []
    for action in plan.get("executable_actions") or []:
        if not isinstance(action, dict) or action.get("action_type") not in {"book_restaurant", "book_activity"}:
            continue
        if booking_consistency_issues({"timeline": plan.get("timeline"), "executable_actions": [action]}):
            continue
        field = "restaurant_name" if action["action_type"] == "book_restaurant" else "venue_name"
        old_name = action["params"][field]
        target = next(i for i in plan["timeline"] if isinstance(i, dict) and (
            i.get("item_id") == action["item_id"] if action.get("item_id")
            else str(i.get("venue_name") or "").strip() == str(old_name).strip() and i.get("activity_type") != "transport"))
        action["item_id"] = target["item_id"]
        links.append((action, target["item_id"], field, old_name))
    return links


def synchronize_grounded_bookings(plan: dict, links: list[tuple]) -> None:
    """Update names only for captured links; never create or retime bookings."""
    stops = {i.get("item_id"): i for i in plan.get("timeline", []) if isinstance(i, dict)}
    for action, item_id, field, old_name in links:
        stop = stops.get(item_id)
        if not stop or not stop.get("venue_name"):
            continue  # Keep the dangling link visible to validation.
        if (field == "restaurant_name") != (stop.get("activity_type") == "eat"):
            continue
        action["params"][field] = stop["venue_name"]
        if "address" in action["params"]:
            action["params"]["address"] = stop.get("venue_address", "")
        action["description"] = str(action.get("description") or "").replace(old_name, stop["venue_name"])


def booking_consistency_issues(plan: dict, action_ids=None) -> list[dict]:
    """Legacy actions may use an exact venue name; IDs take precedence.

    Only booking/ticket actions are checked here. Delivery and queue inquiries
    have different contracts. A missing/ambiguous target is never inferred from
    an action's prose, nor silently reassigned to another stop.
    """
    timeline = plan.get("timeline") or []
    if not isinstance(timeline, list):
        timeline = []
    stops = [i for i in timeline if isinstance(i, dict)
             and i.get("activity_type") != "transport"]
    issues = []
    for action in plan.get("executable_actions") or []:
        if not isinstance(action, dict):
            continue
        if action_ids is not None and action.get("action_id") not in action_ids:
            continue
        kind = action.get("action_type")
        if kind not in {"book_restaurant", "book_activity"}:
            continue
        params = action.get("params") or {}
        if not isinstance(params, dict):
            params = {}
        field = "restaurant_name" if kind == "book_restaurant" else "venue_name"
        name = str(params.get(field) or "").strip()
        item_id = action.get("item_id")
        matches = [i for i in stops if (i.get("item_id") == item_id if item_id
                   else bool(name) and str(i.get("venue_name") or "").strip() == name)]
        problem = None
        if len(matches) != 1:
            problem = "预约/购票未对应唯一的行程站点"
        else:
            stop = matches[0]
            if (kind == "book_restaurant") != (stop.get("activity_type") == "eat"):
                problem = "预约/购票类型与行程站点类型不一致"
            elif not name or name != str(stop.get("venue_name") or "").strip():
                problem = "预约/购票地点与行程站点不一致"
            else:
                start, end, when = map(_minute, (stop.get("start_time"), stop.get("end_time"), params.get("time")))
                if None in (start, end, when) or not start <= when < end:
                    problem = "预约/购票时间不在对应站点的行程时段内"
        if problem:
            issues.append({"action_id": action.get("action_id"), "item_id": item_id,
                           "message": f"{name or action.get('description') or kind}：{problem}"})
    return issues
