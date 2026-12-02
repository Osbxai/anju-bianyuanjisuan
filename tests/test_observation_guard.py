import tempfile
import unittest
from pathlib import Path

from edge_runtime import EdgeRuntime
from observation_guard import ObservationGuard


class FreshnessTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.path = Path(self.temp.name) / "state.sqlite"
        self.store = EdgeRuntime(self.path)
        self.guard = ObservationGuard(self.store)

    def tearDown(self):
        self.store.close()
        self.temp.cleanup()

    def obs(self, key="a", timestamp=100):
        return {"event_id": key, "room": "bedroom", "observed_at": timestamp}

    def test_stale_future_missing_and_nonfinite_are_history_only(self):
        for value in (1, 103, None, float("nan"), float("inf"), True):
            self.assertFalse(self.guard.accept(self.obs(timestamp=value), 100))
        self.assertEqual(self.store.db.execute("SELECT COUNT(*) FROM streams").fetchone()[0], 0)
        self.assertTrue(all(row[1] == "care/history" for row in self.store.pending()))

    def test_duplicate_and_out_of_order_do_not_refresh_watchdog(self):
        self.assertTrue(self.guard.accept(self.obs(), 100))
        self.assertFalse(self.guard.accept(self.obs(), 104))
        self.assertFalse(self.guard.accept(self.obs("b", 99), 104))
        self.assertEqual(len(self.guard.expired(105)), 1)
        self.assertEqual(self.guard.expired(106), [])

    def test_restart_keeps_watchdog_deadline(self):
        self.guard.accept(self.obs(), 100)
        self.store.close()
        self.store = EdgeRuntime(self.path)
        self.guard = ObservationGuard(self.store)
        self.assertEqual(len(self.guard.expired(106)), 1)

    def test_fresh_input_rearms_watchdog(self):
        self.guard.accept(self.obs(), 100)
        self.guard.expired(106)
        self.assertTrue(self.guard.accept(self.obs("b", 107), 107))
        self.assertEqual(self.guard.expired(110), [])
        self.assertEqual(len(self.guard.expired(112)), 1)

    def test_invalid_room_rejected(self):
        with self.assertRaises(ValueError):
            self.guard.accept({**self.obs(), "room": []}, 100)
