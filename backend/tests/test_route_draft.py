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
from app.domain.route_draft import (
    build_selection_route_draft,
    project_route_draft,
)


def _location(longitude, latitude, *, source=CoordinateSource.PROVIDER_FACT):
    return PlanningLocation(
        longitude=longitude,
        latitude=latitude,
        source=source,
    )


def _problem(*, origin=True, second_location=True):
    return PlanningProblem(
        window=PlanningWindow(start_minute=840, end_minute=1080),
        requirements=(
            PlanningRequirement(
                requirement_id="venue",
                order=0,
                category="venue",
            ),
        ),
        candidates=(
            PlanningCandidate(
                candidate_id="amap:private-venue",
                category="venue",
                location=_location(116.4, 39.9),
            ),
            PlanningCandidate(
                candidate_id="amap:private-restaurant",
                category="restaurant",
                location=(
                    _location(116.41, 39.91) if second_location else None
                ),
            ),
        ),
        origin_location=(
            _location(
                116.39,
                39.89,
                source=CoordinateSource.REQUEST_FACT,
            )
            if origin
            else None
        ),
    )


class RouteDraftTests(unittest.TestCase):
    def test_complete_draft_builds_origin_and_adjacent_candidate_legs(self):
        draft = build_selection_route_draft(
            _problem(),
            ("amap:private-venue", "amap:private-restaurant"),
            source="shadow",
        )

        self.assertEqual(draft.status, "complete")
        self.assertEqual(draft.expected_leg_count, 2)
        self.assertEqual(draft.ready_leg_count, 2)
        self.assertEqual(draft.legs[0].origin.kind, "origin")
        self.assertEqual(draft.legs[0].destination.kind, "candidate")
        self.assertEqual(
            draft.legs[1].origin.candidate_id,
            "amap:private-venue",
        )
        self.assertEqual(
            draft.legs[1].destination.candidate_id,
            "amap:private-restaurant",
        )

    def test_missing_origin_still_builds_later_adjacent_leg_as_partial(self):
        draft = build_selection_route_draft(
            _problem(origin=False),
            ("amap:private-venue", "amap:private-restaurant"),
            source="production",
        )

        self.assertEqual(draft.status, "partial")
        self.assertFalse(draft.origin_available)
        self.assertEqual(draft.ready_leg_count, 1)
        self.assertEqual(draft.missing_endpoint_leg_count, 1)

    def test_missing_candidate_coordinates_are_not_fabricated(self):
        draft = build_selection_route_draft(
            _problem(second_location=False),
            ("amap:private-venue", "amap:private-restaurant"),
            source="production",
        )

        self.assertEqual(draft.status, "partial")
        self.assertEqual(draft.located_selection_count, 1)
        self.assertEqual(draft.ready_leg_count, 1)
        self.assertEqual(draft.missing_endpoint_leg_count, 1)

    def test_unknown_production_candidate_is_counted_not_guessed(self):
        draft = build_selection_route_draft(
            _problem(),
            ("amap:not-in-context",),
            source="production",
        )

        self.assertEqual(draft.status, "unavailable")
        self.assertEqual(draft.located_selection_count, 0)
        self.assertEqual(draft.ready_leg_count, 0)
        self.assertEqual(draft.missing_endpoint_leg_count, 1)

    def test_safe_projection_contains_no_identity_or_coordinates(self):
        draft = build_selection_route_draft(
            _problem(),
            ("amap:private-venue", "amap:private-restaurant"),
            source="shadow",
        )

        serialized = json.dumps(project_route_draft(draft))
        self.assertNotIn("private-venue", serialized)
        self.assertNotIn("116.4", serialized)
        self.assertEqual(
            project_route_draft(draft),
            {
                "status": "complete",
                "selection_count": 2,
                "located_selection_count": 2,
                "expected_leg_count": 2,
                "ready_leg_count": 2,
                "missing_endpoint_leg_count": 0,
                "origin_available": True,
                "supplemental_location_count": 0,
            },
        )

    def test_trusted_supplement_completes_unknown_production_candidate(self):
        draft = build_selection_route_draft(
            _problem(),
            ("amap:private-venue", "amap:grounded-outside-context"),
            source="production",
            supplemental_locations={
                "amap:grounded-outside-context": _location(116.42, 39.92),
            },
        )

        self.assertEqual(draft.status, "complete")
        self.assertEqual(draft.located_selection_count, 2)
        self.assertEqual(draft.ready_leg_count, 2)
        self.assertEqual(draft.supplemental_location_count, 1)

    def test_unrelated_supplement_does_not_fill_unknown_candidate(self):
        draft = build_selection_route_draft(
            _problem(),
            ("amap:not-in-context",),
            source="production",
            supplemental_locations={
                "amap:different": _location(116.42, 39.92),
            },
        )

        self.assertEqual(draft.status, "unavailable")
        self.assertEqual(draft.supplemental_location_count, 0)

    def test_non_provider_supplement_cannot_fill_production_endpoint(self):
        draft = build_selection_route_draft(
            _problem(),
            ("amap:not-in-context",),
            source="production",
            supplemental_locations={
                "amap:not-in-context": _location(
                    116.42,
                    39.92,
                    source=CoordinateSource.REQUEST_FACT,
                ),
            },
        )

        self.assertEqual(draft.status, "unavailable")
        self.assertEqual(draft.located_selection_count, 0)
        self.assertEqual(draft.supplemental_location_count, 0)


if __name__ == "__main__":
    unittest.main()
