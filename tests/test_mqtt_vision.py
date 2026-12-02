import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from edge_runtime import EdgeRuntime
from mqtt_vision import run_source


class VisionPublisherTests(unittest.TestCase):
    def test_real_source_records_unique_session_ids_and_closes(self):
        with tempfile.TemporaryDirectory() as temp:
            store = EdgeRuntime(Path(temp) / "db.sqlite")
            source = Mock()
            source.next.side_effect = [
                {"event_id": "vision-1", "input_source": "local pose inference"},
                {"event_id": "vision-2", "input_source": "local pose inference"},
                {"end_of_stream": True},
            ]
            with patch("mqtt_vision.flush"):
                self.assertEqual(run_source(source, store, Mock(), "bedroom", 0, "session1"), 2)
            rows = store.pending()
            self.assertEqual(len(rows), 2)
            self.assertIn("session1-1", rows[0][2])
            source.iterator.close.assert_called_once()
            store.close()

    def test_source_failure_not_replaced_with_replay(self):
        with tempfile.TemporaryDirectory() as temp:
            store = EdgeRuntime(Path(temp) / "db.sqlite")
            source = Mock()
            source.next.side_effect = RuntimeError("camera failed")
            with self.assertRaises(RuntimeError):
                run_source(source, store, Mock(), "bedroom", 0)
            self.assertEqual(store.pending(), [])
            source.iterator.close.assert_called_once()
            store.close()
