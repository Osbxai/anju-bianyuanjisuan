import unittest

from observation_validation import validate_observation


class ObservationTests(unittest.TestCase):
    def setUp(self):
        self.sample = dict(
            fall_confidence=0.2,
            smoke_confidence=0.1,
            motion_level=0.5,
            still_seconds=0,
            response_seconds=0,
            night=False,
        )

    def test_valid(self):
        self.assertEqual(validate_observation(self.sample), self.sample)

    def test_missing(self):
        for key in self.sample:
            sample = self.sample.copy()
            del sample[key]
            with self.assertRaises(ValueError):
                validate_observation(sample)

    def test_invalid_numeric(self):
        for value in (float("nan"), float("inf"), -1, 1.1, True, "0.5"):
            with self.assertRaises(ValueError):
                validate_observation({**self.sample, "fall_confidence": value})

    def test_camera_failure_not_safe(self):
        for quality in ("unknown", "camera_failure", "occluded"):
            with self.assertRaises(ValueError):
                validate_observation({**self.sample, "quality": quality})
