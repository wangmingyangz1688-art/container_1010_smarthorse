"""Compile visit goals into a place predicate AND a scheduled, grounded stop.

This is a conservative grammatical decomposition, not a list of venue aliases.
Specialized activities (e.g. climbing, diving, massage) remain capability claims.
"""
import math
import re


_VISIT = re.compile(r"^(?:去)?(?P<action>逛一逛|逛逛|逛|参观|游览)(?:一下)?(?P<place>[^\s，,。；;、/]{2,30})$")
_COMPOUND = re.compile(r"和|以及|然后|之后|再|或者|并且|不要|不想|不能|或")


def acceptance_condition(value, kind):
    text = str(value).strip()
    match = _VISIT.fullmatch(text) if kind == "activity" else None
    if match and not _COMPOUND.search(match["place"]):
        return {"goal": value, "behavior": "visit", "place_requirement": match["place"],
                "requires_scheduled_stay": True}
    return {"goal": value, "behavior": "capability", "place_requirement": value,
            "requires_scheduled_stay": False}


def place_requirement(value, kind):
    return acceptance_condition(value, kind)["place_requirement"]


def has_grounded_visit(stop, *, allow_meal=False):
    if stop.get("activity_type") in {None, "transport"} or (stop.get("activity_type") == "eat" and not allow_meal):
        return False
    if not stop.get("poi_id") or stop.get("poi_grounding_status") != "locked":
        return False
    location = stop.get("venue_location") or {}
    try:
        lon, lat = float(location["longitude"]), float(location["latitude"])
        if not (math.isfinite(lon) and math.isfinite(lat) and -180 <= lon <= 180
                and -90 <= lat <= 90 and (lon or lat)):
            return False
    except (KeyError, TypeError, ValueError):
        return False
    def minutes(value):
        if not isinstance(value, str) or not re.fullmatch(r"(?:[01]\d|2[0-3]):[0-5]\d", value):
            return None
        hour, minute = map(int, value.split(":"))
        return hour * 60 + minute
    start, end = minutes(stop.get("start_time")), minutes(stop.get("end_time"))
    return start is not None and end is not None and end > start
