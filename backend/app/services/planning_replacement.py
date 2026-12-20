"""Single-slot replacement: provider evidence, adjacent routes, full validation."""
from __future__ import annotations

from copy import deepcopy
from math import ceil, isfinite

from app.agents.planner_poi_rules import (
    _apply_candidate_to_plan_item, _poi_to_candidate, _recalculate_plan_budget,
    _candidate_matches_keyword, _expected_hard_keyword_for_item,
)
from app.agents.planner_quality import validate_plan_rules
from app.domain.planning_session import PlanVersion, new_identifier
from app.domain.poi_ranking import POIRankingContext, rank_poi_candidates


def minutes(value):
    hour, minute = map(int, value.split(":"))
    return hour * 60 + minute


def clock(value):
    if not 0 <= value < 24 * 60:
        raise ValueError("修改后的时间超出当天范围")
    return f"{value // 60:02d}:{value % 60:02d}"


def replace_one_item(workflow, session, version, change, request, checkpoint):
    from .amap_service import get_amap_service
    amap = get_amap_service()
    def persist():
        if not workflow.store.save_checkpoint(change.change_id, checkpoint):
            raise ValueError("修改已取消")
    context = workflow.contexts.for_item_replacement(session, version, change).payload
    target = context["target_item"]
    if not target:
        raise ValueError("找不到需要修改的站点")
    category = "restaurant" if target["activity_type"] == "eat" else "venue"
    context["request"] = request
    context["requirement_snapshot"] = request.get("requirement_snapshot")
    from app.domain.capability_evidence import capability_keyword, brand_capability_evidence
    from app.models.planning_requirements import active_requirements, apply_requirements_to_intent
    context["effective_requirements"] = active_requirements(request, target["item_id"])
    from app.domain.requirement_contract import compile_requirements, retrieval_tasks
    contract = compile_requirements(request, target["item_id"])
    context["requirement_contract"] = contract
    contract_tasks = retrieval_tasks(contract, "food" if category == "restaurant" else "activity", target["item_id"])
    context["retrieval_tasks"] = contract_tasks
    if "search_keyword" not in checkpoint:
        answer = workflow.llm_call("replacement_query", "仅为目标站点生成检索条件，遵循当前有效需求与用户修改理由。输出 JSON {\"keyword\":\"搜索词\",\"capability\":\"纯场所类型或菜系\",\"preferences\":[\"高档等软偏好\"],\"capability_change_source\":\"用户明确改变活动类型的原话，没有则空\"}。capability 不得包含城市、区域、附近参照物或高档等形容词。用户指定的新类型优先于旧类型，不要虚构店名。", context)
        keyword = str(answer.get("keyword", "")).strip()[:60]
        if not keyword:
            raise ValueError("缺少搜索关键词，请补充希望更换的类型")
        checkpoint["search_keyword"] = keyword
        change_source = str(answer.get("capability_change_source") or "").strip()
        capability_value = str(answer.get("capability") or "").strip()
        checkpoint["capability_explicit"] = bool(capability_value and (
            (change_source and change_source in change.feedback_text) or capability_value in change.feedback_text))
        checkpoint["capability"] = capability_keyword(answer.get("capability") or keyword, request)
        checkpoint["preferences"] = answer.get("preferences") or []
    from .spatial_requirements import resolve_anchors, rank_spatial_candidates
    if "spatial_anchors" not in checkpoint:
        checkpoint["spatial_anchors"] = resolve_anchors(request, amap, target["item_id"])
        persist()
    anchors = checkpoint["spatial_anchors"]
    keyword = checkpoint["search_keyword"]
    capability = checkpoint.get("capability") or capability_keyword(keyword, request)
    from .memory_read import read_for_request, search_branches, rank_candidates, finalize_memory, record_search
    memory_request = {**request, "message": str(request.get("message", "")) + "\n本次修改：" + change.feedback_text}
    # Re-read lifecycle on resume; stopped/superseded memories cannot survive in a checkpoint.
    memory = read_for_request(session.user_id, memory_request,
                              target={**target, "title": capability})
    refresh_memory_checkpoint(checkpoint, memory)
    if "candidates" not in checkpoint:
        checkpoint["stage"] = f"正在搜索替代{target.get('venue_name', '站点')}的候选"
        if not workflow.store.save_checkpoint(change.change_id, checkpoint):
            raise ValueError("修改已取消")
        old_names = tuple(i.get("venue_name", "") for i in version.plan["timeline"] if i.get("venue_name"))
        old_ids = {i.get("poi_id") for i in version.plan["timeline"]} | set(session.avoid_poi_ids)
        neighbor = next((i for i in context.get("adjacent_activity_items", []) if i), {})
        origin = neighbor.get("venue_location") or target.get("venue_location") or {}
        ranking = POIRankingContext(category=category, expected_keyword=capability, city=request.get("city", ""),
            district=request.get("district", ""), avoid_places=old_names,
            origin_longitude=origin.get("longitude"), origin_latitude=origin.get("latitude"), top_k=8)
        # Preserve up to four base queries, with at most two optional memory branches.
        queries = list(dict.fromkeys([*(str(request.get("district") or "") + t["query"] for t in contract_tasks), keyword, str(request.get("district") or "") + capability]))[:4]
        anchor_queries = [a["name"] + " " + capability for a in anchors.values()]
        queries = list(dict.fromkeys(anchor_queries + queries))[:3]
        if checkpoint.get("expanded_search"):
            queries = checkpoint.get("remaining_search_queries", [])
        baseline_queries = list(queries)
        checkpoint["remaining_search_queries"] = []
        optional = search_branches(memory, category, queries)
        queries += [str(request.get("district") or "") + q for q in optional if q not in queries]
        usable = []
        pooled = []
        sources = {}
        attempts = checkpoint.setdefault("search_attempts", [])
        for query in queries:
            if pooled and query in baseline_queries and not checkpoint.get("expanded_search"):
                checkpoint["remaining_search_queries"].append(query)
                continue
            record_search(memory, category, query, "attempted")
            for source, search in (("amap_mcp", amap.search_poi), ("amap_rest_fallback", amap.search_poi_rest)):
                try:
                    pois = search(query, request.get("city", ""), raise_on_error=True)
                    ranked, _ = rank_poi_candidates(pois, ranking)
                    records = (amap.complete_agent_search_pois(tuple(ranked), detail_available=True)
                               if source == "amap_mcp" else ranked)
                    usable = [p for p in records if p.id not in old_ids and amap._poi_has_planning_evidence(p)]
                    attempts.append({"query": query, "source": source, "received": len(pois), "usable": len(usable)})
                except Exception as exc:
                    attempts.append({"query": query, "source": source, "error_type": type(exc).__name__, "code": getattr(exc, "code", "search_error"), "retryable": getattr(exc, "retryable", False)})
                    usable = []
                persist()
                if usable:
                    break
            if usable:
                pooled.extend(usable)
                sources.update({p.id: source for p in usable})
        usable = list({p.id: p for p in pooled}.values())
        if not usable and not checkpoint.get("prior_candidates"):
            from .planning_decisions import PlanningDecisionRequired, PlanningServiceError
            if attempts and all("error_type" in a for a in attempts):
                raise PlanningServiceError("candidate_search_unavailable", "地点查询服务未正常返回结果；不需要改变你的要求。请在服务恢复后重试。", any(a.get("retryable", False) for a in attempts))
            raise PlanningDecisionRequired("candidate_search_empty", "本轮检索未获得地址、坐标齐全的候选。不是已证明附近没有，请确认搜索范围或具体地点。",
                choices=["补充更具体的搜索地点", "保留要求，讨论其他搜索方向"], diagnostics={"search_attempts": attempts})
        checkpoint["candidates"] = [{**_poi_to_candidate(p, keyword, category), "retrieval_source": sources[p.id]} for p in usable]
        checkpoint["candidates"] = list({c["id"]:c for c in checkpoint.pop("prior_candidates", []) + checkpoint["candidates"]}.values())
        checkpoint["search_source"] = source if usable else checkpoint.get("search_source", "amap_mcp")
        workflow.store.save_checkpoint(change.change_id, checkpoint)
    candidates = [c for c in checkpoint["candidates"] if c["id"] not in checkpoint.get("rejected_candidate_ids", [])]
    if not candidates:
        raise ValueError("可用候选交通均不合适，请放宽范围或整体重排")
    candidates = rank_candidates(memory, candidates, category, request)
    candidates = rank_spatial_candidates(candidates, request, anchors, item_id=target["item_id"])
    if "selected_id" not in checkpoint:
        context = workflow.contexts.for_item_replacement(session, version, change, tool_evidence={"candidates": candidates}).payload
        context.update(request=request, requirement_snapshot=request.get("requirement_snapshot"), effective_requirements=active_requirements(request, target["item_id"]), preferences=checkpoint.get("preferences", []))
        context["memory_context"] = memory
        context["spatial_anchors"] = anchors
        context["previous_rejections"] = checkpoint.get("candidate_rejections", [])
        from .replacement_selection import select_candidate
        from .planning_decisions import PlanningDecisionRequired
        try:
            selected, reason, cost = select_candidate(workflow.llm_call, context, candidates, target, checkpoint, persist)
        except PlanningDecisionRequired:
            if checkpoint.get("remaining_search_queries") and not checkpoint.get("expanded_search"):
                checkpoint["expanded_search"] = True
                checkpoint["prior_candidates"] = checkpoint.pop("candidates")
                checkpoint["stage"] = "首轮候选不合适，正在按原要求补搜其他候选"
                persist()
                return replace_one_item(workflow, session, version, change, request, checkpoint)
            raise
        checkpoint.update(selected_id=selected["id"], selected_reason=reason, estimated_cost=cost)
        workflow.store.save_checkpoint(change.change_id, checkpoint)
    selected = next(c for c in candidates if c["id"] == checkpoint["selected_id"])
    plan = deepcopy(version.plan)
    plan["plan_id"] = new_identifier("plan")
    plan["parsed_intent"] = apply_requirements_to_intent(plan.get("parsed_intent") or {}, request)
    items = plan["timeline"]
    index = next(n for n, i in enumerate(items) if i["item_id"] == target["item_id"])
    # Construct from timing/identity only; old POI copy, images and capabilities must not leak.
    replacement = {k: deepcopy(target[k]) for k in ("item_id", "order", "activity_type", "start_time", "end_time", "transportation", "expected_keyword", "hard_requirement") if k in target}
    replacement.update(title="用餐安排" if category == "restaurant" else "活动安排", description=checkpoint["selected_reason"],
        reason=checkpoint["selected_reason"], estimated_cost=checkpoint["estimated_cost"], tags=[],
        poi_grounding_status="locked", poi_grounding_source=selected.get("retrieval_source") or checkpoint["search_source"])
    party_size = request.get("group_size") or (plan.get("parsed_intent") or {}).get("group_size") or target.get("party_size")
    _apply_candidate_to_plan_item(replacement, selected, party_size)
    if category == "restaurant" and party_size:
        replacement["party_size"] = party_size
    expected = (capability if checkpoint.get("capability_explicit") else
                capability_keyword(_expected_hard_keyword_for_item(target, plan.get("parsed_intent") or {}) or capability, request))
    # Search wording does not become a new acceptance condition.
    owned = [e for e in contract["requirements"] if e["kind"] == ("food" if category == "restaurant" else "activity")]
    if owned:
        expected = ""
    replacement["requirement_ids"] = [e["requirement_id"] for e in owned]
    replacement["expected_keyword"] = expected
    replacement["hard_requirement"] = expected
    replacement["requirement_match_status"] = "not_required" if owned else ("matched" if _candidate_matches_keyword(selected, expected) else "uncertain")
    replacement["requirement_match_evidence"] = "provider_fields" if replacement["requirement_match_status"] == "matched" else "provider_identity_only"
    brand = brand_capability_evidence(selected["name"], expected)
    if brand:
        replacement["requirement_match_evidence"] = "brand_primary_source:" + brand["source"]
    items[index] = replacement
    checkpoint["stage"] = "正在核对相邻交通和可用时间"
    workflow.store.save_checkpoint(change.change_id, checkpoint)
    update_adjacent_routes(amap, plan, index, request, checkpoint, persist)
    current_by_id = {item.get("item_id"): item for item in items}
    for original in version.plan["timeline"]:
        if original.get("item_id") != target["item_id"] and original.get("activity_type") != "transport" and current_by_id.get(original.get("item_id")) != original:
            raise ValueError("单站替换改变了其他活动，修改已阻止")
    synchronize_actions(plan, target, replacement)
    _recalculate_plan_budget(plan)
    stops = [i for i in items if i.get("activity_type") != "transport"]
    plan["poi_lock_report"] = {"total": len(stops), "locked": sum(i.get("poi_grounding_status") == "locked" for i in stops),
                               "failed": [i.get("venue_name") or i.get("title") for i in stops if i.get("poi_grounding_status") != "locked"]}
    names = [i.get("venue_name", "") for i in items if i.get("activity_type") != "transport"]
    plan["share_message"] = "本次安排：" + " → ".join(filter(None, names))
    plan["overall_tips"] = "本次替换已更新路线和费用，请查看质检与修改预览；预约仍需另行确认。"
    # Drop stale POI-specific availability and fallback copy after a place change.
    plan.pop("availability_snapshot", None)
    plan.pop("exception_strategies", None)
    validation_version = PlanVersion(version_id=version.version_id, session_id=session.session_id,
        version_number=version.version_number, plan_id=plan["plan_id"], plan=plan)
    validation = workflow.contexts.for_validation(session, validation_version, change=change, evidence={"selected_poi": selected})
    from .activity_evidence import enrich_activity_evidence
    from .spatial_requirements import assess_spatial
    enrich_activity_evidence(plan, request, amap=amap, cache=checkpoint.setdefault("activity_evidence_cache", {}))
    assess_spatial(plan, request, amap, anchors=anchors, baseline=version.plan)
    validation.payload["plan"] = plan
    plan["quality_report"] = validate_plan_rules(validation.payload["plan"], request, plan.get("parsed_intent") or {})
    plan["memory_context"] = finalize_memory(memory, plan)
    checkpoint["memory_context"] = plan["memory_context"]
    checkpoint["warnings"] = [i["message"] for i in plan["quality_report"].get("issues", [])]
    blocked = [c for c in plan["quality_report"].get("requirement_checks", [])
               if c["strength"] == "required" and c["status"] != "satisfied"
               and target["item_id"] in c["checked_item_ids"] and c["kind"] in {"spatial", "activity", "food"}]
    if blocked:
        from .planning_decisions import CandidateRequirementError
        unknown = any(c["status"] == "unknown" for c in blocked)
        label = "；".join("、".join(c["values"]) for c in blocked)
        raise CandidateRequirementError("candidate_evidence_unknown" if unknown else "candidate_requirement_conflict",
            ("已尝试的候选仍缺可验证证据，并非已证明不满足：" if unknown else "已尝试的候选未通过实际条件核对：") + label,
            choices=["讨论尚未满足的条件", "保留要求，讨论其他搜索方向"],
            diagnostics={"requirements":blocked})
    return plan


def refresh_memory_checkpoint(checkpoint, memory):
    """Resume only decisions made from the same active, applicable memory ledger."""
    prior = checkpoint.get("memory_context")
    signature = lambda ledger: (ledger.get("read_id"), [
        {k: v for k, v in row.items() if k not in {"reason", "condition_evidence"}}
        for row in ledger.get("selected", [])])
    if prior is not None and signature(prior) != signature(memory):
        for key in list(checkpoint):
            if key in {"candidates", "selected_id", "selected_reason", "estimated_cost",
                       "search_source", "search_attempts",
                       "preview_plan", "warnings"} or (key.startswith("route_") and key != "route_input"):
                checkpoint.pop(key, None)
    checkpoint["memory_context"] = memory


def update_adjacent_routes(amap, plan, index, request, checkpoint, persist=None):
    from .planning_route_input import valid_location, transport_mode, RouteQueryError, RouteFeasibilityError, adjacent_route_segments
    items = plan["timeline"]
    target = items[index]
    choices = checkpoint.get("route_input", {})
    omitted = []
    additions = []
    for segment in adjacent_route_segments(plan, target["item_id"]):
        direction, side = segment["direction"], segment["side"]
        leg, other = segment["leg"], segment["other"]
        if other is None and choices.get(side + "_policy") == "omit":
            omitted.append(leg)
            continue
        other_location = (other or {}).get("venue_location") or choices.get(side + "_location") or request.get("home_location" if direction == -1 else "return_location")
        if not valid_location(other_location) or not valid_location(target.get("venue_location")):
            raise ValueError("缺少相邻地点或出发位置的坐标，无法核对替换后的交通")
        start, end = (other_location, target["venue_location"]) if direction == -1 else (target["venue_location"], other_location)
        cache_key = f"route_{direction}"
        if cache_key not in checkpoint:
            mode = choices.get(side + "_mode") or transport_mode(str(leg.get("transportation", "")))
            if mode not in ("walking", "driving"):
                raise ValueError("请先确认步行或驾车方式")
            route_args = (start["longitude"], start["latitude"], end["longitude"], end["latitude"])
            for attempt in range(2):
                result = (amap.plan_route_by_coordinates(*route_args) if mode == "walking"
                          else amap.plan_route_by_coordinates(*route_args, route_type="driving"))
                if result.success or not result.retryable:
                    break
            if not result.success:
                raise RouteQueryError("路线查询失败，未获得有效结果；" + ("可从检查点重试" if result.retryable else "请稍后重试或取消修改，原方案已保留"),
                                      result.error_code or "route_query_failed", result.retryable)
            data = result.data or {}
            duration = float(data.get("duration_seconds", 0))
            distance = float(data.get("distance_m", 0))
            if not isfinite(duration) or duration <= 0 or not isfinite(distance) or distance < 0:
                raise RouteQueryError("高德未返回有效交通时长，未采用估算时间", "invalid_route_response")
            checkpoint[cache_key] = {"minutes": ceil(duration / 60), "mode": "步行" if mode == "walking" else "驾车",
                                     "estimated_cost": 0 if mode == "walking" else round(14 + max(0, distance / 1000 - 3) * 2.5)}
            if persist:
                persist()
        route = checkpoint[cache_key]
        travel = route["minutes"]
        if direction == -1:
            departure = minutes(other["end_time"]) if other else minutes(leg["start_time"])
            leg.update(start_time=clock(departure), end_time=clock(departure + travel))
            target["start_time"] = leg["end_time"]
        else:
            arrival = minutes(other["start_time"]) if other else minutes(leg["end_time"])
            leg.update(start_time=clock(arrival - travel), end_time=clock(arrival))
            target["end_time"] = leg["start_time"]
        leg.update(travel_minutes=travel, transportation=route["mode"], route_source="amap",
                   estimated_cost=route.get("estimated_cost", 0),
                   description=f"前往{target['venue_name'] if direction == -1 else (other or {}).get('venue_name', '返程终点')}",
                   title="前往下一站", price_source="system_estimate")
        if segment["missing"]:
            leg["item_id"] = new_identifier("item")
            additions.append((direction, leg))
    if minutes(target["end_time"]) - minutes(target["start_time"]) < 30:
        raise RouteFeasibilityError("候选交通耗时过长，不足30分钟停留；请放宽条件或整体重排", "candidate_travel_too_long")
    for direction, leg in additions:
        target_index = next(n for n, item in enumerate(items) if item["item_id"] == target["item_id"])
        insertion_index = target_index if direction == -1 else target_index + 1
        # Array order is authoritative; keep existing (possibly locked) activity metadata.
        leg["order"] = insertion_index + 1
        items.insert(insertion_index, leg)
    for leg in omitted:
        items.remove(leg)
    # Removing an explicitly excluded boundary leg changes only the plan boundary.
    if omitted:
        plan["start_time"] = items[0]["start_time"]
        plan["end_time"] = items[-1]["end_time"]
        plan["route_scope_note"] = "已按你的确认排除未指定的出发或返程路程。"


def synchronize_actions(plan, before, after):
    old_name = before.get("venue_name", "")
    kept = []
    for action in plan.get("executable_actions", []):
        params = action.get("params") or {}
        related = action.get("item_id") == before["item_id"] or any(params.get(k) == old_name for k in ("restaurant_name", "venue_name"))
        if related:
            if after["activity_type"] == "eat" and action.get("action_type") in {"book_restaurant", "check_queue"}:
                action = deepcopy(action)
                action.update(action_id=new_identifier("act"), item_id=after["item_id"], description=f"预约/查询{after['venue_name']}")
                action["params"].update(restaurant_name=after["venue_name"], time=after["start_time"])
                for field in ("address", "restaurant_address", "venue_address"):
                    if field in action["params"]:
                        action["params"][field] = after["venue_address"]
                action.pop("fallback_action", None)
                kept.append(action)
            # Ticket availability is not proven by a POI; never copy old ticket actions.
        elif action.get("action_type") == "order_delivery" and old_name and old_name in str(params):
            continue
        elif old_name and old_name in str(action):
            continue
        else:
            kept.append(action)
    plan["executable_actions"] = kept
