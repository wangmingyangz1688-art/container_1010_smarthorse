"""Explicit route choices for a single change, never inferred from chat text."""
from math import isfinite


class RouteQueryError(ValueError):
    def __init__(self, message, code="route_query_failed", retryable=False):
        super().__init__(message)
        self.code = code
        self.retryable = retryable


class RouteFeasibilityError(RouteQueryError):
    pass


def valid_location(value):
    try:
        x, y = float(value["longitude"]), float(value["latitude"])
        return isfinite(x) and isfinite(y) and -180 <= x <= 180 and -90 <= y <= 90 and (x, y) != (0, 0)
    except (KeyError, TypeError, ValueError):
        return False


def transport_mode(text):
    """Mixed or unsupported modes require a choice, never substring precedence."""
    modes = set()
    if any(x in text for x in ("步行", "走路")):
        modes.add("walking")
    if any(x in text for x in ("打车", "驾车", "自驾", "出租车")):
        modes.add("driving")
    if any(x in text for x in ("公交", "地铁")):
        modes.add("transit")
    return next(iter(modes)) if len(modes) == 1 else None


def adjacent_route_segments(plan, target_id):
    """Resolve endpoints even when a plan omitted a transport display node.

    Legacy plans can put the arrival mode on the destination activity. Missing
    legs remain descriptors until a real route and feasible timing are obtained.
    """
    items = plan.get("timeline", [])
    index = next(i for i, item in enumerate(items) if item.get("item_id") == target_id)
    segments = []
    for direction, side in ((-1, "departure"), (1, "return")):
        leg_index = index + direction
        if not 0 <= leg_index < len(items):
            continue
        leg = items[leg_index]
        missing = leg.get("activity_type") != "transport"
        if missing:
            other = leg
            destination = items[index] if direction == -1 else other
            leg = {"activity_type": "transport", "transportation": destination.get("transportation", "")}
        else:
            other_index = leg_index + direction
            other = items[other_index] if 0 <= other_index < len(items) else None
            if other is not None and other.get("activity_type") == "transport":
                raise ValueError("相邻交通段未绑定明确活动，请先核实路线")
        segments.append({"direction": direction, "side": side, "leg": leg,
                         "other": other, "missing": missing})
    return segments


def route_needs(plan, target_id, request, choices):
    needs = []
    for segment in adjacent_route_segments(plan, target_id):
        direction, side = segment["direction"], segment["side"]
        leg, other = segment["leg"], segment["other"]
        if other is None:
            if choices.get(side + "_policy") == "omit":
                continue
            location = choices.get(side + "_location") or request.get("home_location" if direction == -1 else "return_location")
            address = choices.get(side + "_address") or request.get("home_address" if direction == -1 else "return_address")
            if not valid_location(location) and not address:
                needs.append({"field": side, "message": "请补充出发地点，或确认从第一站开始计时" if direction == -1 else "请补充返程终点，或确认行程不包含返程"})
        elif not valid_location(other.get("venue_location")):
            raise ValueError("相邻活动缺少有效坐标，请先核实该地点或整体重排")
        mode = choices.get(side + "_mode") or transport_mode(str(leg.get("transportation", "")))
        if mode not in ("walking", "driving"):
            needs.append({"field": side + "_mode", "message": "请确认这一段采用步行还是驾车；本次局部替换暂不支持公交、地铁或骑行核时"})
    return needs


def resolve_route_addresses(amap, plan, target_id, request, choices):
    """Resolve only explicitly supplied boundary addresses, cache successful facts."""
    for side, request_key in (("departure", "home"), ("return", "return")):
        if choices.get(side + "_policy") == "omit":
            continue
        location = choices.get(side + "_location") or request.get(request_key + "_location")
        address = choices.get(side + "_address") or request.get(request_key + "_address")
        if address and not valid_location(location):
            from .planning_decisions import PlanningDecisionRequired
            try:
                found = amap.geocode(address, request.get("city"))
            except PlanningDecisionRequired as exc:
                return [{"field": side, "message": str(exc)}]
            location = found.model_dump() if hasattr(found, "model_dump") else found
            if not valid_location(location):
                return [{"field": side, "message": "未能定位该地址，请填写更明确的地址，或选择不计此段交通"}]
        if valid_location(location):
            choices[side + "_location"] = location
    return []
