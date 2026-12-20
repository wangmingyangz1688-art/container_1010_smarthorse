"""Versioned evidence policies, NOT a dictionary of user utterances.

The assistant maps language to a capability ID. Only this server-owned catalog
defines admissible provider categories. Search terms are never evidence.
An unsupported capability stays unresolved; a model cannot invent a policy.
"""
from copy import deepcopy
import re

POLICY_VERSION = "activity-capabilities-v1"
CAPABILITIES = {
    "singing": {"label": "唱歌", "query": "KTV", "categories": ["KTV"]},
    "mahjong": {"label": "棋牌活动", "query": "棋牌室", "categories": ["棋牌室"]},
    "cinema": {"label": "看电影", "query": "电影院", "categories": ["电影院"]},
    "shopping": {"label": "逛购物中心", "query": "购物中心", "categories": ["购物中心", "商场", "综合商场"]},
    "exhibition": {"label": "参观展览场所（不保证特定展期）", "query": "展览馆", "categories": ["美术馆", "博物馆", "展览馆", "会展中心"]},
    "museum": {"label": "参观博物馆", "query": "博物馆", "categories": ["博物馆"]},
    "bookshop": {"label": "逛书店", "query": "书店", "categories": ["书店", "书店音像店"]},
    "library": {"label": "去图书馆", "query": "图书馆", "categories": ["图书馆"]},
    "cafe": {"label": "去咖啡馆", "query": "咖啡馆", "categories": ["咖啡厅"]},
    "park_visit": {"label": "逛公园（不等于爬山）", "query": "公园", "categories": ["公园"]},
    "billiards": {"label": "打台球", "query": "台球厅", "categories": ["台球厅"]},
    "bowling": {"label": "打保龄球", "query": "保龄球馆", "categories": ["保龄球馆"]},
    "unsupported": {"label": "当前类别证据不能验证的活动，需要详情或澄清", "query": "", "categories": []},
}


def capability_catalog():
    return {"version": POLICY_VERSION, "capabilities": deepcopy(CAPABILITIES),
            "boundary": "仅证明一般场所类别适合此活动；不证明营业、预约、私密包间、指定展览、登山路线等额外条件。不得将专业活动降级为普通到访。"}


def condition_for(entry, goal):
    """Canonical meaning is persisted, not guessed again by each consumer."""
    from .activity_acceptance import acceptance_condition
    capability = (entry.get("capability_map") or {}).get(goal)
    if capability is None:
        condition = acceptance_condition(goal, entry["kind"])
        condition["interpretation_source"] = "legacy"
        return condition
    policy = CAPABILITIES.get(capability, CAPABILITIES["unsupported"])
    return {"goal": goal, "behavior": "capability", "capability_id": capability,
            "policy_version": POLICY_VERSION, "interpretation_source": "confirmed_semantic_mapping",
            "place_requirement": policy["query"] or goal, "requires_scheduled_stay": True}


def provider_supports(condition, *, name="", poi_type=""):
    """Exact provider category components; a mall address proves no shopping stop."""
    capability = condition.get("capability_id")
    if capability is None:
        from .place_evidence import place_fields_match_keyword
        visit = condition["behavior"] == "visit"
        target = condition["place_requirement"]
        return (visit and name == target) or place_fields_match_keyword(
            name="" if visit else name, poi_type=poi_type, address="", required_keyword=target)
    policy = CAPABILITIES.get(capability, CAPABILITIES["unsupported"])
    categories = {part.strip().casefold() for part in re.split(r"[;|；]", str(poi_type))}
    return bool(categories & {part.casefold() for part in policy["categories"]})


def candidate_supports(entry, goal, candidate):
    return provider_supports(condition_for(entry, goal), name=candidate.get("name", ""),
                             poi_type=candidate.get("type") or candidate.get("poi_type") or "")
