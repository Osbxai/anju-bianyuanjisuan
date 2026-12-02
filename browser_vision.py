"""Local-only browser frame inference; frames are never persisted."""

import threading
import time
from pathlib import Path
from uuid import uuid4

from device_agent.vision.action_analysis import analyze_actions
from device_agent.vision.vision_input import MultiPersonPostureTracker


class BrowserVision:
    def __init__(self):
        self.lock = threading.Lock()
        self.model = None
        self.tracker = MultiPersonPostureTracker(timeout_seconds=3.0)
        self.horizontal = 0
        self.last = 0
        self.prepared = False

    def _load_model(self):
        if self.model is None:
            from ultralytics import YOLO

            path = Path(__file__).resolve().parent / "models/yolo11n-pose.pt"
            if not path.is_file():
                raise ValueError("本机姿态模型尚未安装")
            self.model = YOLO(str(path), task="pose")

    def prepare(self):
        """Warm inference without publishing synthetic observations or advancing a tracker."""
        with self.lock:
            started = time.monotonic()
            self._load_model()
            if not self.prepared:
                import numpy as np

                self.model.predict(
                    np.zeros((640, 640, 3), dtype=np.uint8), device="cpu", verbose=False
                )
                self.prepared = True
            return {
                "ready": True,
                "warmupMs": round((time.monotonic() - started) * 1000, 2),
                "observationPublished": False,
            }

    def infer(self, raw, reset=False):
        with self.lock:
            import cv2
            import numpy as np

            if reset:
                self.tracker = MultiPersonPostureTracker(timeout_seconds=3.0)
                self.horizontal = 0
                self.last = 0

            self._load_model()
            frame = cv2.imdecode(np.frombuffer(raw, dtype=np.uint8), cv2.IMREAD_COLOR)
            if frame is None or max(frame.shape[:2]) > 1920:
                raise ValueError("无效或过大的图像")
            started = time.monotonic()
            result = self.model.predict(frame, device="cpu", verbose=False)[0]
            poses = result.keypoints.data.cpu().tolist() if result.keypoints is not None else []
            normalized = [
                [
                    [float(x) / frame.shape[1], float(y) / frame.shape[0], float(c)]
                    for x, y, c in person
                ]
                for person in poses
            ]
            action = analyze_actions(normalized)
            now = time.time()
            state, self.horizontal = self.tracker.update(poses, now=now)
            self.last = now
            return {
                "event_id": "browser-" + uuid4().hex,
                "room": "browser-camera",
                "observed_at": now,
                "input_source": "local pose inference",
                "quality": "valid" if state != "unknown" else "unknown",
                "vision": {
                    "action": action,
                    "posture": state,
                    "person_count": len(poses),
                    "keypoints": [
                        [
                            [
                                round(float(x) / frame.shape[1], 5),
                                round(float(y) / frame.shape[0], 5),
                                round(float(c), 4),
                            ]
                            for x, y, c in person
                        ]
                        for person in poses
                    ],
                    "diagnostic": (
                        "未检测到人"
                        if not poses
                        else "肩髋关键点不完整或置信度不足，请后退让上身和髋部完整入镜"
                        if state == "unknown"
                        else f"姿态证据有效（检测到 {len(poses)} 人）"
                        if len(poses) > 1
                        else "姿态证据有效"
                    ),
                    "consecutive_horizontal": self.horizontal,
                    "inference_ms": round((time.monotonic() - started) * 1000, 2),
                    "raw_frame_saved": False,
                    "runtime": "local CPU browser input",
                },
            }
