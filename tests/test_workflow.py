import json
import unittest
from pathlib import Path

from workflow_engine import make_plan, recovery_plan


class WorkflowTests(unittest.TestCase):
    def setUp(self):
        self.kb = json.loads(
            (Path(__file__).resolve().parents[1] / "knowledge/care_protocols.json").read_text(
                encoding="utf-8"
            )
        )
        self.obs = {"event_id": "x", "fixture": "irrelevant"}

    def test_safe_requires_low_risk(self):
        for risk, expected in [("high", "persistent_risk"), ("low", "acknowledged_followup")]:
            result = make_plan(self.obs, {"topic": "fall", "level": risk}, self.kb, "safe")
            self.assertEqual(result["branch"], expected)

    def test_knowledge_controls_actions(self):
        self.kb["action_policies"]["persistent_risk"] = ["local_fallback"]
        result = make_plan(self.obs, {"topic": "fall", "level": "high"}, self.kb, "safe")
        self.assertEqual(result["actions"][0]["tool"], "local_fallback")

    def test_invalid_action_rejected(self):
        self.kb["action_policies"]["persistent_risk"] = ["open_window"]
        with self.assertRaises(ValueError):
            make_plan(self.obs, {"topic": "fall", "level": "high"}, self.kb, "safe")

    def test_failure_replans(self):
        result = recovery_plan(
            {"status": "failed", "tool": "notify_caregiver", "event_id": "x"}, self.kb
        )
        self.assertEqual([a["tool"] for a in result["actions"]], ["start_alarm", "local_fallback"])

    def test_unavailable_input_never_archived_as_normal(self):
        result = make_plan(
            self.obs, {"topic": "observation_fault", "level": "unknown"}, self.kb, "pending"
        )
        self.assertEqual(result["branch"], "observation_unavailable")
        self.assertEqual(
            [a["tool"] for a in result["actions"]], ["record_incident", "local_fallback"]
        )

    def test_unknown_topic_rejected(self):
        with self.assertRaises(ValueError):
            make_plan(self.obs, {"topic": "missing", "level": "high"}, self.kb, "pending")

    def test_response_channel_missing_is_not_no_response(self):
        result = make_plan(self.obs, {"topic": "fall", "level": "medium"}, self.kb, "unavailable")
        self.assertEqual(result["branch"], "response_unavailable")
        self.assertNotIn("start_alarm", [a["tool"] for a in result["actions"]])
