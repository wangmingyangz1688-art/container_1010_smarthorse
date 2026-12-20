import unittest

from app.services.scenario_detector import ScenarioDetector


class ScenarioDetectorTests(unittest.TestCase):
    def test_negative_couple_constraint_does_not_select_couple_scenario(self):
        result = ScenarioDetector().detect(
            "想安静看展，慢慢散散心",
            {
                "mood": "情绪疗愈",
                "constraints": ["避开情侣约会场景"],
                "special_requests": ["需要安静疗愈路线"],
            },
            "nearby_quick",
        )

        self.assertEqual(result["primary"], "solo_healing")
        self.assertIn("情侣约会", result["avoid"])


if __name__ == "__main__":
    unittest.main()
