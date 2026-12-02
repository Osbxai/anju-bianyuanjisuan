"""Evaluate an existing video with the real browser CPU pose path and media-time events.

No raw frames are saved. This is a single-video diagnostic, not an accuracy benchmark.
"""

import argparse
from collections import Counter
import hashlib
import json
import os
from pathlib import Path
import statistics
import sys
import tempfile
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from browser_vision import BrowserVision
from device_agent.vision.vision_input import infer_vision
from edge_runtime import EdgeRuntime
from mqtt_workflow import MqttWorkflow
from observation_guard import ObservationGuard

ROOT = Path(__file__).resolve().parents[1]


def evaluate(path, sample_fps=10):
    import cv2

    capture = cv2.VideoCapture(str(path))
    if not capture.isOpened():
        capture.release()
        raise RuntimeError("Cannot open video")
    fps = capture.get(cv2.CAP_PROP_FPS)
    if not fps or fps <= 0:
        capture.release()
        raise RuntimeError("Video has no valid FPS metadata")
    total = int(capture.get(cv2.CAP_PROP_FRAME_COUNT))
    stride = max(1, round(fps / sample_fps))
    vision = BrowserVision()
    samples, transitions, segments = [], [], []
    durations = []
    started = time.monotonic()
    with tempfile.TemporaryDirectory(prefix="edge-video-evaluation-") as temporary:
        store = EdgeRuntime(Path(temporary) / "edge.sqlite")
        flow = MqttWorkflow(store, ROOT / "knowledge/care_protocols.json")
        guard = ObservationGuard(store)
        try:
            index = 0
            while True:
                ok, frame = capture.read()
                if not ok:
                    break
                if index % stride:
                    index += 1
                    continue
                media = index / fps
                height, width = frame.shape[:2]
                if max(height, width) > 1280:
                    frame = cv2.resize(
                        frame,
                        (
                            round(width * 1280 / max(height, width)),
                            round(height * 1280 / max(height, width)),
                        ),
                    )
                ok, encoded = cv2.imencode(".jpg", frame)
                if not ok:
                    raise RuntimeError("Frame encoding failed")
                observation = vision.infer(encoded.tobytes(), reset=not samples)
                stamp = 1000 + media
                observation.update(observed_at=stamp, event_id=f"video-{index}", room="video-test")
                inference = infer_vision(observation)
                nodes = {
                    "virtual-actuator": {
                        "online": True,
                        "seen_at": stamp,
                        "tools": [
                            "turn_on_light",
                            "speak",
                            "record_incident",
                            "notify_caregiver",
                            "followup_note",
                            "start_alarm",
                            "local_fallback",
                        ],
                    }
                }
                if not guard.accept(observation, stamp):
                    raise RuntimeError("Unexpected media-time freshness rejection")
                event = store.observe(observation, inference, now=stamp)
                flow.update(observation, inference, event, nodes, now=stamp)
                flow.tick(nodes, now=stamp)
                if event:
                    safe_inference = {
                        **event["inference"],
                        "features": {
                            k: v
                            for k, v in event["inference"]["features"].items()
                            if k != "keypoints"
                        },
                    }
                    transitions.append(
                        {"mediaSeconds": round(media, 3), **event, "inference": safe_inference}
                    )
                result = observation["vision"]
                durations.append(result["inference_ms"])
                sample = {
                    "frame": index,
                    "mediaSeconds": round(media, 3),
                    "posture": result["posture"],
                    "people": result["person_count"],
                    "consecutiveHorizontal": result["consecutive_horizontal"],
                    "topic": inference["topic"],
                    "inferenceMs": result["inference_ms"],
                }
                samples.append(sample)
                if not segments or segments[-1]["posture"] != sample["posture"]:
                    segments.append(
                        {
                            "startSeconds": round(media, 3),
                            "endSeconds": round(media, 3),
                            "posture": sample["posture"],
                        }
                    )
                else:
                    segments[-1]["endSeconds"] = round(media, 3)
                index += 1
            # End-of-input is observable, never inferred as safety or a successful resolution.
            fault_time = 1000 + index / fps + guard.silence_timeout
            for fault in guard.expired(fault_time):
                inference = infer_vision(fault)
                event = store.observe(fault, inference, now=fault_time)
                if event:
                    transitions.append({"mediaSeconds": round(fault_time - 1000, 3), **event})
            workflows = [
                {"id": r[0], "status": r[1]}
                for r in store.db.execute("SELECT id,status FROM workflows")
            ]
            commands = dict(Counter(r[0] for r in store.db.execute("SELECT tool FROM commands")))
        finally:
            capture.release()
            store.close()
    ordered = sorted(durations)
    return {
        "sourceSha256": hashlib.sha256(path.read_bytes()).hexdigest(),
        "sourceName": path.name,
        "videoFps": fps,
        "videoFrames": total,
        "videoDurationSeconds": round(total / fps, 3),
        "sampleStride": stride,
        "sampleCount": len(samples),
        "effectiveSampleFps": fps / stride,
        "postures": dict(Counter(s["posture"] for s in samples)),
        "personCounts": dict(Counter(s["people"] for s in samples)),
        "inferenceMs": {
            "median": statistics.median(durations) if durations else None,
            "p95": ordered[min(len(ordered) - 1, int(len(ordered) * 0.95))] if ordered else None,
            "first": durations[0] if durations else None,
        },
        "processingWallSeconds": round(time.monotonic() - started, 3),
        "segments": segments,
        "transitions": transitions,
        "workflows": workflows,
        "plannedVirtualActions": commands,
        "samples": samples,
        "rawFramesSaved": False,
        "accuracyMeasured": False,
        "scope": "Real CPU YOLO via BrowserVision; JPEG input; media-time state-machine replay. "
        "Workflow commands are planned only; no MQTT transport, LLM or physical execution "
        "is certified by this diagnostic. No labeled dataset or accuracy claim.",
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--video", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--sample-fps", type=float, default=10)
    args = parser.parse_args()
    if not args.video.is_file() or not 0 < args.sample_fps <= 60:
        parser.error("Provide an existing video and sample FPS in (0,60]")
    with tempfile.TemporaryDirectory(prefix="edge-model-config-") as config:
        os.environ.setdefault("YOLO_CONFIG_DIR", config)
        os.environ.setdefault("MPLCONFIGDIR", config)
        report = evaluate(args.video, args.sample_fps)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(
        json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    print(
        json.dumps(
            {k: v for k, v in report.items() if k not in ("samples", "transitions", "segments")},
            ensure_ascii=False,
            indent=2,
        )
    )


if __name__ == "__main__":
    main()
