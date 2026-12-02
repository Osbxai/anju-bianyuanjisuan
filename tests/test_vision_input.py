import unittest

from device_agent.vision.vision_input import infer_vision, posture


def pose(horizontal=False):
    points = [[10.0, 10.0, 0.9] for _ in range(17)]
    for i in (11, 12):
        points[i] = [100.0, 10.0, 0.9] if horizontal else [10.0, 100.0, 0.9]
    return points


class VisionTests(unittest.TestCase):
    def test_keypoint_geometry(self):
        self.assertEqual(posture(pose()), "upright")
        self.assertEqual(posture(pose(True)), "horizontal")

    def test_occluded_and_nan_are_unknown(self):
        for value in (0.0, float("nan")):
            points = pose()
            points[5][2] = value
            self.assertEqual(posture(points), "unknown")
        self.assertEqual(posture([]), "unknown")

    def test_horizontal_requires_temporal_evidence(self):
        for count, topic in ((1, "observation_fault"), (3, "fall")):
            result = infer_vision(
                {
                    "quality": "valid",
                    "vision": {"posture": "horizontal", "consecutive_horizontal": count},
                }
            )
            self.assertEqual(result["topic"], topic)
            self.assertIsNone(result["probability"])

    def test_no_person_cannot_mean_normal(self):
        result = infer_vision({"quality": "unknown", "vision": {"posture": "unknown"}})
        self.assertEqual(result["level"], "unknown")

    def test_missing_model_fails_before_loading_dependencies(self):
        from device_agent.vision.vision_input import VisionSource

        with self.assertRaises(ValueError):
            VisionSource(0, "/nonexistent/pose.pt")

    def test_source_calls_model_and_closes_on_failure(self):
        import io
        import sys
        import tempfile
        from contextlib import redirect_stdout
        from pathlib import Path
        from types import SimpleNamespace
        from unittest.mock import Mock, patch

        from device_agent.vision.vision_input import VisionSource

        data = Mock()
        data.cpu.return_value.tolist.return_value = [pose(True)]
        model = Mock(task="pose")

        def predict(*args, **kwargs):
            print("model diagnostic")
            return [SimpleNamespace(keypoints=SimpleNamespace(data=data))]

        model.predict.side_effect = predict

        def stream():
            yield object(), {"frame_index": 0}
            raise RuntimeError("capture lost")

        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "pose.pt"
            path.write_bytes(b"fixture only, not an actual model")
            with (
                patch.dict(
                    sys.modules, {"ultralytics": SimpleNamespace(YOLO=Mock(return_value=model))}
                ),
                patch("device_agent.vision.vision_input.frames", return_value=stream()),
            ):
                source = VisionSource(0, path)
                output = io.StringIO()
                with redirect_stdout(output):
                    first = source.next()
                self.assertEqual(output.getvalue(), "")
                self.assertEqual(first["vision"]["posture"], "horizontal")
                model.predict.assert_called_once()
                self.assertEqual(source.next()["quality"], "camera_or_model_failure")
                self.assertTrue(source.next()["end_of_stream"])

    def test_multi_person_posture_tracker(self):
        from device_agent.vision.vision_input import MultiPersonPostureTracker

        tracker = MultiPersonPostureTracker(timeout_seconds=3.0)
        upright_person = pose(False)
        horizontal_person = [[p[0] + 200, p[1], p[2]] for p in pose(True)]
        for expected_count in (1, 2, 3):
            state, count = tracker.update(
                [upright_person, horizontal_person], now=float(expected_count)
            )
            self.assertEqual(state, "horizontal")
            self.assertEqual(count, expected_count)
        state, count = tracker.update([upright_person, horizontal_person], now=10.0)
        self.assertEqual((state, count), ("horizontal", 1))

    def test_distant_people_never_share_horizontal_evidence(self):
        from device_agent.vision.vision_input import MultiPersonPostureTracker

        tracker = MultiPersonPostureTracker(timeout_seconds=3)
        for index, offset in enumerate((0, 2000, 4000)):
            person = [[p[0] + offset, p[1], p[2]] for p in pose(True)]
            self.assertEqual(tracker.update([person], now=index), ("horizontal", 1))

    def test_tracker_handles_detection_order_change(self):
        from device_agent.vision.vision_input import MultiPersonPostureTracker

        tracker = MultiPersonPostureTracker(timeout_seconds=3)
        a = pose(True)
        b = [[p[0] + 1000, p[1], p[2]] for p in pose(False)]
        self.assertEqual(tracker.update([a, b], now=0), ("horizontal", 1))
        self.assertEqual(tracker.update([b, a], now=1), ("horizontal", 2))
