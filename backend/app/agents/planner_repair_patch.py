"""Typed minimal-patch contract for bounded Agent hard-requirement repair."""

from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass
from typing import Any, Iterable, Optional


PATCH_SCHEMA_VERSION = "agent-hard-requirement-patch-v1"
PATCH_KINDS = {"venue", "restaurant"}
PATCH_NODE_FIELDS = {
    "title",
    "description",
    "start_time",
    "end_time",
    "activity_type",
    "reason",
    "tags",
}
PROVIDER_OWNED_FIELDS = {
    "poi_id",
    "provider_id",
    "venue_id",
    "venue_name",
    "venue_address",
    "venue_location",
    "longitude",
    "latitude",
    "price",
    "inventory",
    "booking_status",
}


@dataclass(frozen=True, slots=True)
class RepairPatch:
    """One semantic node proposal tied to an existing hard requirement."""

    target_kind: str
    target_keyword: str
    node: dict[str, Any]


@dataclass(frozen=True, slots=True)
class AppliedRepairPatch:
    """A copied plan plus the raw timeline index of the inserted node."""

    plan: dict[str, Any]
    inserted_timeline_index: int


def _hard_trip_items(parsed_intent: dict[str, Any]) -> list[dict[str, str]]:
    return [
        {
            "kind": str(item.get("kind") or ""),
            "keyword": str(item.get("keyword") or ""),
        }
        for item in parsed_intent.get("hard_trip_items", [])
        if isinstance(item, dict) and item.get("kind") in PATCH_KINDS
    ]


def safe_plan_for_patch(plan: dict[str, Any]) -> dict[str, Any]:
    """Project only fields needed to propose one missing semantic node."""

    allowed_plan_fields = (
        "plan_id",
        "title",
        "summary",
        "city",
        "start_time",
        "end_time",
        "timeline",
        "executable_actions",
    )
    return {
        key: deepcopy(plan[key])
        for key in allowed_plan_fields
        if key in plan
    }


def normalize_repair_patch(
    candidate: Any,
    *,
    parsed_intent: dict[str, Any],
) -> RepairPatch:
    """Validate a strict identity-free one-node patch returned by the LLM."""

    if not isinstance(candidate, dict):
        raise ValueError("repair patch must be a JSON object")
    if set(candidate) != {"target_kind", "target_keyword", "node"}:
        raise ValueError("repair patch has unsupported top-level fields")

    target_kind = str(candidate.get("target_kind") or "")
    target_keyword = str(candidate.get("target_keyword") or "")
    if target_kind not in PATCH_KINDS:
        raise ValueError("repair patch target kind is unsupported")

    requirements = _hard_trip_items(parsed_intent)
    if {
        "kind": target_kind,
        "keyword": target_keyword,
    } not in requirements:
        raise ValueError("repair patch target is not an existing hard requirement")

    node = candidate.get("node")
    if not isinstance(node, dict) or not node:
        raise ValueError("repair patch requires one node object")
    unsupported = set(node) - PATCH_NODE_FIELDS
    if unsupported or set(node) & PROVIDER_OWNED_FIELDS:
        raise ValueError("repair patch contains unsupported node fields")

    expected_activity_type = "eat" if target_kind == "restaurant" else "play"
    if node.get("activity_type") != expected_activity_type:
        raise ValueError("repair patch activity type does not match target kind")
    for field in ("title", "start_time", "end_time"):
        if not str(node.get(field) or "").strip():
            raise ValueError(f"repair patch node requires {field}")
    if "tags" in node and not (
        isinstance(node["tags"], list)
        and all(isinstance(item, str) for item in node["tags"])
    ):
        raise ValueError("repair patch tags must be a list of strings")

    return RepairPatch(
        target_kind=target_kind,
        target_keyword=target_keyword,
        node=deepcopy(node),
    )


def _timeline_kind(item: Any) -> Optional[str]:
    if not isinstance(item, dict):
        return None
    activity_type = item.get("activity_type")
    if activity_type == "transport":
        return None
    return "restaurant" if activity_type == "eat" else "venue"


def _target_requirement_index(
    requirements: list[dict[str, str]],
    patch: RepairPatch,
) -> int:
    target = {
        "kind": patch.target_kind,
        "keyword": patch.target_keyword,
    }
    matches = [index for index, item in enumerate(requirements) if item == target]
    if len(matches) != 1:
        raise ValueError("repair patch target must identify one ordered requirement")
    return matches[0]


def _insertion_index(
    timeline: list[Any],
    requirements: list[dict[str, str]],
    target_index: int,
) -> int:
    """Place the patch after preceding requirements and their travel leg."""

    anchor = -1
    search_from = 0
    for requirement in requirements[:target_index]:
        expected_kind = requirement["kind"]
        match_index = next(
            (
                index
                for index in range(search_from, len(timeline))
                if _timeline_kind(timeline[index]) == expected_kind
            ),
            None,
        )
        if match_index is None:
            raise ValueError("preceding hard requirements are not represented")
        anchor = match_index
        search_from = match_index + 1

    insert_at = anchor + 1
    while (
        insert_at < len(timeline)
        and isinstance(timeline[insert_at], dict)
        and timeline[insert_at].get("activity_type") == "transport"
    ):
        insert_at += 1
    return insert_at


def apply_repair_patch(
    original_plan: dict[str, Any],
    patch: RepairPatch,
    *,
    parsed_intent: dict[str, Any],
) -> AppliedRepairPatch:
    """Insert exactly one node into a copied plan and preserve existing nodes."""

    timeline = original_plan.get("timeline")
    if not isinstance(timeline, list) or not timeline:
        raise ValueError("original plan requires a non-empty timeline")
    requirements = _hard_trip_items(parsed_intent)
    target_index = _target_requirement_index(requirements, patch)
    insert_at = _insertion_index(timeline, requirements, target_index)

    candidate = deepcopy(original_plan)
    candidate_timeline = candidate["timeline"]
    candidate_timeline.insert(insert_at, deepcopy(patch.node))
    _ensure_required_action(candidate, patch.target_kind)
    return AppliedRepairPatch(
        plan=candidate,
        inserted_timeline_index=insert_at,
    )


def _ensure_required_action(plan: dict[str, Any], target_kind: str) -> None:
    if target_kind != "restaurant":
        return
    actions = plan.setdefault("executable_actions", [])
    if not isinstance(actions, list):
        raise ValueError("original executable_actions must be a list")
    if any(
        isinstance(item, dict) and item.get("action_type") == "book_restaurant"
        for item in actions
    ):
        return
    actions.append(
        {
            "action_type": "book_restaurant",
            "description": "确认餐厅预约或现场排队信息",
        }
    )


def target_only_intent(
    parsed_intent: dict[str, Any],
    patch: RepairPatch,
) -> dict[str, Any]:
    """Narrow Grounding expectations to the single inserted requirement."""

    narrowed = deepcopy(parsed_intent)
    target = {
        "kind": patch.target_kind,
        "keyword": patch.target_keyword,
    }
    narrowed["hard_trip_items"] = [target]
    narrowed["hard_activity_keywords"] = (
        [patch.target_keyword]
        if patch.target_kind == "venue" and patch.target_keyword
        else []
    )
    narrowed["hard_food_keywords"] = (
        [patch.target_keyword]
        if patch.target_kind == "restaurant" and patch.target_keyword
        else []
    )
    return narrowed


def merge_grounded_patch_node(
    applied: AppliedRepairPatch,
    grounded_node: dict[str, Any],
) -> dict[str, Any]:
    """Replace only the newly inserted node in a copied candidate plan."""

    candidate = deepcopy(applied.plan)
    candidate["timeline"][applied.inserted_timeline_index] = deepcopy(
        grounded_node
    )
    return candidate


def combine_receipts(*groups: Iterable[Any]) -> tuple[Any, ...]:
    """Combine receipts without duplicating the same candidate/category pair."""

    combined: list[Any] = []
    seen: set[tuple[Any, Any]] = set()
    for group in groups:
        for receipt in group:
            key = (
                getattr(receipt, "candidate_id", None),
                getattr(receipt, "category", None),
            )
            if key in seen:
                continue
            seen.add(key)
            combined.append(receipt)
    return tuple(combined)
