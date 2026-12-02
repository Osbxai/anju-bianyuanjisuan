import tempfile
import unittest
from pathlib import Path

from edge_runtime import EdgeRuntime
from mqtt_workflow import MqttWorkflow

KB = Path(__file__).resolve().parents[1] / "knowledge/care_protocols.json"


class WorkflowIntegrationTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = Path(self.tmp.name) / "state.sqlite"
        self.store = EdgeRuntime(self.path)
        self.flow = MqttWorkflow(self.store, KB, response_timeout=20, command_timeout=10)
        self.nodes = {
            "device": {
                "online": True,
                "seen_at": 100,
                "tools": [
                    "turn_on_light",
                    "speak",
                    "record_incident",
                    "notify_caregiver",
                    "followup_note",
                    "start_alarm",
                    "local_fallback",
                ],
            }
        }
        self.event = {"event_id": "incident", "room": "bedroom", "transition": "opened"}
        self.inference = {"topic": "fall", "level": "medium"}
        self.flow.update(
            {"event_id": "frame1", "room": "bedroom"}, self.inference, self.event, self.nodes, 100
        )

    def tearDown(self):
        self.store.close()
        self.tmp.cleanup()

    def status(self):
        return self.store.db.execute("SELECT status FROM workflows").fetchone()[0]

    def test_safe_feedback_retains_persistent_risk(self):
        self.flow.feedback({"event_id": "incident", "response": "safe"}, self.nodes, 101)
        self.assertEqual(self.status(), "persistent_risk")
        before = len(self.store.pending())
        with self.assertRaises(ValueError):
            self.flow.feedback({"event_id": "incident", "response": "safe"}, self.nodes, 102)
        self.assertEqual(len(self.store.pending()), before)

    def test_help_escalates(self):
        self.flow.feedback({"event_id": "incident", "response": "help"}, self.nodes, 101)
        self.assertEqual(self.status(), "explicit_help")

    def test_deadline_survives_restart(self):
        self.store.close()
        self.store = EdgeRuntime(self.path)
        self.flow = MqttWorkflow(self.store, KB)
        self.nodes["device"]["seen_at"] = 120
        self.flow.tick(self.nodes, 121)
        self.assertEqual(self.status(), "escalate")

    def test_expired_and_wrong_event_feedback_rejected(self):
        for event_id, now in [("wrong", 101), ("incident", 121)]:
            with self.assertRaises(ValueError):
                self.flow.feedback({"event_id": event_id, "response": "safe"}, self.nodes, now)

    def test_resolved_event_cancels_response_deadline(self):
        self.flow.update(
            {"event_id": "frame2", "room": "bedroom"},
            {"topic": "normal", "level": "low"},
            {**self.event, "transition": "resolved"},
            self.nodes,
            102,
        )
        self.flow.tick(self.nodes, 121)
        self.assertEqual(self.status(), "resolved")

    def test_failure_recovers_only_once(self):
        command = self.store.db.execute(
            "SELECT id,event_id,tool FROM commands WHERE tool='turn_on_light'"
        ).fetchone()
        receipt = dict(zip(("command_id", "event_id", "tool"), command), status="failed")
        self.flow.receipt(receipt, self.nodes, 101)
        count = self.store.db.execute("SELECT COUNT(*) FROM commands").fetchone()[0]
        self.flow.receipt(receipt, self.nodes, 102)
        self.assertEqual(
            count, self.store.db.execute("SELECT COUNT(*) FROM commands").fetchone()[0]
        )
        self.assertGreater(
            self.store.db.execute("SELECT COUNT(*) FROM commands WHERE recovery=1").fetchone()[0], 0
        )

    def test_timeout_records_failure(self):
        self.flow.tick(self.nodes, 111)
        self.assertEqual(
            self.store.db.execute(
                "SELECT COUNT(*) FROM commands WHERE status='timeout'"
            ).fetchone()[0],
            2,
        )
