"""Typed, partial constraints shared by assistant output and confirmation APIs."""
from __future__ import annotations

import re
from copy import deepcopy
from datetime import date
from typing import Optional

from pydantic import BaseModel, ConfigDict, Field, field_validator

from .schemas import GroupDetails
from .planning_requirements import PlanningRequirement


class GroupDetailsPatch(GroupDetails):
    model_config = ConfigDict(extra="forbid")


class PlanningConstraints(BaseModel):
    model_config = ConfigDict(extra="forbid")

    requirements: dict[str, PlanningRequirement] = Field(default_factory=dict, max_length=30)
    city: Optional[str] = None
    district: Optional[str] = None
    date: Optional[str] = None
    start_time: Optional[str] = Field(default=None, pattern=r"^(?:[01]\d|2[0-3]):[0-5]\d$")
    duration_hours: Optional[int] = Field(default=None, ge=1, le=12)
    budget_limit: Optional[int] = Field(default=None, ge=0)
    group_type: Optional[str] = None
    group_size: Optional[int] = Field(default=None, ge=1, strict=True, description="已明确的总人数，不包含单位")
    group_info: Optional[GroupDetailsPatch] = None

    @field_validator("date")
    @classmethod
    def valid_date(cls, value):
        if value:
            if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
                raise ValueError("日期应为 YYYY-MM-DD")
            date.fromisoformat(value)
        return value


def validate_constraints(data: dict) -> dict:
    parsed = PlanningConstraints.model_validate(data)
    # Absent nested fields must not turn into false/empty values and erase facts.
    result = parsed.model_dump(exclude_unset=True)
    if "requirements" in data:
        result["requirements"] = {key: value.model_dump() for key, value in parsed.requirements.items()}
    for key, value in result.items():
        if value is None and key != "budget_limit":
            raise ValueError(f"{key} 不能为 null；未确定的信息请省略")
    return result


def normalize_assistant_constraints(data: dict) -> dict:
    """Compatibility at the model boundary only; never guess mixed group text."""
    result = deepcopy(data)
    value = result.get("group_info")
    if isinstance(value, str):
        match = re.fullmatch(r"\s*([1-9]\d*)\s*(?:人|位)?\s*", value)
        if match:
            size = int(match.group(1))
            if "group_size" in result and result["group_size"] != size:
                raise ValueError("人数信息互相冲突，请确认总人数")
            result["group_size"] = size
            del result["group_info"]
    return validate_constraints(result)


def merge_constraints(*layers: dict) -> dict:
    result = {}
    for layer in layers:
        for key, value in layer.items():
            if key in {"group_info", "requirements"} and isinstance(value, dict):
                result[key] = {**(result.get(key) or {}), **deepcopy(value)}
            else:
                result[key] = deepcopy(value)
    return result
