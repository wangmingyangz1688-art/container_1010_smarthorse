"""Review a local change against a freshly checked baseline, never cached scores."""
from .requirement_contract import compile_requirements, requirement_checks


_EVIDENCE_FIELDS = (
    "activity_type", "venue_name", "poi_id", "poi_type", "venue_type",
    "poi_grounding_status", "venue_location", "start_time", "end_time",
)
_GLOBAL_FACTS = ("city", "district", "date", "start_time", "duration_hours",
                 "group_size", "group_info", "budget_limit", "home_location")


def requirement_change_review(before, after, base_request, request, operation, target_item_id=None):
    issues = [i for i in (after.get("quality_report") or {}).get("issues", [])
              if i.get("category") == "session_requirement"]
    if operation != "replace_item":
        return issues, []
    old_entries = {e["requirement_id"]: e for e in compile_requirements(base_request)["requirements"]}
    new_entries = {e["requirement_id"]: e for e in compile_requirements(request)["requirements"]}
    baseline = {c["requirement_id"]: c for c in requirement_checks(before, base_request)}
    checks = {c["requirement_id"]: c for c in requirement_checks(after, request)}
    old_items = {i.get("item_id"): i for i in before.get("timeline", [])}
    new_items = {i.get("item_id"): i for i in after.get("timeline", [])}
    global_change = any(base_request.get(k) != request.get(k) for k in _GLOBAL_FACTS)
    blocking, retained = [], []
    for issue in issues:
        key = issue.get("requirement_id")
        old, new = baseline.get(key, {}), checks.get(key, {})
        dependencies = set(old.get("checked_item_ids", [])) | set(new.get("checked_item_ids", []))
        unchanged = bool(dependencies) and None not in dependencies and all(
            item_id in old_items and item_id in new_items and all(
                old_items[item_id].get(f) == new_items[item_id].get(f) for f in _EVIDENCE_FIELDS
            ) for item_id in dependencies)
        # Only an unchanged, unrelated UNKNOWN may be carried to a reviewable
        # preview. Violations, new/changed requirements and regressions block.
        carry = (not global_change and target_item_id not in dependencies and unchanged
                 and old_entries.get(key) == new_entries.get(key)
                 and old.get("status") == new.get("status") == "unknown"
                 and old.get("reason") == new.get("reason")
                 and old.get("evidence") == new.get("evidence")
                 and issue.get("evidence_status") == "unknown"
                 and issue.get("severity") != "error")
        issue["change_impact"] = "existing_unaffected" if carry else "blocking"
        (retained if carry else blocking).append(issue)
    return blocking, retained
