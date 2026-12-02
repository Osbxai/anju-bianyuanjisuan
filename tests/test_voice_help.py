import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock

from device_agent.voice_help import is_explicit_help
from edge_runtime import EdgeRuntime
from mqtt_dashboard import Monitor
from mqtt_workflow import MqttWorkflow


class VoiceHelpTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name) / "state.sqlite"
        self.store = EdgeRuntime(self.path)
        self.addCleanup(lambda: self.store.close())
        self.kb = Path(__file__).resolve().parents[1] / "knowledge/care_protocols.json"
        self.flow = MqttWorkflow(self.store, self.kb)
        self.nodes = {
            "virtual": {
                "online": True,
                "seen_at": 100,
                "tools": [
                    "start_alarm",
                    "notify_caregiver",
                    "followup_note",
                    "record_incident",
                    "local_fallback",
                ],
            }
        }
        self.request = {"event_id": "voice-1", "observed_at": 100, "transcript": "救命"}

    def test_negative_and_hypothetical_speech_cannot_trigger_alert(self):
        for text in [
            "我没有摔倒，不需要帮助，不用报警",
            "我不痛",
            "测试一下救命这个词",
            "如果我摔倒了怎么办",
            "no need to help",
            None,
            {},
            "救命" * 101,
        ]:
            self.assertFalse(is_explicit_help(text), text)
        for text in [
            "救命",
            "我摔倒了",
            "需要帮助",
            "我不舒服",
            "我没有力气了救命",
            "我没摔倒，但是现在需要帮助",
        ]:
            self.assertTrue(is_explicit_help(text), text)

    def test_panel_only_publishes_acknowledged_request_not_fabricated_events(self):
        client = Mock()
        client.is_connected.return_value = True
        client.publish.return_value.is_published.return_value = False
        monitor = Monitor(client)
        with self.assertRaises(RuntimeError):
            monitor.trigger_voice_help("救命")
        client.publish.return_value.is_published.return_value = True
        self.assertTrue(monitor.trigger_voice_help("救命").startswith("voice-"))
        self.assertEqual(
            [c.args[0] for c in client.publish.call_args_list], ["care/help", "care/help"]
        )
        self.assertEqual(monitor.waiting, {})
        with self.assertRaises(ValueError):
            monitor.trigger_voice_help("不用报警")

    def test_real_workflow_accepts_feedback_and_deduplicates_request(self):
        self.assertTrue(self.flow.request_help(self.request, self.nodes, 100))
        count = len(self.store.pending())
        self.assertFalse(self.flow.request_help(self.request, self.nodes, 101))
        self.assertEqual(len(self.store.pending()), count)
        self.flow.feedback({"event_id": "voice-1", "response": "safe"}, self.nodes, 101)
        self.assertEqual(
            self.store.db.execute("SELECT status FROM workflows").fetchone()[0],
            "acknowledged_followup",
        )

    def test_timeout_survives_restart(self):
        self.flow.request_help(self.request, self.nodes, 100)
        self.store.close()
        self.store = EdgeRuntime(self.path)
        self.flow = MqttWorkflow(self.store, self.kb)
        self.nodes["virtual"]["seen_at"] = 121
        self.flow.tick(self.nodes, 121)
        self.assertEqual(
            self.store.db.execute("SELECT status FROM workflows").fetchone()[0], "escalate"
        )

    def test_invalid_and_stale_requests_never_create_workflow(self):
        for data in [
            {**self.request, "transcript": "没有摔倒"},
            {**self.request, "observed_at": 90},
        ]:
            with self.assertRaises(ValueError):
                self.flow.request_help(data, self.nodes, 100)
        self.assertEqual(self.store.db.execute("SELECT COUNT(*) FROM workflows").fetchone()[0], 0)
