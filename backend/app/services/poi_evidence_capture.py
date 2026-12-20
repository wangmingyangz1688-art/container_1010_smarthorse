"""Request-scoped capture of structured POIs returned to tool Agents."""

from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar, copy_context
from dataclasses import dataclass
import threading
from typing import Callable, Iterator, Optional, TypeVar

from ..domain.poi_ranking import (
    POIRankingContext,
    POIRankingDecision,
    POI_RANKING_POLICY_VERSION,
    rank_poi_candidates,
)
from ..models.schemas import POIInfo
from .run_trace import get_current_run_trace


AMAP_MCP_SAME_CALL = "amap_mcp_same_call"
AMAP_REST_EXISTING_FALLBACK = "amap_rest_existing_fallback"
PROCESS_CACHE_REPLAY = "process_cache_replay"


@dataclass(frozen=True, slots=True)
class AgentPOIEvidenceRecord:
    """One same-call structured view of an Agent-selected POI search."""

    category: str
    keyword: str
    parsed: bool
    pois: tuple[POIInfo, ...] = ()
    source: str = AMAP_MCP_SAME_CALL
    ranking_context: Optional[POIRankingContext] = None
    ranking_decisions: tuple[POIRankingDecision, ...] = ()


class AgentPOIEvidenceCollector:
    """Thread-safe request-local sink; it owns no process-global evidence."""

    def __init__(self) -> None:
        self._records: list[AgentPOIEvidenceRecord] = []
        self._lock = threading.Lock()

    def add(self, record: AgentPOIEvidenceRecord) -> None:
        with self._lock:
            self._records.append(record)

    def extend(self, records: tuple[AgentPOIEvidenceRecord, ...]) -> None:
        if not records:
            return
        with self._lock:
            self._records.extend(records)

    def replay_cached(
        self,
        records: tuple[AgentPOIEvidenceRecord, ...],
    ) -> None:
        """Replay cached facts while disclosing cache provenance."""

        self.extend(
            tuple(
                AgentPOIEvidenceRecord(
                    category=record.category,
                    keyword=record.keyword,
                    parsed=record.parsed,
                    pois=record.pois,
                    source=PROCESS_CACHE_REPLAY,
                    ranking_context=record.ranking_context,
                    ranking_decisions=record.ranking_decisions,
                )
                for record in records
            )
        )

    def snapshot(self) -> tuple[AgentPOIEvidenceRecord, ...]:
        with self._lock:
            return tuple(self._records)


_CURRENT_COLLECTOR: ContextVar[Optional[AgentPOIEvidenceCollector]] = (
    ContextVar("current_agent_poi_evidence_collector", default=None)
)
_CURRENT_CATEGORY: ContextVar[str] = ContextVar(
    "current_agent_poi_evidence_category",
    default="",
)
_CURRENT_RANKING_CONTEXT: ContextVar[Optional[POIRankingContext]] = (
    ContextVar("current_agent_poi_ranking_context", default=None)
)


def get_current_poi_evidence_collector() -> Optional[AgentPOIEvidenceCollector]:
    return _CURRENT_COLLECTOR.get()


@contextmanager
def bind_poi_evidence_capture(
    collector: AgentPOIEvidenceCollector,
    *,
    category: str,
    ranking_context: Optional[POIRankingContext] = None,
) -> Iterator[None]:
    """Bind a collector and candidate category for the current call context."""

    collector_token = _CURRENT_COLLECTOR.set(collector)
    category_token = _CURRENT_CATEGORY.set(category)
    ranking_token = _CURRENT_RANKING_CONTEXT.set(ranking_context)
    try:
        yield
    finally:
        _CURRENT_RANKING_CONTEXT.reset(ranking_token)
        _CURRENT_CATEGORY.reset(category_token)
        _CURRENT_COLLECTOR.reset(collector_token)


def capture_agent_poi_response(
    *,
    keyword: str,
    parsed: bool,
    pois: tuple[POIInfo, ...] = (),
) -> None:
    """Record a POI response when a request-local collector is active."""

    collector = _CURRENT_COLLECTOR.get()
    category = _CURRENT_CATEGORY.get()
    if collector is None or category not in ("venue", "restaurant"):
        return
    ranking_context = _CURRENT_RANKING_CONTEXT.get()
    ranked_pois = pois
    ranking_decisions: tuple[POIRankingDecision, ...] = ()
    if parsed and pois and ranking_context is not None:
        ranked_pois, ranking_decisions = rank_poi_candidates(
            pois,
            ranking_context,
        )
        top = ranking_decisions[: min(3, len(ranking_decisions))]
        print(
            "  [POI_RANK] "
            f"目标={ranking_context.expected_keyword}，"
            f"候选={len(pois)}，入选={len(ranked_pois)}，"
            "前三="
            + "; ".join(
                f"{item.poi_name}:{item.total_score}"
                for item in top
            )
        )
        trace = get_current_run_trace()
        if trace is not None:
            trace.emit(
                "poi_candidates_ranked",
                "planner.poi_ranking",
                metadata={
                    "policy_version": POI_RANKING_POLICY_VERSION,
                    "category": ranking_context.category,
                    "target_keyword": ranking_context.expected_keyword,
                    "keyword_source": ranking_context.keyword_source,
                    "search_query": str(keyword or "").strip(),
                    "candidate_count": len(pois),
                    "selection_count": len(ranked_pois),
                    "ranking_rows": [
                        item.to_trace_metadata()
                        for item in ranking_decisions
                    ],
                },
            )
    collector.add(
        AgentPOIEvidenceRecord(
            category=category,
            keyword=str(keyword or "").strip(),
            parsed=parsed,
            pois=ranked_pois,
            ranking_context=ranking_context,
            ranking_decisions=ranking_decisions,
        )
    )


_T = TypeVar("_T")


def propagate_poi_evidence_capture(callback: Callable[[], _T]) -> Callable[[], _T]:
    """Copy the active request context into a worker-thread callback."""

    context = copy_context()

    def wrapped() -> _T:
        return context.run(callback)

    return wrapped
