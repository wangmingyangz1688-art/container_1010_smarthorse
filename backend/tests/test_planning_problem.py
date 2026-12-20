import unittest

from pydantic import ValidationError

from app.domain.planning_problem import (
    CoordinateSource,
    MeasuredInt,
    MeasurementSource,
    PlanningCandidate,
    PlanningLocation,
    PlanningProblem,
    PlanningRequirement,
    PlanningWindow,
)


def _requirement(requirement_id="play", order=0):
    return PlanningRequirement(
        requirement_id=requirement_id,
        order=order,
        category="activity",
    )


class PlanningProblemTests(unittest.TestCase):
    def test_location_requires_valid_non_placeholder_coordinates(self):
        location = PlanningLocation(
            longitude=116.4,
            latitude=39.9,
            source=CoordinateSource.PROVIDER_FACT,
        )

        self.assertEqual(location.source, CoordinateSource.PROVIDER_FACT)
        with self.assertRaises(ValidationError):
            PlanningLocation(
                longitude=0,
                latitude=0,
                source=CoordinateSource.PROVIDER_FACT,
            )
        with self.assertRaises(ValidationError):
            PlanningLocation(
                longitude=181,
                latitude=39.9,
                source=CoordinateSource.PROVIDER_FACT,
            )

    def test_measurement_requires_explicit_value_provenance_pair(self):
        fact = MeasuredInt(
            value=120,
            source=MeasurementSource.PROVIDER_FACT,
        )
        estimate = MeasuredInt(
            value=90,
            source=MeasurementSource.DETERMINISTIC_ESTIMATE,
        )
        unknown = MeasuredInt()

        self.assertEqual(fact.value, 120)
        self.assertEqual(estimate.value, 90)
        self.assertIsNone(unknown.value)
        self.assertEqual(unknown.source, MeasurementSource.UNKNOWN)

        with self.assertRaises(ValidationError):
            MeasuredInt(value=0, source=MeasurementSource.UNKNOWN)
        with self.assertRaises(ValidationError):
            MeasuredInt(source=MeasurementSource.PROVIDER_FACT)

    def test_window_exposes_duration_and_supports_next_day_minutes(self):
        window = PlanningWindow(start_minute=23 * 60, end_minute=25 * 60)

        self.assertEqual(window.duration_minutes, 120)
        with self.assertRaises(ValidationError):
            PlanningWindow(start_minute=600, end_minute=600)

    def test_requirement_needs_a_category_or_keyword(self):
        with self.assertRaises(ValidationError):
            PlanningRequirement(requirement_id="empty", order=0)

        requirement = PlanningRequirement(
            requirement_id="food",
            order=0,
            required_keyword="火锅",
        )
        self.assertEqual(requirement.required_keyword, "火锅")

    def test_problem_rejects_ambiguous_or_duplicate_identity(self):
        window = PlanningWindow(start_minute=600, end_minute=900)
        first = _requirement("first", 0)

        with self.assertRaises(ValidationError):
            PlanningProblem(
                window=window,
                requirements=(first, _requirement("first", 1)),
            )
        with self.assertRaises(ValidationError):
            PlanningProblem(
                window=window,
                requirements=(first, _requirement("second", 0)),
            )

        candidate = PlanningCandidate(candidate_id="poi-1")
        with self.assertRaises(ValidationError):
            PlanningProblem(
                window=window,
                requirements=(first,),
                candidates=(candidate, candidate),
            )

    def test_contracts_are_frozen_and_forbid_extra_fields(self):
        measurement = MeasuredInt()
        with self.assertRaises(ValidationError):
            measurement.value = 10
        with self.assertRaises(ValidationError):
            PlanningCandidate(candidate_id="poi-1", secret="not-allowed")


if __name__ == "__main__":
    unittest.main()
