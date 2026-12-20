"""Shared spatial interpretation: reference point, metric, relation and evidence.

Near is a ranking preference, not an invented radius. Walking time is never
estimated from straight-line distance. All limits originate in the request.
"""
import hashlib
import json
from math import asin, cos, radians, sin, sqrt, isfinite
from .planning_route_input import valid_location
from .planning_decisions import PlanningDecisionRequired


def spatial_entries(request, item_id=None):
    return {k:v for k,v in (request.get('requirements') or {}).items() if v.get('kind') == 'spatial'
            and not v.get('withdrawn') and (item_id is None or v.get('scope','all') in ('all', item_id))}


def fingerprint(entry, stop):
    return hashlib.sha256(json.dumps([entry.get('spatial'), entry.get('scope','all'), entry.get('strength','required'), stop.get('poi_id'), stop.get('venue_location')], sort_keys=True,ensure_ascii=False).encode()).hexdigest()


def resolve_anchors(request, amap, item_id=None):
    result = {}
    entries = spatial_entries(request, item_id)
    if len(entries) > 3:
        raise PlanningDecisionRequired('spatial_scope_too_large', '本次有多个距离参照点，请先确认最重要的三个地点。')
    cache = {}
    for key, entry in entries.items():
        name = entry['spatial']['anchor_name']
        if name not in cache:
            loc = amap.geocode(name, request.get('city'))
            if loc is None:
                raise PlanningDecisionRequired('spatial_anchor_not_found', '暂未定位到“' + name + '”，请补充校区、校门或具体地址。',
                    choices=['我来补充参照地点的具体地址'])
            cache[name] = loc.model_dump()
        result[key] = {'name':name, 'location':cache[name], 'source':'amap_geocode'}
    return result


def measure(anchor, location, spec, amap):
    if not valid_location(anchor) or not valid_location(location):
        return None
    if spec['metric'] == 'straight_line_m':
        x1,y1,x2,y2 = map(radians,(anchor['longitude'],anchor['latitude'],location['longitude'],location['latitude']))
        a = sin((y2-y1)/2)**2+cos(y1)*cos(y2)*sin((x2-x1)/2)**2
        return round(6371000*2*asin(sqrt(min(1,max(0,a)))), 1)
    args = (anchor['longitude'],anchor['latitude'],location['longitude'],location['latitude'])
    try:
        result = amap.plan_route_by_coordinates(*args, route_type=spec['mode'])
    except Exception:
        return None
    if not result.success:
        return None
    field = 'duration_seconds' if spec['metric'] == 'travel_minutes' else 'distance_m'
    raw = (result.data or {}).get(field)
    if not isinstance(raw,(float,int)) or isinstance(raw,bool) or not isfinite(raw) or raw < 0:
        return None
    return round(raw/60 if field == 'duration_seconds' else raw, 1)


def assess_spatial(plan, request, amap, *, anchors=None, baseline=None):
    entries = spatial_entries(request)
    if not entries:
        return
    anchors = anchors if anchors is not None else resolve_anchors(request,amap)
    ledger = plan['spatial_evidence'] = {}
    previous = {s.get('item_id'):s for s in (baseline or {}).get('timeline',[])}
    calls = 0
    for key, entry in entries.items():
        spec, rows = entry['spatial'], []
        anchor = anchors.get(key)
        for stop in plan.get('timeline',[]):
            if stop.get('activity_type') == 'transport' or entry.get('scope','all') not in ('all',stop.get('item_id')):
                continue
            prior_rows = ((baseline or {}).get("spatial_evidence") or {}).get(key, [])
            prior = next((r for r in prior_rows if r.get("item_id") == stop.get("item_id") and
                          r.get("fingerprint") == fingerprint(entry,stop)), None)
            if prior and (anchor is None or (spec["relation"] != "closer_than_current" and
                    (prior.get("anchor") or {}).get("location") == anchor["location"])):
                rows.append(prior)
                continue
            value, before = None, None
            # A small bounded route budget; skipped measurements remain unknown.
            if anchor and (spec['metric'] == 'straight_line_m' or calls < 8):
                calls += spec['metric'] != 'straight_line_m'
                value = measure(anchor['location'], stop.get('venue_location'), spec, amap)
                old = previous.get(stop.get('item_id'))
                if spec['relation'] == 'closer_than_current' and old and (spec['metric'] == 'straight_line_m' or calls < 8):
                    calls += spec['metric'] != 'straight_line_m'
                    before = measure(anchor['location'], old.get('venue_location'), spec, amap)
            status = 'unknown'
            if value is not None:
                if spec['relation'] == 'prefer_near':
                    status = 'satisfied'  # measured soft preference, not proof of an optimal choice
                elif spec['relation'] == 'within':
                    status = 'satisfied' if value <= spec['limit'] else 'violated'
                elif before is not None:
                    status = 'satisfied' if value < before else 'violated'
            rows.append({'item_id':stop.get('item_id'),'fingerprint':fingerprint(entry,stop),
                'status':status,'value':value,'previous_value':before,'metric':spec['metric'],
                'anchor':anchor, 'source':'coordinates' if spec['metric']=='straight_line_m' else 'amap_route'})
        ledger[key] = rows


def spatial_check(plan, entry):
    stops = [s for s in plan.get('timeline',[]) if s.get('activity_type') != 'transport'
             and entry.get('scope','all') in ('all',s.get('item_id'))]
    # compile_requirements adds derived fields; fingerprint only the saved requirement.
    raw = {k:v for k,v in entry.items() if k not in ('requirement_id','acceptance_conditions')}
    rows = (plan.get('spatial_evidence') or {}).get(entry['requirement_id'], [])
    valid = []
    for stop in stops:
        hit = next((r for r in rows if r.get('item_id') == stop.get('item_id') and r.get('fingerprint') == fingerprint(raw,stop)), None)
        valid.append(hit or {'item_id':stop.get('item_id'),'status':'unknown'})
    status = 'violated' if any(r['status']=='violated' for r in valid) else 'satisfied' if valid and all(r['status']=='satisfied' for r in valid) else 'unknown'
    return {'requirement_id':entry['requirement_id'],'status':status,'reason':'spatial_measurement',
        'strength':entry['strength'],'kind':'spatial','verification':'spatial','operator':'all',
        'values':entry['values'] or [entry['spatial']['anchor_name']], 'evidence':valid,
        'checked_item_ids':[s.get('item_id') for s in stops],'excluded_item_ids':[]}


def rank_spatial_candidates(candidates, request, anchors, *, item_id=None):
    entries = spatial_entries(request,item_id)
    applicable = [(k,e) for k,e in entries.items() if k in anchors
                  and (item_id is not None or e.get("scope","all") == "all")]
    if not applicable:
        return candidates
    def score(candidate):
        loc = candidate.get('location') or candidate.get('venue_location')
        distances = [measure(anchors[k]['location'],loc,{'metric':'straight_line_m'},None) for k,e in applicable]
        # Retrieval heuristic only. Exact route/time limits are checked after selection.
        return sum(d if d is not None else float('inf') for d in distances)
    return sorted(candidates,key=score)
