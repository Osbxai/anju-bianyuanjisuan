"""Local YOLO pose inference. Posture rules are experimental, not a fall classifier."""

import hashlib
import math
import sys
import time
from contextlib import redirect_stdout
from pathlib import Path

from device_agent.vision.camera_source import frames


def posture(keypoints):
    """Require visible shoulders/hips; unknown is never normal."""
    if len(keypoints) != 17:
        return "unknown"
    selected = [keypoints[i] for i in (5, 6, 11, 12)]
    if any(
        len(p) < 3 or any(not math.isfinite(float(v)) for v in p) or p[2] < 0.5 for p in selected
    ):
        return "unknown"
    sx, sy = [(selected[0][i] + selected[1][i]) / 2 for i in (0, 1)]
    hx, hy = [(selected[2][i] + selected[3][i]) / 2 for i in (0, 1)]
    dx, dy = abs(sx - hx), abs(sy - hy)
    if math.hypot(dx, dy) < 10:
        return "unknown"
    return "horizontal" if dx > dy * 1.5 else "upright"


def _person_center(keypoints):
    """Compute (x, y) center from visible shoulders/hips, or None if unavailable."""
    if len(keypoints) != 17:
        return None
    pts = [
        keypoints[i] for i in (5, 6, 11, 12) if len(keypoints[i]) >= 3 and keypoints[i][2] >= 0.5
    ]
    if not pts:
        pts = [p for p in keypoints if len(p) >= 3 and p[2] >= 0.5]
    if not pts:
        return None
    return (
        sum(float(p[0]) for p in pts) / len(pts),
        sum(float(p[1]) for p in pts) / len(pts),
    )


def _person_scale(keypoints):
    points = [
        p
        for p in keypoints
        if len(p) >= 3 and p[2] >= 0.5 and all(math.isfinite(float(v)) for v in p[:3])
    ]
    if not points:
        return 0.0
    return math.hypot(
        max(p[0] for p in points) - min(p[0] for p in points),
        max(p[1] for p in points) - min(p[1] for p in points),
    )


class MultiPersonPostureTracker:
    """Track per-person consecutive horizontal frames across detections."""

    def __init__(self, timeout_seconds=None, max_match_distance=None):
        self.timeout_seconds = timeout_seconds
        self.max_match_distance = max_match_distance
        self.tracks = []
        self.last_time = None

    def update(self, poses, now=None):
        """Return aggregated (posture_state, consecutive_horizontal) for all detected people."""
        if not poses:
            self.tracks = []
            self.last_time = now
            return "unknown", 0

        expired = (
            self.timeout_seconds is not None
            and self.last_time is not None
            and now is not None
            and (now - self.last_time) >= self.timeout_seconds
        )
        prev_tracks = [] if expired else list(self.tracks)
        used = set()
        new_tracks = []
        states = []

        for person in poses:
            state = posture(person)
            states.append(state)
            center = _person_center(person)
            prev_count = 0
            if center is not None and prev_tracks:
                best_idx, best_dist = None, None
                for idx, (tc, tcount, previous_scale) in enumerate(prev_tracks):
                    if idx in used or tc is None:
                        continue
                    dist = math.hypot(center[0] - tc[0], center[1] - tc[1])
                    # Bound motion relative to body size, in either pixel or
                    # normalized coordinates. Never merge arbitrary distant people.
                    limit = self.max_match_distance
                    if limit is None:
                        limit = 0.75 * max(_person_scale(person), previous_scale)
                    if dist > limit:
                        continue
                    if best_dist is None or dist < best_dist:
                        best_idx, best_dist = idx, dist
                if best_idx is not None:
                    used.add(best_idx)
                    prev_count = prev_tracks[best_idx][1]

            count = prev_count + 1 if state == "horizontal" else 0
            new_tracks.append((center, count, _person_scale(person)))

        self.tracks = new_tracks
        self.last_time = now

        if "horizontal" in states:
            overall = "horizontal"
        elif "upright" in states:
            overall = "upright"
        else:
            overall = "unknown"
        max_horizontal = max(
            (c for s, c in zip(states, (t[1] for t in new_tracks)) if s == "horizontal"), default=0
        )
        return overall, max_horizontal


def infer_vision(observation):
    evidence = observation.get("vision", {})
    state = evidence.get("posture")
    count = evidence.get("consecutive_horizontal", 0)
    if observation.get("quality") != "valid" or state not in ("horizontal", "upright"):
        level, topic = "unknown", "observation_fault"
    elif state == "horizontal" and count >= 3:
        level, topic = "medium", "fall"
    elif state == "horizontal":
        level, topic = "unknown", "observation_fault"
    else:
        level, topic = "low", "normal"
    return {
        "probability": None,
        "level": level,
        "topic": topic,
        "features": evidence,
        "model": "local YOLO pose + experimental temporal posture rules",
        "reason": "Only posture evidence; not a trained fall classifier or smoke detector",
    }


class VisionSource:
    def __init__(self, source, model_path, limit=100):
        model_path = Path(model_path).resolve()
        if not model_path.is_file() or model_path.suffix != ".pt":
            raise ValueError("需要已有且可信的本地 YOLO pose .pt 模型；不会自动下载或退回模拟")
        with redirect_stdout(sys.stderr):
            from ultralytics import YOLO

            self.model = YOLO(str(model_path), task="pose")
        if self.model.task != "pose":
            raise ValueError("模型必须为 pose 模型")
        self.model_id = {
            "file": model_path.name,
            "sha256": hashlib.sha256(model_path.read_bytes()).hexdigest(),
        }
        self.iterator = frames(source, limit)
        self.count = self.horizontal = 0
        self.tracker = MultiPersonPostureTracker()
        self.failed = False

    def next(self):
        if self.failed:
            return {"end_of_stream": True}
        self.count += 1
        base = {
            "event_id": f"vision-{self.count}",
            "input_source": "local pose inference",
            "room": "unconfigured",
            "response_source": "not implemented",
            "quality": "valid",
        }
        try:
            frame, metadata = next(self.iterator)
            started = time.monotonic()
            with redirect_stdout(sys.stderr):
                result = self.model.predict(frame, device="cpu", verbose=False)[0]
            # Multiple people require tracking/identity confirmation; do not guess.
            poses = result.keypoints.data.cpu().tolist() if result.keypoints is not None else []
            if getattr(self, "preview", False):
                import cv2

                cv2.imshow("Edge Care - Local Camera (Q to stop)", result.plot())
                if cv2.waitKey(1) & 0xFF == ord("q"):
                    self.iterator.close()
                    self.failed = True
                    cv2.destroyAllWindows()
                    return {"end_of_stream": True}
            state, self.horizontal = self.tracker.update(poses)
            return {
                **base,
                "quality": "valid" if state != "unknown" else "unknown",
                "vision": {
                    "posture": state,
                    "consecutive_horizontal": self.horizontal,
                    "person_count": len(poses),
                    "model": self.model_id,
                    "inference_ms": round((time.monotonic() - started) * 1000, 3),
                    "capture": metadata,
                    "raw_frame_saved": False,
                },
            }
        except StopIteration:
            self.failed = True
            return {"end_of_stream": True}
        except Exception as exc:
            self.failed = True
            self.iterator.close()
            return {**base, "quality": "camera_or_model_failure", "error": str(exc), "vision": {}}
