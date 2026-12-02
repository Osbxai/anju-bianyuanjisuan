import sys
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from browser_vision import BrowserVision


class BrowserWarmupTests(unittest.TestCase):
    def test_prepare_is_cached_and_never_advances_observation_evidence(self):
        vision = BrowserVision()
        vision.model = Mock()
        numpy = SimpleNamespace(zeros=Mock(return_value="blank-warmup"), uint8="uint8")
        with patch.dict(sys.modules, {"numpy": numpy}):
            self.assertTrue(vision.prepare()["ready"])
            self.assertFalse(vision.prepare()["observationPublished"])
        vision.model.predict.assert_called_once_with("blank-warmup", device="cpu", verbose=False)
        self.assertEqual(vision.tracker.tracks, [])
        self.assertEqual(vision.last, 0)
        self.assertEqual(vision.horizontal, 0)
