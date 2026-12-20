"""User-backed, session-local requirements; not model memory or POI evidence."""
from __future__ import annotations

from copy import deepcopy
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator


class SpatialRequirement(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    anchor_name: str = Field(min_length=2, max_length=300)
    metric: Literal["straight_line_m", "route_m", "travel_minutes"] = "straight_line_m"
    relation: Literal["prefer_near", "within", "closer_than_current"] = "prefer_near"
    mode: Literal["walking", "driving"] | None = None
    limit: float | None = Field(default=None, gt=0, allow_inf_nan=False, strict=True)

    @model_validator(mode="after")
    def validate_limit(self):
        if self.metric != "straight_line_m" and not self.mode:
            raise ValueError("按路线或交通时间判断远近前，请先确认步行还是驾车")
        if (self.relation == "within") != (self.limit is not None):
            raise ValueError("只有明确距离/时间上限可填写 limit；附近不能自行推定半径")
        return self


class PlanningRequirement(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    kind: Literal["food", "activity", "experience", "preference", "spatial"]
    values: list[str] = Field(default_factory=list, max_length=12)
    excluded: list[str] = Field(default_factory=list, max_length=12)
    strength: Literal["required", "preferred"] = "required"
    scope: str = Field(default="all", max_length=100)
    source_text: str = Field(min_length=1, max_length=2000)
    withdrawn: bool = False
    verification: Literal["auto", "scheduled_activity", "place_capability", "experience", "preference", "spatial"] = "auto"
    operator: Literal["all", "any"] = "all"
    search_terms: list[str] = Field(default_factory=list, max_length=6)
    capability_map: dict[str, str] = Field(default_factory=dict, max_length=24)

    spatial: SpatialRequirement | None = None

    @model_validator(mode="after")
    def validate_spatial(self):
        if (self.kind == "spatial") != (self.spatial is not None):
            raise ValueError("空间需求必须携带 spatial；其他需求不能混入空间条件")
        if self.kind == "spatial":
            if self.verification not in {"auto", "spatial"} or self.excluded or self.capability_map:
                raise ValueError("空间要求应按距离测量，不能混入活动能力或排除词")
            if self.spatial.relation == "prefer_near" and self.strength != "preferred":
                raise ValueError("附近/近一点但未给比较对象或上限时应为距离偏好；不能虚构硬限制")
        elif self.verification == "spatial":
            raise ValueError("只有空间需求可使用 spatial 验证")
        return self

    @model_validator(mode="after")
    def validate_capability_map(self):
        from app.domain.activity_capabilities import CAPABILITIES
        if set(self.capability_map) - set(self.values + self.excluded):
            raise ValueError("活动语义映射必须对应本条需求的目标或排除项")
        if any(value not in CAPABILITIES for value in self.capability_map.values()):
            raise ValueError("未知活动能力 ID；请按 capability_catalog 解释，无法验证时使用 unsupported")
        if self.capability_map and self.kind not in {"activity", "food"}:
            raise ValueError("主观体验不能伪装为场所类别证据")
        if self.capability_map and self.verification not in {"auto", "place_capability"}:
            raise ValueError("已指定活动能力时必须按场所证据验收，不能改为仅检查节点存在")
        required = {self.capability_map[v] for v in self.values if v in self.capability_map} - {"unsupported"}
        excluded = {self.capability_map[v] for v in self.excluded if v in self.capability_map} - {"unsupported"}
        if not self.withdrawn and required & excluded:
            raise ValueError("同一活动能力不能同时要求和排除，请确认取舍")
        return self

    @model_validator(mode="after")
    def no_direct_contradiction(self):
        if self.verification == "scheduled_activity" and self.kind != "food":
            raise ValueError("仅用餐环节可直接按行程存在验收；其他活动须提供场所能力证据")
        if not self.withdrawn and set(self.values) & set(self.excluded):
            raise ValueError("同一需求不能既要求又排除相同内容，请确认保留哪一项")
        return self


def merge_requirement_patches(current: dict, updates: dict) -> dict:
    """Only explicitly supplied fields change; omitted exclusions/scope survive."""
    merged = {}
    for key, patch in updates.items():
        if not isinstance(patch, dict) or not patch.get("source_text"):
            raise ValueError("需求变更必须引用用户原话")
        value = {**deepcopy(current.get(key, {})), **deepcopy(patch)}
        if isinstance(patch.get("spatial"), dict):
            old_spatial = current.get(key, {}).get("spatial") or {}
            value["spatial"] = {**old_spatial, **deepcopy(patch["spatial"])}
            anchor = value["spatial"].get("anchor_name")
            if anchor != old_spatial.get("anchor_name") and (not isinstance(anchor, str) or anchor not in patch["source_text"]):
                raise ValueError("新的距离参照点必须引用用户原话；不明确的校区或分店应先确认")
        if ("values" in patch or "excluded" in patch) and "capability_map" not in patch:
            # Never attach the old meaning to a newly replaced goal.
            retained = set(value.get("values", []) + value.get("excluded", []))
            value["capability_map"] = {k: v for k, v in value.get("capability_map", {}).items() if k in retained}
        if "values" in patch and "withdrawn" not in patch:
            value["withdrawn"] = False
        merged[key] = PlanningRequirement.model_validate(value).model_dump()
    return merged


def active_requirements(request: dict, item_id=None) -> dict:
    return {key: deepcopy(value) for key, value in (request.get("requirements") or {}).items()
            if not value.get("withdrawn") and value.get("scope", "all") in {"all", item_id}}


def apply_requirements_to_intent(intent: dict, request: dict) -> dict:
    """Compile confirmed goals once; legacy fields are projections, not facts."""
    from app.domain.requirement_contract import compile_requirements, retrieval_tasks
    from app.domain.place_evidence import place_keyword_aliases
    from app.domain.activity_acceptance import place_requirement
    from app.domain.activity_capabilities import condition_for
    result = deepcopy(intent)
    contract = compile_requirements(request)
    result["requirement_contract"] = contract
    result["retrieval_tasks"] = retrieval_tasks(contract)
    result["effective_requirements"] = active_requirements(request)
    for kind, field in (("food", "hard_food_keywords"), ("activity", "hard_activity_keywords"),
                        ("experience", "hard_experience_requirements")):
        owned = [v for v in (request.get("requirements") or {}).values()
                 if v["kind"] == kind and v.get("scope", "all") == "all"]
        if not owned:
            continue
        entries = [v for v in contract["requirements"] if v["kind"] == kind and v["scope"] == "all"]
        values = list(dict.fromkeys(x for v in entries for x in v["values"]))
        removed = {x for v in owned if v.get("withdrawn") for x in v.get("values", [])}
        removed |= {x for v in entries for x in v["excluded"]}
        # Keep the independent beverage stop during a cuisine-only edit.
        drinks = {"咖啡", "咖啡馆", "茶馆", "甜品"}
        preserved = [x for x in result.get(field, []) if kind == "food" and x in drinks and x not in removed]
        # OR groups and itinerary goals must not be flattened into AND keywords.
        hard = [condition_for(v, x)["place_requirement"] for v in entries if v["strength"] == "required"
                and v["verification"] == "place_capability" and v["operator"] == "all"
                for x in v["values"]]
        result[field] = list(dict.fromkeys(hard + preserved))
        trips = []
        for trip in result.get("hard_trip_items", []) or []:
            trip_kind = "food" if trip.get("kind") == "restaurant" else "activity"
            if trip_kind != kind:
                trips.append(trip)
                continue
            keyword = trip.get("keyword", "")
            if keyword in removed:
                continue
            if kind == "food" and keyword in drinks and keyword not in values:
                trips.append(trip)
                continue
            if not entries:
                continue
            # Keep an explicitly retained ordered capability, never overwrite all
            # restaurants with the first value. New/downgraded capabilities are
            # evaluated solely by the contract.
            projected = next((condition_for(e, keyword)["place_requirement"] for e in entries if keyword in e["values"]),
                             place_requirement(keyword, kind))
            retained = any(set(place_keyword_aliases(projected)) & set(place_keyword_aliases(v)) for v in hard)
            trip["keyword"] = projected if retained else ""
            trips.append(trip)
        result["hard_trip_items"] = trips
        for preference_field in (("food_preferences", "dining_preferences") if kind == "food"
                                 else ("activity_preferences", "preferred_activities") if kind == "activity" else ()):
            result[preference_field] = [x for x in values if x not in removed]
    return result


def requirements_text(request: dict) -> str:
    rows = []
    for entry in active_requirements(request).values():
        if entry["kind"] == "spatial":
            spec = entry["spatial"]
            metric = {"straight_line_m": "直线距离（米）", "route_m": "路线距离（米）", "travel_minutes": "交通时间（分钟）"}[spec["metric"]]
            relation = {"within": "不超过 " + str(spec.get("limit")), "prefer_near": "优先靠近，不设硬上限", "closer_than_current": "比原站更近"}[spec["relation"]]
            rows.append(f"位置：以{spec['anchor_name']}为参照，{metric}，{relation}")
            continue
        rows.append(f"{entry['kind']}（{entry['strength']}）：" + "、".join(entry["values"])
                    + ("；不要：" + "、".join(entry["excluded"]) if entry.get("excluded") else ""))
    for entry in (request.get("requirements") or {}).values():
        if entry.get("withdrawn"):
            rows.append("已撤回，不再要求：" + "、".join(entry.get("values", [])) + "（" + entry["source_text"] + "）")
    return "\n".join(rows)
