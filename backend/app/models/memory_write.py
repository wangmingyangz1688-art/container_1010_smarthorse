"""Typed proposals only: model output is not an authoritative user preference."""
from typing import Literal
from pydantic import BaseModel, ConfigDict, Field


class MemoryProposal(BaseModel):
    model_config = ConfigDict(extra="forbid")
    subject: str = Field(min_length=1, max_length=100)
    dimension: str = Field(min_length=1, max_length=100)
    value: str = Field(min_length=1, max_length=200)
    description: str = Field(min_length=1, max_length=400)
    relation: Literal["prefer", "avoid"]
    scope: Literal["scene", "user"] = "scene"
    condition: str = Field(default="", max_length=200)
    lifetime: Literal["temporary", "uncertain", "stable"] = "uncertain"
    source_quote: str = Field(min_length=1, max_length=2000)
    durability_quote: str = Field(default="", max_length=2000)
    scope_quote: str = Field(default="", max_length=2000)
    conflicts_with: list[str] = Field(default_factory=list, max_length=8)


class MemoryExtraction(BaseModel):
    model_config = ConfigDict(extra="forbid")
    proposals: list[MemoryProposal] = Field(default_factory=list, max_length=8)
