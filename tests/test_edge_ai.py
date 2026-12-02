import sys
import unittest
from pathlib import Path

PROJECT_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_DIR))

from edge_ai import EdgeRiskModel  # noqa: E402


class EdgeRiskModelTest(unittest.TestCase):
    def setUp(self) -> None:
        self.model = EdgeRiskModel.train()

    def test_normal_event_is_low_risk(self) -> None:
        probability, level = self.model.predict(
            {
                "fall_confidence": 0.02,
                "still_seconds": 0,
                "smoke_confidence": 0.01,
                "response_seconds": 0,
                "night": False,
                "motion_level": 0.75,
            }
        )
        self.assertLess(probability, self.model.medium_threshold)
        self.assertEqual(level, "low")

    def test_fall_event_is_high_risk(self) -> None:
        probability, level = self.model.predict(
            {
                "fall_confidence": 0.96,
                "still_seconds": 48,
                "smoke_confidence": 0.02,
                "response_seconds": 22,
                "night": True,
                "motion_level": 0.04,
            }
        )
        self.assertGreaterEqual(probability, self.model.high_threshold)
        self.assertEqual(level, "high")

    def test_smoke_event_is_high_risk(self) -> None:
        probability, level = self.model.predict(
            {
                "fall_confidence": 0.08,
                "still_seconds": 12,
                "smoke_confidence": 0.94,
                "response_seconds": 0,
                "night": False,
                "motion_level": 0.35,
            }
        )
        self.assertGreaterEqual(probability, self.model.high_threshold)
        self.assertEqual(level, "high")


if __name__ == "__main__":
    unittest.main()
