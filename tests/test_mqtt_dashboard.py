import json
import unittest
from unittest.mock import Mock

from mqtt_dashboard import Monitor


class MonitorTests(unittest.TestCase):
    def setUp(self):
        self.client = Mock()
        self.monitor = Monitor(self.client)

    def test_no_generated_events(self):
        self.assertEqual(self.monitor.snapshot()["events"], [])
        self.assertEqual(self.monitor.snapshot()["waiting"], [])

    def test_feedback_requires_active_incident(self):
        with self.assertRaises(ValueError):
            self.monitor.feedback({"event_id": "missing", "response": "safe"})
        self.client.publish.assert_not_called()

    def test_resolution_removes_feedback(self):
        self.monitor.receive(
            "care/events",
            json.dumps({"event_id": "x", "transition": "await_response", "deadline": 9999999999}),
        )
        self.assertEqual(len(self.monitor.snapshot()["waiting"]), 1)
        self.monitor.receive("care/events", json.dumps({"event_id": "x", "transition": "resolved"}))
        self.assertEqual(self.monitor.snapshot()["waiting"], [])

    def test_feedback_is_published_not_fabricated_as_accepted(self):
        self.monitor.receive(
            "care/events",
            json.dumps({"event_id": "x", "transition": "await_response", "deadline": 9999999999}),
        )
        self.monitor.feedback({"event_id": "x", "response": "help"})
        self.assertEqual(self.client.publish.call_args.args[0], "care/feedback")
        self.assertEqual(len(self.monitor.snapshot()["waiting"]), 1)

    def test_bounded_evidence_buffer(self):
        for i in range(400):
            self.monitor.receive("care/events", json.dumps({"index": i}))
        self.assertEqual(len(self.monitor.snapshot()["events"]), 300)

    def test_replay_requires_broker(self):
        self.client.is_connected.return_value = False
        with self.assertRaises(ValueError):
            self.monitor.start_replay()

    def test_replay_cannot_start_twice(self):
        self.monitor.replay_status = "running"
        with self.assertRaises(ValueError):
            self.monitor.start_replay()
