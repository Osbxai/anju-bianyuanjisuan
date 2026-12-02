import contextlib
import io
import json
import tempfile
import unittest
from pathlib import Path

from device_agent.event_log import EventLog


class EventLogTests(unittest.TestCase):
    def test_bounds_redaction_rotation_and_failure_isolation(self):
        with tempfile.TemporaryDirectory() as temp, contextlib.redirect_stdout(io.StringIO()):
            logger = EventLog(temp, max_bytes=100)
            logger.write("Test", "first", detail={"apiKey": "hidden"})
            first = next(Path(temp).glob("*.log")).read_text(encoding="utf-8")
            self.assertNotIn("hidden", first)
            logger.write("Test", "second")
            self.assertTrue(list(Path(temp).glob("*.log.1")))
            logger.write("Test", "大" * 10000)
            line = next(Path(temp).glob("*.log")).read_bytes()
            self.assertLessEqual(len(line), 8192)
            self.assertTrue(json.loads(line)["truncated"])
            blocked = Path(temp) / "file"
            blocked.write_text("x", encoding="utf-8")
            broken = EventLog(blocked)
            broken.write("Test", "file write must not stop gateway")
            self.assertEqual(broken.failures, 1)

    def test_failure_and_drop_thresholds_are_fatal_and_io_wait_is_bounded(self):
        import threading
        import time

        with tempfile.TemporaryDirectory() as temp, contextlib.redirect_stdout(io.StringIO()):
            blocked = Path(temp) / "file"
            blocked.write_text("not a directory", encoding="utf-8")
            logger = EventLog(blocked)
            fatal = []
            logger.on_fatal = lambda: fatal.append(True)
            for index in range(20):
                logger.write("Test", "failed " + str(index))
            self.assertEqual(logger.failures, 20)
            self.assertTrue(logger.fatal.is_set())
            self.assertEqual(fatal, [True])
            logger.close()
            entered = threading.Event()
            release = threading.Event()
            logger = EventLog(Path(temp) / "slow", io_timeout=0.02, capacity=1)

            def stalled(*args):
                entered.set()
                release.wait(3)

            logger._append = stalled
            started = time.monotonic()
            logger.write("Test", "stalled")
            self.assertTrue(entered.wait(1))
            self.assertLess(time.monotonic() - started, 0.2)
            logger.write("Test", "queued")
            for index in range(100):
                logger.write("Test", "drop " + str(index))
            self.assertEqual(logger.dropped, 100)
            self.assertTrue(logger.fatal.is_set())
            release.set()
            self.assertTrue(logger.close())
