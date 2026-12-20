"""Bounded route verification with successful process-cache replay."""

from __future__ import annotations

from dataclasses import dataclass
import threading
import time
from typing import Callable, Mapping, Optional

from ..domain.planning_problem import MeasuredInt, MeasurementSource
from ..domain.route_draft import RouteLegRequest, SelectionRouteDraft
from ..domain.route_evidence import (
    ROUTE_CALL_BUDGET_EXHAUSTED,
    RouteEvidenceBundle,
    RouteFactSource,
    RouteLegFact,
    RouteLegOutcome,
    RouteTravelMode,
    SelectionRouteAssessment,
)
from .tool_gateway import TOOL_INVALID_RESPONSE, TOOL_UNAVAILABLE, ToolResult


RouteProvider = Callable[
    [float, float, float, float, RouteTravelMode],
    ToolResult[Mapping[str, object]],
]


@dataclass(frozen=True, slots=True)
class _RouteMetrics:
    distance_m: int
    duration_seconds: int


@dataclass(frozen=True, slots=True)
class _CacheEntry:
    metrics: _RouteMetrics
    expires_at: float


class RouteEvidenceExecutor:
    """Execute only ready selected legs; never construct a candidate matrix."""

    def __init__(
        self,
        provider: RouteProvider,
        *,
        cache_ttl_seconds: float = 600.0,
        max_cache_entries: int = 128,
        monotonic_clock: Callable[[], float] = time.monotonic,
    ) -> None:
        if cache_ttl_seconds <= 0:
            raise ValueError("cache_ttl_seconds must be greater than zero")
        if max_cache_entries <= 0:
            raise ValueError("max_cache_entries must be greater than zero")
        self._provider = provider
        self._cache_ttl_seconds = cache_ttl_seconds
        self._max_cache_entries = max_cache_entries
        self._clock = monotonic_clock
        self._cache: dict[tuple[object, ...], _CacheEntry] = {}
        self._cache_lock = threading.Lock()

    def execute(
        self,
        *,
        production_draft: Optional[SelectionRouteDraft],
        shadow_draft: Optional[SelectionRouteDraft],
        provider_call_budget: int = 4,
        travel_mode: RouteTravelMode = "walking",
    ) -> RouteEvidenceBundle:
        if provider_call_budget < 0:
            raise ValueError("provider_call_budget must be non-negative")

        now = self._clock()
        preexisting_cache = self._live_cache_snapshot(now)
        session_results: dict[
            tuple[object, ...], tuple[Optional[_RouteMetrics], Optional[str]]
        ] = {}
        provider_call_count = 0

        def assess(
            draft: Optional[SelectionRouteDraft],
        ) -> Optional[SelectionRouteAssessment]:
            nonlocal provider_call_count
            if draft is None:
                return None
            outcomes: list[RouteLegOutcome] = []
            for leg in draft.legs:
                key = self._cache_key(leg, travel_mode)
                source: RouteFactSource
                if key in preexisting_cache:
                    metrics = preexisting_cache[key]
                    error_code = None
                    source = "process_cache_replay"
                elif key in session_results:
                    metrics, error_code = session_results[key]
                    source = "same_call_reuse"
                elif provider_call_count >= provider_call_budget:
                    outcomes.append(
                        RouteLegOutcome(
                            order=leg.order,
                            status="budget_skipped",
                            error_code=ROUTE_CALL_BUDGET_EXHAUSTED,
                        )
                    )
                    continue
                else:
                    provider_call_count += 1
                    result = self._provider(
                        leg.origin.location.longitude,
                        leg.origin.location.latitude,
                        leg.destination.location.longitude,
                        leg.destination.location.latitude,
                        travel_mode,
                    )
                    if result.success and result.data is not None:
                        try:
                            metrics = self._metrics(result.data)
                        except (KeyError, TypeError, ValueError):
                            metrics = None
                            error_code = TOOL_INVALID_RESPONSE
                        else:
                            error_code = None
                            self._store_success(key, metrics, self._clock())
                    else:
                        metrics = None
                        error_code = result.error_code or TOOL_UNAVAILABLE
                    session_results[key] = (metrics, error_code)
                    source = "provider_call"

                if metrics is None:
                    outcomes.append(
                        RouteLegOutcome(
                            order=leg.order,
                            status="failed",
                            error_code=error_code or TOOL_UNAVAILABLE,
                        )
                    )
                    continue
                outcomes.append(
                    RouteLegOutcome(
                        order=leg.order,
                        status="success",
                        fact=RouteLegFact(
                            order=leg.order,
                            travel_mode=travel_mode,
                            distance_m=MeasuredInt(
                                value=metrics.distance_m,
                                source=MeasurementSource.PROVIDER_FACT,
                            ),
                            duration_seconds=MeasuredInt(
                                value=metrics.duration_seconds,
                                source=MeasurementSource.PROVIDER_FACT,
                            ),
                            source=source,
                        ),
                    )
                )
            return self._assessment(draft, tuple(outcomes))

        production = assess(production_draft)
        shadow = assess(shadow_draft)
        return RouteEvidenceBundle(
            travel_mode=travel_mode,
            provider_call_budget=provider_call_budget,
            provider_call_count=provider_call_count,
            production=production,
            shadow=shadow,
        )

    def _live_cache_snapshot(
        self,
        now: float,
    ) -> dict[tuple[object, ...], _RouteMetrics]:
        with self._cache_lock:
            expired = [
                key for key, entry in self._cache.items()
                if entry.expires_at <= now
            ]
            for key in expired:
                self._cache.pop(key, None)
            return {key: entry.metrics for key, entry in self._cache.items()}

    def _store_success(
        self,
        key: tuple[object, ...],
        metrics: _RouteMetrics,
        now: float,
    ) -> None:
        with self._cache_lock:
            if len(self._cache) >= self._max_cache_entries:
                oldest_key = min(
                    self._cache,
                    key=lambda item: self._cache[item].expires_at,
                )
                self._cache.pop(oldest_key, None)
            self._cache[key] = _CacheEntry(
                metrics=metrics,
                expires_at=now + self._cache_ttl_seconds,
            )

    @staticmethod
    def _cache_key(
        leg: RouteLegRequest,
        travel_mode: RouteTravelMode,
    ) -> tuple[object, ...]:
        return (
            travel_mode,
            round(leg.origin.location.longitude, 6),
            round(leg.origin.location.latitude, 6),
            round(leg.destination.location.longitude, 6),
            round(leg.destination.location.latitude, 6),
        )

    @staticmethod
    def _metrics(data: Mapping[str, object]) -> _RouteMetrics:
        distance = int(data["distance_m"])
        duration = int(data["duration_seconds"])
        if distance <= 0 or duration <= 0:
            raise ValueError("route facts must be positive")
        return _RouteMetrics(distance_m=distance, duration_seconds=duration)

    @staticmethod
    def _assessment(
        draft: SelectionRouteDraft,
        outcomes: tuple[RouteLegOutcome, ...],
    ) -> SelectionRouteAssessment:
        successful = tuple(item for item in outcomes if item.status == "success")
        failed_count = sum(item.status == "failed" for item in outcomes)
        skipped_count = sum(item.status == "budget_skipped" for item in outcomes)
        if (
            draft.expected_leg_count > 0
            and len(successful) == draft.expected_leg_count
        ):
            status = "complete"
            total_distance = sum(
                item.fact.distance_m.value for item in successful if item.fact
            )
            total_duration = sum(
                item.fact.duration_seconds.value for item in successful if item.fact
            )
        elif successful:
            status = "partial"
            total_distance = None
            total_duration = None
        else:
            status = "unavailable"
            total_distance = None
            total_duration = None
        return SelectionRouteAssessment(
            source=draft.source,
            draft_status=draft.status,
            status=status,
            expected_leg_count=draft.expected_leg_count,
            ready_leg_count=draft.ready_leg_count,
            successful_leg_count=len(successful),
            failed_leg_count=failed_count,
            budget_skipped_leg_count=skipped_count,
            outcomes=outcomes,
            total_distance_m=total_distance,
            total_duration_seconds=total_duration,
        )
