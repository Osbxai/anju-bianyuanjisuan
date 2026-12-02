import unittest

from device_agent.device_service import ServiceError
from device_agent.frames import FrameStore


class FramesTest(unittest.TestCase):
    def test_session_limit_reads_expiry_and_clear(self):
        now = [0]
        frames = FrameStore(lambda: now[0])
        jpeg = b"\xff\xd8\xff" + b"test"
        for i in range(21):
            frames.add("one", "image/jpeg", jpeg + bytes([i]))
        self.assertEqual(len(frames.frames["one"]), 20)
        self.assertEqual([f[3][-1] for f in frames.latest("one", 3)], [18, 19, 20])
        self.assertEqual(frames.latest("two", 1), [])
        with self.assertRaises(ServiceError):
            frames.latest("one", 4)
        now[0] = 900
        self.assertEqual(frames.latest("one", 1), [])
        frames.add("two", "image/jpeg", jpeg)
        frames.clear("two")
        self.assertEqual(frames.frames, {})
