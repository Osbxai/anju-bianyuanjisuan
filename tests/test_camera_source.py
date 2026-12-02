import sys
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from device_agent.vision.camera_source import frames


class CameraTests(unittest.TestCase):
    def capture(self, opened=True, reads=()):
        cap = Mock()
        cap.isOpened.return_value = opened
        cap.read.side_effect = reads
        module = SimpleNamespace(VideoCapture=Mock(return_value=cap), CAP_V4L2=200)
        return cap, module

    def test_open_failure_releases(self):
        cap, module = self.capture(False)
        with patch.dict(sys.modules, {"cv2": module}):
            with self.assertRaises(RuntimeError):
                list(frames(0))
        cap.release.assert_called_once()

    def test_camera_read_failure_not_eof(self):
        cap, module = self.capture(reads=[(False, None)])
        with patch.dict(sys.modules, {"cv2": module}):
            with self.assertRaises(RuntimeError):
                list(frames(0))
        cap.release.assert_called_once()

    def test_video_eof_and_real_frame_dimensions(self):
        frame = SimpleNamespace(shape=(480, 640, 3))
        cap, module = self.capture(reads=[(True, frame), (False, None)])
        with patch.dict(sys.modules, {"cv2": module}):
            result = list(frames("test.avi"))
        self.assertEqual(result[0][1]["width"], 640)
        self.assertFalse(result[0][1]["raw_frame_saved"])
        cap.release.assert_called_once()

    def test_early_close_releases(self):
        cap, module = self.capture(reads=[(True, SimpleNamespace(shape=(10, 20, 3)))])
        with patch.dict(sys.modules, {"cv2": module}):
            source = frames(0)
            next(source)
            source.close()
        cap.release.assert_called_once()
