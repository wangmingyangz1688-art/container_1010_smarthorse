"""Strict fixed-response replay bindings for offline evaluations."""

from __future__ import annotations

import json
from contextlib import ExitStack, contextmanager
from copy import deepcopy
from types import SimpleNamespace
from typing import Any, Iterator
from unittest.mock import patch

from ..domain.place_evidence import (
    PlaceEvidenceRequest,
    assess_place_candidates,
)
from ..services.tool_gateway import ToolResult
from .models import EvalFixture, ExecutionMode
from ..services.run_trace import RunTrace
from .poi_search import (
    build_poi_catalog,
    materialize_replay_context,
    search_poi_catalog,
)


class ReplayMissError(RuntimeError):
    pass


def _normalized(value: Any) -> Any:
    if hasattr(value, "model_dump"):
        value = value.model_dump(mode="python")
    elif hasattr(value, "dict") and callable(value.dict):
        value = value.dict()
    if isinstance(value, dict):
        return {str(key): _normalized(value[key]) for key in sorted(value)}
    if isinstance(value, (list, tuple)):
        return [_normalized(item) for item in value]
    if isinstance(value, str):
        return value.strip()
    return value


def _replay_key(tool_name: str, arguments: dict) -> str:
    payload = {"tool_name": tool_name, "arguments": _normalized(arguments)}
    return json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _as_namespace(value: Any) -> Any:
    if isinstance(value, dict):
        return SimpleNamespace(**{key: _as_namespace(item) for key, item in value.items()})
    if isinstance(value, list):
        return [_as_namespace(item) for item in value]
    return value


class FixedReplayProvider:
    def __init__(self, fixture: EvalFixture, trace: RunTrace):
        self.fixture = fixture
        self.trace = trace
        self._responses = {
            _replay_key(entry.tool_name, entry.arguments): deepcopy(entry.result)
            for entry in fixture.tool_responses
        }
        self._used_keys: list[str] = []
        self._misses: list[str] = []
        self._poi_catalog = build_poi_catalog(fixture)
        self._search_calls = 0
        self._search_hits = 0
        self._zero_results: list[dict] = []

    def context_for(self, mode: ExecutionMode) -> dict:
        context = materialize_replay_context(self.fixture, mode)
        if context is None:
            raise ReplayMissError(
                f"fixture {self.fixture.fixture_id!r} has no {mode!r} context"
            )
        self.trace.emit(
            "replay_context",
            "evaluation.replay",
            metadata={"fixture_id": self.fixture.fixture_id, "mode": mode},
        )
        return context

    def collect_fast(self, *args: Any, **kwargs: Any) -> dict:
        return self.context_for("fast")

    def collect_agent(self, *args: Any, **kwargs: Any) -> dict:
        return self.context_for("agent")

    def _lookup(self, tool_name: str, arguments: dict) -> Any:
        key = _replay_key(tool_name, arguments)
        if key not in self._responses:
            self._misses.append(key)
            self.trace.emit(
                "replay_miss",
                "evaluation.replay",
                status="error",
                error_code="REPLAY_MISS",
                metadata={"tool_name": tool_name, "arguments": arguments},
            )
            raise ReplayMissError(f"missing fixed response for {key}")
        self._used_keys.append(key)
        self.trace.emit(
            "replay_hit",
            "evaluation.replay",
            metadata={"tool_name": tool_name, "arguments": arguments},
        )
        return deepcopy(self._responses[key])

    def search_poi_rest(
        self,
        keywords: str,
        city: str = "",
        citylimit: bool = True,
        offset: int = 10,
        location: Any = None,
        radius: int = 5000,
    ) -> list[Any]:
        arguments = {
            "keywords": keywords,
            "city": city,
            "citylimit": citylimit,
            "offset": offset,
            "location": location,
            "radius": radius,
        }
        if not self._poi_catalog:
            self._lookup(
                "search_poi_catalog",
                {"fixture_id": self.fixture.fixture_id},
            )

        self._search_calls += 1
        query, result = search_poi_catalog(
            self.fixture,
            self._poi_catalog,
            **arguments,
        )
        if result:
            self._search_hits += 1
            event = "replay_search_hit"
        else:
            self._zero_results.append({"keywords": keywords, "city": city})
            event = "replay_search_zero_result"
        self.trace.emit(
            event,
            "evaluation.replay",
            metadata={**arguments, "normalized_query": query, "result_count": len(result)},
        )
        return [_as_namespace(item) for item in result]

    def reverse_geocode(self, longitude: float, latitude: float) -> dict:
        return self._lookup(
            "reverse_geocode",
            {"longitude": longitude, "latitude": latitude},
        )

    def stats(self) -> dict:
        used = set(self._used_keys)
        return {
            "fixture_id": self.fixture.fixture_id,
            "configured_responses": len(self._responses),
            "used_responses": len(used),
            "unused_responses": len(set(self._responses) - used),
            "misses": list(self._misses),
            "search_calls": self._search_calls,
            "search_hits": self._search_hits,
            "zero_results": deepcopy(self._zero_results),
        }


class ReplayMemoryService:
    """Read fixed memory and discard writes during evaluation."""

    def __init__(self, fixture: EvalFixture):
        self._context = deepcopy(fixture.memory_context)
        self.recorded_events = 0

    def get_memory_context(self, user_id: str, scenario: dict, **_request_context) -> dict:
        context = deepcopy(self._context)
        context.setdefault("user_id", user_id)
        context.setdefault("scenario", scenario.get("primary", "general"))
        context.setdefault("used_labels", [])
        context.setdefault("stable_preferences", [])
        context.setdefault("scenario_preferences", [])
        context.setdefault("object_memories", [])
        context.setdefault("prompt", "No fixed memory for this evaluation case.")
        return context

    def record_message_event(self, **kwargs: Any) -> dict:
        self.recorded_events += 1
        return {"stored": False, "reason": "evaluation_replay"}


class ReplayPlaceAuthenticitySkill:
    """In-process deterministic Skill used only by fixed evaluations."""

    def assess(self, request: PlaceEvidenceRequest) -> ToolResult:
        return ToolResult(
            data=assess_place_candidates(request),
            error_code=None,
            retryable=False,
            attempts=1,
            duration_ms=0.0,
        )

    def close(self) -> None:
        return None


@contextmanager
def bind_fixed_replay(
    planner: Any,
    provider: FixedReplayProvider,
    memory_service: ReplayMemoryService,
) -> Iterator[None]:
    """Bind replay only inside the sequential offline evaluation process."""

    place_skill = ReplayPlaceAuthenticitySkill()
    with ExitStack() as stack:
        stack.enter_context(
            patch(
                "app.agents.activity_planner_agent.get_amap_service",
                return_value=provider,
            )
        )
        stack.enter_context(
            patch(
                "app.services.amap_service.get_amap_service",
                return_value=provider,
            )
        )
        stack.enter_context(
            patch(
                "app.agents.activity_planner_agent.get_memory_service",
                return_value=memory_service,
            )
        )
        stack.enter_context(
            patch(
                "app.agents.activity_planner_agent.get_place_authenticity_skill",
                return_value=place_skill,
            )
        )
        stack.enter_context(
            patch.object(
                type(planner),
                "_collect_planning_context_fast",
                side_effect=provider.collect_fast,
                create=True,
            )
        )
        stack.enter_context(
            patch.object(
                type(planner),
                "_collect_planning_context_parallel",
                side_effect=provider.collect_agent,
                create=True,
            )
        )
        yield
