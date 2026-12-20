import json
import unittest
from copy import deepcopy
from unittest.mock import Mock

from app.agents.repair_canary_probe import (
    build_controlled_omission,
    project_natural_diagnostics,
    project_validation_report,
    run_controlled_repair_canary,
)
from app.agents.planner_repair import REPAIR_POLICY_VERSION
from app.agents.run_state import (
    AgentRunState,
    GroundingArtifacts,
    IntentArtifacts,
    PlanningContextArtifacts,
    PreparedPlanningInput,
    RepairArtifacts,
    ValidationArtifacts,
)
from app.domain.grounding_evidence import GroundingPlaceReceipt
from app.domain.planning_problem import (
    CoordinateSource,
    PlanningLocation,
)


def _plan():
    return {
        "plan_id": "private-plan",
        "timeline": [
            {
                "activity_type": "play",
                "title": "private cinema",
                "venue_id": "private-venue-id",
            },
            {"activity_type": "transport", "title": "private route"},
            {
                "activity_type": "eat",
                "title": "private restaurant",
                "venue_id": "private-restaurant-id",
            },
        ],
    }


def _state():
    request = {"execution_mode": "agent", "message": "private request"}
    state = AgentRunState.create(run_id="natural-run", request=request)
    state.status = "success"
    state.prepared_input = PreparedPlanningInput(
        safe_message="private request",
        city="成都",
        district="锦江区",
        date="",
        start_time="15:00",
        duration_hours=5,
        group_type_hint="date",
        group_info_hint={},
        planning_mode="detailed",
        execution_mode="agent",
        home_location=None,
        user_id="private-user",
        location_resolved={},
        time_intent={},
    )
    state.intent_artifacts = IntentArtifacts(
        parsed_intent={
            "hard_trip_items": [
                {"kind": "venue", "keyword": "电影院"},
                {"kind": "restaurant", "keyword": ""},
            ]
        },
        scenario={},
        memory_context={},
    )
    state.planning_context = PlanningContextArtifacts(
        venue_results="private venue evidence",
        restaurant_results="private restaurant evidence",
        weather_response="private weather",
        availability_info={},
        poi_candidates={"venues": [], "restaurants": []},
        fast_candidate_quality={},
    )
    state.grounding = GroundingArtifacts(
        plan=_plan(),
        strategy="agent_real_poi",
        provider_receipts=(
            GroundingPlaceReceipt(
                candidate_id="amap:private-venue",
                category="venue",
                location=PlanningLocation(
                    longitude=104.06,
                    latitude=30.57,
                    source=CoordinateSource.PROVIDER_FACT,
                ),
            ),
        ),
    )
    state.validation = ValidationArtifacts(
        quality_report={
            "passed": True,
            "issues": [
                {
                    "severity": "warning",
                    "category": "structure",
                    "message": "private issue message",
                }
            ],
        },
        llm_quality_report={"enabled": False},
    )
    return state


class RepairCanaryProbeTests(unittest.TestCase):
    def test_natural_diagnostics_separate_timeline_grounding_and_validator(self):
        result = project_natural_diagnostics(_state())
        serialized = json.dumps(result, ensure_ascii=False)

        self.assertEqual(
            result["timeline_category_counts"],
            {"restaurant": 1, "venue": 1},
        )
        self.assertEqual(
            result["grounded_receipt_category_counts"],
            {"venue": 1},
        )
        self.assertEqual(
            result["validation"],
            {
                "available": True,
                "passed": True,
                "issue_count": 1,
                "severity_counts": {"warning": 1},
                "category_counts": {"structure": 1},
                "hard_requirement_error_count": 0,
            },
        )
        for secret in (
            "private-plan",
            "private cinema",
            "private restaurant",
            "private-venue",
            "private issue message",
        ):
            self.assertNotIn(secret, serialized)

    def test_validation_projection_collapses_unknown_labels(self):
        result = project_validation_report(
            {
                "passed": False,
                "issues": [
                    {
                        "severity": "error",
                        "category": "hard_requirement",
                        "message": "private hard error",
                    },
                    {
                        "severity": "private-severity",
                        "category": "private-category",
                    },
                ],
            }
        )

        self.assertEqual(result["severity_counts"], {"error": 1, "other": 1})
        self.assertEqual(
            result["category_counts"],
            {"hard_requirement": 1, "other": 1},
        )
        self.assertEqual(result["hard_requirement_error_count"], 1)

    def test_controlled_omission_is_a_copy_and_prefers_restaurant(self):
        original = _plan()
        snapshot = deepcopy(original)

        omission = build_controlled_omission(
            original,
            {
                "hard_trip_items": [
                    {"kind": "venue", "keyword": "电影院"},
                    {"kind": "restaurant", "keyword": ""},
                ]
            },
        )

        self.assertIsNotNone(omission)
        self.assertEqual(omission.target_category, "restaurant")
        self.assertEqual(omission.removed_node_count, 1)
        self.assertEqual(original, snapshot)
        self.assertEqual(
            [item["activity_type"] for item in omission.plan["timeline"]],
            ["play", "transport"],
        )

    def test_controlled_canary_requires_validator_precondition(self):
        state = _state()
        planner = Mock()
        planner._validate_plan_rules.return_value = {
            "passed": True,
            "issues": [],
        }

        result = run_controlled_repair_canary(
            planner,
            state,
            state.request_snapshot,
            repair_enabled=True,
            total_deadline_seconds=240.0,
        )

        self.assertEqual(result["status"], "skipped")
        self.assertEqual(
            result["reason_code"],
            "HARD_REQUIREMENT_PRECONDITION_NOT_DETECTED",
        )
        planner._run_repair_node.assert_not_called()

    def test_controlled_canary_fail_closes_precondition_exception(self):
        state = _state()
        planner = Mock()
        planner._validate_plan_rules.side_effect = RuntimeError(
            "private validation failure"
        )

        result = run_controlled_repair_canary(
            planner,
            state,
            state.request_snapshot,
            repair_enabled=True,
            total_deadline_seconds=240.0,
        )
        serialized = json.dumps(result, ensure_ascii=False)

        self.assertEqual(result["status"], "failed")
        self.assertEqual(
            result["reason_code"],
            "CONTROLLED_PRECONDITION_VALIDATION_FAILED",
        )
        self.assertNotIn("private validation failure", serialized)
        planner._run_repair_node.assert_not_called()

    def test_controlled_canary_runs_isolated_repair_without_mutating_natural(self):
        state = _state()
        natural_snapshot = deepcopy(state.grounding.plan)
        planner = Mock()
        planner._validate_plan_rules.return_value = {
            "passed": False,
            "issues": [
                {"severity": "error", "category": "hard_requirement"}
            ],
        }

        def repair_side_effect(*args, **kwargs):
            run_state = kwargs["run_state"]
            run_state.mark_node_started("repair")
            artifacts = RepairArtifacts(
                status="accepted",
                policy_version=REPAIR_POLICY_VERSION,
                reason_code="REPAIR_ACCEPTED",
                attempt_count=1,
                repairable_issue_count=1,
                before_error_count=1,
                after_error_count=0,
                remaining_repairable_issue_count=0,
            )
            run_state.repair = artifacts
            run_state.mark_node_completed("repair")
            return artifacts

        planner._run_repair_node.side_effect = repair_side_effect

        result = run_controlled_repair_canary(
            planner,
            state,
            state.request_snapshot,
            repair_enabled=True,
            total_deadline_seconds=240.0,
        )

        self.assertEqual(result["status"], "completed")
        self.assertEqual(result["scenario"], "controlled_missing_hard_requirement")
        self.assertEqual(result["target_category"], "restaurant")
        self.assertEqual(result["repair"]["status"], "accepted")
        self.assertEqual(result["repair"]["attempt_count"], 1)
        self.assertTrue(result["natural_plan_unchanged"])
        self.assertEqual(state.grounding.plan, natural_snapshot)
        controlled_plan = planner._run_repair_node.call_args.args[3]
        self.assertNotIn(
            "eat",
            [item.get("activity_type") for item in controlled_plan["timeline"]],
        )

    def test_controlled_canary_does_not_bypass_disabled_setting(self):
        state = _state()
        planner = Mock()

        result = run_controlled_repair_canary(
            planner,
            state,
            state.request_snapshot,
            repair_enabled=False,
            total_deadline_seconds=240.0,
        )

        self.assertEqual(result["reason_code"], "REPAIR_CANARY_DISABLED")
        planner._validate_plan_rules.assert_not_called()
        planner._run_repair_node.assert_not_called()


if __name__ == "__main__":
    unittest.main()
