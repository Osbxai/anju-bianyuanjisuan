import tempfile
import unittest
from pathlib import Path

from edge_runtime import EdgeRuntime


class RuntimeTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = Path(self.tmp.name) / "state.sqlite"
        self.runtime = EdgeRuntime(self.path)

    def tearDown(self):
        self.runtime.close()
        self.tmp.cleanup()

    def observe(self, key, topic, now):
        return self.runtime.observe(
            {"event_id": key, "room": "bedroom"}, {"topic": topic, "level": "medium"}, now
        )

    def test_continuous_abnormality_opens_only_once(self):
        self.assertIsNone(self.observe("a", "fall", 0))
        opened = self.observe("b", "fall", 1)
        self.assertEqual(opened["transition"], "opened")
        self.assertIsNone(self.observe("c", "fall", 2))
        self.assertIsNone(self.observe("b", "fall", 3))
        self.assertEqual(len(self.runtime.pending()), 1)

    def test_transient_normal_does_not_resolve(self):
        self.observe("a", "fall", 0)
        opened = self.observe("b", "fall", 1)
        self.assertIsNone(self.observe("c", "normal", 2))
        self.assertIsNone(self.observe("d", "fall", 3))
        self.assertIsNone(self.observe("e", "normal", 4))
        resolved = self.observe("f", "normal", 6)
        self.assertEqual(resolved["transition"], "resolved")
        self.assertEqual(opened["event_id"], resolved["event_id"])

    def test_observation_loss_is_not_resolution(self):
        self.observe("a", "fall", 0)
        opened = self.observe("b", "fall", 1)
        fault = self.observe("c", "observation_fault", 2)
        self.assertEqual(fault["event_id"], opened["event_id"])
        self.assertEqual(fault["transition"], "observation_fault")
        self.assertIsNone(self.observe("d", "observation_fault", 20))

    def test_restart_retains_incident_and_unsent_messages(self):
        self.observe("a", "smoke", 0)
        pending = self.runtime.pending()
        self.runtime.close()
        self.runtime = EdgeRuntime(self.path)
        self.assertEqual(self.runtime.pending(), pending)
        self.assertIsNone(self.observe("b", "smoke", 1))
        self.runtime.acknowledge(pending[0][0])
        self.assertEqual(self.runtime.pending(), [])

    def test_long_gap_is_not_continuous_confirmation(self):
        self.observe("a", "fall", 0)
        self.assertIsNone(self.observe("b", "fall", 10))
        self.assertEqual(self.observe("c", "fall", 11)["transition"], "opened")

    def test_long_gap_is_not_continuous_clearance(self):
        self.observe("a", "smoke", 0)
        self.observe("b", "normal", 1)
        self.assertIsNone(self.observe("c", "normal", 10))
        self.assertEqual(self.observe("d", "normal", 12)["transition"], "resolved")

    def test_fault_recovery_keeps_active_incident_identity(self):
        opened = self.observe("a", "smoke", 0)
        fault = self.observe("b", "observation_fault", 1)
        restored = self.observe("c", "smoke", 2)
        self.assertEqual(restored["transition"], "observation_restored")
        self.assertEqual(opened["event_id"], fault["event_id"])
        self.assertEqual(opened["event_id"], restored["event_id"])
