"""Stable identities for mutable activity-plan timeline slots."""

from __future__ import annotations

from typing import Any, MutableMapping
from uuid import NAMESPACE_URL, uuid5


def ensure_timeline_item_ids(plan: MutableMapping[str, Any]) -> None:
    """Add deterministic IDs without replacing identities already assigned.

    The ID represents a logical timeline slot. Local replacement operations can
    therefore preserve the ID while changing the POI bound to that slot.
    """

    timeline = plan.get("timeline")
    if not isinstance(timeline, list):
        return

    plan_id = str(plan.get("plan_id") or "unversioned-plan")
    seen: set[str] = set()
    for index, item in enumerate(timeline):
        if not isinstance(item, MutableMapping):
            continue
        existing = str(item.get("item_id") or "").strip()
        if existing and existing not in seen:
            seen.add(existing)
            continue

        order = item.get("order", index + 1)
        activity_type = str(item.get("activity_type") or "unknown")
        seed = f"smart-horse:{plan_id}:{order}:{activity_type}:{index}"
        candidate = f"item_{uuid5(NAMESPACE_URL, seed).hex[:16]}"
        suffix = 1
        while candidate in seen:
            candidate = f"item_{uuid5(NAMESPACE_URL, seed + ':' + str(suffix)).hex[:16]}"
            suffix += 1
        item["item_id"] = candidate
        seen.add(candidate)

