"""One requirement contract, separate retrieval tasks and evidence assessments.

Queries and model-authored descriptions are never provider evidence. This module
is pure: no model, database, or provider calls; contracts can be replayed offline.
"""
from copy import deepcopy
from .activity_acceptance import has_grounded_visit
from .activity_capabilities import condition_for, provider_supports


# Compatibility for historical meal-goal records, not a growing POI alias list.
_LEGACY_MEAL_GOALS = {"吃饭", "用餐", "聚餐", "午餐", "晚餐", "早餐", "午饭", "晚饭"}


def compile_requirements(request, item_id=None):
    entries = []
    for key, raw in (request.get("requirements") or {}).items():
        if raw.get("withdrawn"):
            continue
        if item_id is not None and raw.get("scope", "all") not in {"all", item_id}:
            continue
        entry = deepcopy(raw)
        entry.update(requirement_id=key, scope=raw.get("scope", "all"),
                     strength=raw.get("strength", "required"), operator=raw.get("operator", "all"))
        verification = raw.get("verification", "auto")
        if verification == "auto":
            if raw["kind"] == "spatial":
                verification = "spatial"
            elif raw.get("capability_map"):
                verification = "place_capability"
            elif raw["kind"] in {"experience", "preference"}:
                verification = raw["kind"]
            elif raw["kind"] == "food" and set(raw.get("values", [])) <= _LEGACY_MEAL_GOALS and raw.get("values"):
                verification = "scheduled_activity"
            else:
                verification = "place_capability"
        entry["verification"] = verification
        entry["values"] = list(dict.fromkeys(raw.get("values", [])))
        entry["excluded"] = list(dict.fromkeys(raw.get("excluded", [])))
        entry["acceptance_conditions"] = [condition_for(entry, v) for v in entry["values"]]
        entries.append(entry)
    return {"version": 2, "requirements": entries}


def retrieval_tasks(contract, kind=None, item_id=None):
    tasks = []
    for entry in contract["requirements"]:
        if kind and entry["kind"] != kind:
            continue
        if entry["kind"] not in {"food", "activity"}:
            continue
        if entry["scope"] not in {"all", item_id}:
            continue
        terms = entry.get("search_terms") or (
            (["餐厅"] if entry["kind"] == "food" else [])
            if entry["verification"] == "scheduled_activity" else [c["place_requirement"] for c in entry["acceptance_conditions"]])
        for term in terms:
            if term and term not in entry["excluded"]:
                tasks.append({"requirement_id": entry["requirement_id"], "query": term,
                              "kind": entry["kind"], "strength": entry["strength"],
                              "evidence_claim": False})
    # Specific preferences are useful retrieval directions, not hard constraints.
    return sorted(tasks, key=lambda task: task["query"] == "餐厅")


def search_terms(intent, kind):
    contract = intent.get("requirement_contract") or {"requirements": []}
    return list(dict.fromkeys(t["query"] for t in retrieval_tasks(contract, kind)))


def requirement_checks(plan, request):
    """Return one assessment per requirement with item-level provider evidence.

    Unknown is not false and is never silently accepted as a hard requirement.
    Scheduled activities concern the itinerary; venue identity is checked by the
    grounding validator. Experience prose only proves that an action was planned.
    """
    checks = []
    for entry in compile_requirements(request)["requirements"]:
        if entry["kind"] == "spatial":
            from app.services.spatial_requirements import spatial_check
            checks.append(spatial_check(plan, entry))
            continue
        stops = [s for s in plan.get("timeline", []) if s.get("activity_type") != "transport"
                 and (entry["scope"] == "all" or s.get("item_id") == entry["scope"])
                 and (entry["kind"] != "food" or s.get("activity_type") == "eat")
                 and (entry["kind"] != "activity" or s.get("activity_type") != "eat")]
        def supports(stop, value):
            condition = condition_for(entry, value)
            from app.services.activity_evidence import detail_supports
            return provider_supports(condition, name=stop.get("venue_name", ""),
                poi_type=stop.get("poi_type") or stop.get("venue_type") or "") or detail_supports(plan, entry, value, stop)
        excluded = [s for s in stops if any(supports(s, x) for x in entry["excluded"])]
        evidence = []
        for value in entry["values"]:
            condition = condition_for(entry, value)
            place_hits = [s for s in stops if supports(s, value)]
            hits = [s for s in place_hits if not condition["requires_scheduled_stay"] or has_grounded_visit(s, allow_meal=entry["kind"] == "food")]
            from app.services.activity_evidence import detail_supports, evidence_key
            detail_rows = [(plan.get("activity_evidence") or {}).get(evidence_key(entry,value,s.get("poi_id")))
                           for s in hits if detail_supports(plan,entry,value,s)]
            evidence.append({"value": value, "condition": condition, "detail_evidence": detail_rows,
                             "place_item_ids": [s.get("item_id") for s in place_hits],
                             "item_ids": [s.get("item_id") for s in hits],
                             "source": "provider_detail_semantic_review" if detail_rows else ("provider_category_and_scheduled_visit" if condition["requires_scheduled_stay"]
                                        else "provider_fields_or_sourced_brand_fact") if hits else "insufficient"})
        if excluded:
            status, reason = "violated", "excluded_content"
        elif any(condition_for(entry, value).get("capability_id") == "unsupported" for value in entry["excluded"]):
            status, reason = "unknown", "unverified_exclusion"
        elif not entry["values"]:
            status, reason = "satisfied", "no_prohibited_evidence_found"
        elif not stops:
            status, reason = "violated", "missing_activity"
        elif entry["verification"] == "scheduled_activity":
            # A food goal is satisfied by a meal, not by a name containing 聚餐.
            status, reason = "satisfied", "itinerary_activity"
        elif entry["verification"] in {"experience", "preference"}:
            status, reason = "unknown", "subjective_or_experience_needs_evidence"
        else:
            matches = [bool(e["item_ids"]) for e in evidence]
            matched = any(matches) if entry["operator"] == "any" else all(matches)
            status, reason = ("satisfied", "provider_evidence") if matched else ("unknown", "insufficient")
        checks.append({"requirement_id": entry["requirement_id"], "status": status,
                       "reason": reason, "strength": entry["strength"], "kind": entry["kind"],
                       "verification": entry["verification"], "operator": entry["operator"],
                       "values": entry["values"], "evidence": evidence,
                       "checked_item_ids": [s.get("item_id") for s in stops],
                       "excluded_item_ids": [s.get("item_id") for s in excluded]})
    return checks


def assistant_readiness(request):
    """Concrete gaps for proactive clarification, not another intent classifier."""
    missing = []
    if not (request.get("city") or request.get("home_location")):
        missing.append({"field": "city", "question": "这次在哪个城市出发？"})
    if not request.get("date"):
        missing.append({"field": "date", "question": "打算哪一天出发？"})
    if not request.get("start_time") or not request.get("duration_hours"):
        missing.append({"field": "time", "question": "几点开始、可以安排多长时间？"})
    return {"can_plan": not missing, "required_gaps": missing,
            "optional_gaps": [k for k in ("group_size", "budget_limit") if request.get(k) is None],
            "rule": "先从用户原话提炼已知事实；只问一个影响决策的问题。可选缺项不能阻止开始。"}
