import json
import unittest

from app.domain.planning_problem import (
    CoordinateSource,
    PlanningCandidate,
    PlanningLocation,
    PlanningProblem,
    PlanningRequirement,
    PlanningWindow,
)
from app.domain.route_draft import build_selection_route_draft
from app.domain.route_evidence import (
    ROUTE_CALL_BUDGET_EXHAUSTED,
    project_route_evidence,
)
from app.services.route_evidence import RouteEvidenceExecutor
from app.services.tool_gateway import (
    TOOL_INVALID_RESPONSE,
    TOOL_TIMEOUT,
    ToolResult,
)


def _location(longitude: float, latitude: float) -> PlanningLocation:
    return PlanningLocation(
        longitude=longitude,
        latitude=latitude,
        source=CoordinateSource.PROVIDER_FACT,
    )


def _draft(source="production", selection_ids=("a", "b")):
    problem = PlanningProblem(
        window=PlanningWindow(start_minute=0, end_minute=240),
        requirements=(
            PlanningRequirement(
                requirement_id="r1",
                order=0,
                category="venue",
            ),
        ),
        origin_location=_location(113.900001, 22.500001),
        candidates=(
            PlanningCandidate(
                candidate_id="a",
                category="venue",
                location=_location(113.910001, 22.510001),
            ),
            PlanningCandidate(
                candidate_id="b",
                category="restaurant",
                location=_location(113.920001, 22.520001),
            ),
        ),
    )
    return build_selection_route_draft(
        problem,
        selection_ids,
        source=source,
    )


def _success(distance=1200, duration=900):
    return ToolResult(
        data={"distance_m": distance, "duration_seconds": duration},
        error_code=None,
        retryable=False,
        attempts=1,
        duration_ms=1.0,
    )


class RouteEvidenceExecutorTests(unittest.TestCase):
    def test_deduplicates_two_drafts_and_replays_success_cache(self):
        calls = []

        def provider(*args):
            calls.append(args)
            return _success()

        executor = RouteEvidenceExecutor(provider)
        first = executor.execute(
            production_draft=_draft("production"),
            shadow_draft=_draft("shadow"),
        )
        second = executor.execute(
            production_draft=_draft("production"),
            shadow_draft=_draft("shadow"),
        )

        self.assertEqual(len(calls), 2)
        self.assertEqual(first.provider_call_count, 2)
        self.assertEqual(second.provider_call_count, 0)
        self.assertEqual(
            [item.fact.source for item in first.production.outcomes],
            ["provider_call", "provider_call"],
        )
        self.assertEqual(
            [item.fact.source for item in first.shadow.outcomes],
            ["same_call_reuse", "same_call_reuse"],
        )
        self.assertEqual(
            [item.fact.source for item in second.production.outcomes],
            ["process_cache_replay", "process_cache_replay"],
        )
        self.assertEqual(first.production.status, "complete")
        self.assertEqual(first.production.total_distance_m, 2400)
        self.assertEqual(first.production.total_duration_seconds, 1800)

    def test_failure_is_stable_reused_in_session_and_not_cached(self):
        calls = []

        def provider(*args):
            calls.append(args)
            return ToolResult(
                data=None,
                error_code=TOOL_TIMEOUT,
                retryable=True,
                attempts=1,
                duration_ms=2.0,
            )

        executor = RouteEvidenceExecutor(provider)
        first = executor.execute(
            production_draft=_draft("production", ("a",)),
            shadow_draft=_draft("shadow", ("a",)),
        )
        second = executor.execute(
            production_draft=_draft("production", ("a",)),
            shadow_draft=None,
        )

        self.assertEqual(len(calls), 2)
        self.assertEqual(first.provider_call_count, 1)
        self.assertEqual(first.production.outcomes[0].error_code, TOOL_TIMEOUT)
        self.assertEqual(first.shadow.outcomes[0].error_code, TOOL_TIMEOUT)
        self.assertEqual(second.provider_call_count, 1)

    def test_expired_success_is_called_again(self):
        calls = []
        now = [100.0]

        def provider(*args):
            calls.append(args)
            return _success()

        executor = RouteEvidenceExecutor(
            provider,
            cache_ttl_seconds=10.0,
            monotonic_clock=lambda: now[0],
        )
        executor.execute(
            production_draft=_draft("production", ("a",)),
            shadow_draft=None,
        )
        now[0] = 111.0
        second = executor.execute(
            production_draft=_draft("production", ("a",)),
            shadow_draft=None,
        )

        self.assertEqual(len(calls), 2)
        self.assertEqual(second.provider_call_count, 1)
        self.assertEqual(
            second.production.outcomes[0].fact.source,
            "provider_call",
        )

    def test_budget_is_counted_without_calling_extra_legs(self):
        calls = []

        def provider(*args):
            calls.append(args)
            return _success()

        bundle = RouteEvidenceExecutor(provider).execute(
            production_draft=_draft("production"),
            shadow_draft=None,
            provider_call_budget=1,
        )

        self.assertEqual(len(calls), 1)
        self.assertEqual(bundle.production.status, "partial")
        self.assertEqual(bundle.production.successful_leg_count, 1)
        self.assertEqual(bundle.production.budget_skipped_leg_count, 1)
        self.assertEqual(
            bundle.production.outcomes[1].error_code,
            ROUTE_CALL_BUDGET_EXHAUSTED,
        )
        self.assertIsNone(bundle.production.total_distance_m)

    def test_invalid_success_payload_is_failure_and_is_not_cached(self):
        calls = []

        def provider(*args):
            calls.append(args)
            return _success(distance=0)

        executor = RouteEvidenceExecutor(provider)
        first = executor.execute(
            production_draft=_draft("production", ("a",)),
            shadow_draft=None,
        )
        second = executor.execute(
            production_draft=_draft("production", ("a",)),
            shadow_draft=None,
        )

        self.assertEqual(len(calls), 2)
        self.assertEqual(
            first.production.outcomes[0].error_code,
            TOOL_INVALID_RESPONSE,
        )
        self.assertEqual(second.provider_call_count, 1)

    def test_projection_is_identity_and_coordinate_free(self):
        bundle = RouteEvidenceExecutor(lambda *_args: _success()).execute(
            production_draft=_draft("production"),
            shadow_draft=_draft("shadow"),
        )
        serialized = json.dumps(project_route_evidence(bundle))

        for secret in (
            "113.900001",
            "22.500001",
            '"candidate_id"',
            '"origin"',
            '"destination"',
        ):
            self.assertNotIn(secret, serialized)


if __name__ == "__main__":
    unittest.main()
