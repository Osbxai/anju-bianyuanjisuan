"""Pinned labeled video benchmark. Download public data, then replay frozen rules locally."""

import argparse
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
import csv
import hashlib
import io
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import time
from urllib.parse import quote
from urllib.request import urlopen

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
COMMIT = "5abac7693229900cf80f722e878fbb119211fc1c"
REPO = "ekramalam/GMDCSA24-A-Dataset-for-Human-Fall-Detection-in-Videos"
FIXTURES = ROOT / "examples/benchmark"
DATA = ROOT / "datasets/gmdcsa24"
MANIFEST = FIXTURES / "manifest.json"


def dump(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def digest(data):
    return hashlib.sha256(data).hexdigest()


def source_url(path):
    return f"https://raw.githubusercontent.com/{REPO}/{COMMIT}/{quote(path)}"


def fetch(path, target, tree):
    """Verify existing/downloaded bytes against the pinned Git blob, never execute them."""
    expected = tree[path]["sha"]
    for attempt in range(3):
        try:
            # A branch URL can bypass a failing CDN cache entry, but is accepted ONLY
            # if the bytes match the already pinned commit's blob hash below.
            url = source_url(path) if attempt == 0 else source_url(path).replace(COMMIT, "master")
            if attempt == 2:
                url = source_url(path) + "?download=1"
            if target.exists():
                data = target.read_bytes()
            elif shutil.which("curl"):
                response = subprocess.run(
                    ["curl", "--http1.1", "-fsSL", "--max-time", "45", url],
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    check=True,
                )
                data = response.stdout
            else:
                data = urlopen(url, timeout=45).read()
            actual = hashlib.sha1(f"blob {len(data)}\0".encode() + data).hexdigest()
            if actual != expected:
                raise ValueError(f"Pinned Git blob mismatch: {path}")
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(data)
            return digest(data)
        except (OSError, subprocess.CalledProcessError):
            if attempt == 2:
                raise
            time.sleep(attempt + 1)


def read_labels(path):
    # The author CSV has whitespace in field names; descriptions contain no quoted commas.
    return [
        {k.strip(): v.strip() for k, v in row.items()}
        for row in csv.DictReader(io.StringIO(path.read_text(encoding="utf-8-sig")))
    ]


def tags(row, fall):
    desc = row["Description"].lower()
    result = ["fall"] if fall else ["normal_activity"]
    if not fall and ("sleep" in desc or "lying" in desc):
        result.append("lying_down")
    if not fall and ("pick" in desc or "bend" in desc):
        result.append("picking_or_bending")
    if any(word in desc for word in ("not visible", "occlu", "not fully visible")):
        result.append("partial_visibility")
    return result


def fall_intervals(classes):
    """Accept the author's Fall/Falling wording without rewriting source CSVs."""
    return [
        [float(a), float(b)]
        for a, b in re.findall(
            r"Fall(?:ing)?[^\[]*\[\s*([\d.]+)\s*to\s*([\d.]+)\s*\]", classes, flags=re.I
        )
    ]


def prepare(labels_only=False):
    tree_data = json.loads((FIXTURES / "gmd-source-tree.json").read_text())
    if tree_data["sha"] != COMMIT or tree_data.get("truncated"):
        raise ValueError("Incomplete/unpinned source tree")
    tree = {item["path"]: item for item in tree_data["tree"] if item["type"] == "blob"}
    jobs = [
        (f"Subject {subject}/{kind}.csv", FIXTURES / f"gmd-labels/s{subject}-{kind}.csv")
        for subject in range(1, 5)
        for kind in ("ADL", "Fall")
    ]
    with ThreadPoolExecutor(max_workers=4) as pool:
        list(pool.map(lambda item: fetch(*item, tree), jobs))
    if labels_only:
        print("Eight author label CSVs verified.")
        return
    clips = []
    for subject in range(1, 5):
        adls = read_labels(FIXTURES / f"gmd-labels/s{subject}-ADL.csv")
        falls = read_labels(FIXTURES / f"gmd-labels/s{subject}-Fall.csv")
        # Fixed metadata-only selection BEFORE inference: 2 lying, 2 picking/bending,
        # 2 other daily activities, 6 falls spread over author file order per subject.
        chosen = []
        for category in ("lying_down", "picking_or_bending", "other"):
            eligible = [
                r
                for r in adls
                if (category in tags(r, False) if category != "other" else len(tags(r, False)) == 1)
            ]
            if len(eligible) < 2:
                raise ValueError(f"Subject {subject}: insufficient {category} labels")
            chosen.extend((r, False) for r in eligible[:2])
        chosen.extend((falls[round(i * (len(falls) - 1) / 5)], True) for i in range(6))
        for row, fall in chosen:
            kind = "Fall" if fall else "ADL"
            filename = row["File Name"]
            path = f"Subject {subject}/{kind}/{filename}"
            intervals = fall_intervals(row["Classes"])
            clips.append(
                {
                    "id": f"s{subject}-{kind.lower()}-{Path(filename).stem}",
                    "subject": subject,
                    "path": path,
                    "targetFall": fall,
                    "activityTags": tags(row, fall),
                    "description": row["Description"],
                    "authorClasses": row["Classes"],
                    "fallIntervalsSeconds": intervals,
                    "labelSource": f"gmd-labels/s{subject}-{kind}.csv",
                    "sourceUrl": source_url(path),
                    "gitBlobSha1": tree[path]["sha"],
                    "synthetic": False,
                }
            )

    def download(clip):
        try:
            clip["sha256"] = fetch(clip["path"], DATA / clip["path"], tree)
            print(f"Verified {clip['id']}", flush=True)
            return None
        except (OSError, subprocess.CalledProcessError) as error:
            print(f"Download failed: {clip['id']}: {error}", flush=True)
            return clip["id"]

    with ThreadPoolExecutor(max_workers=4) as pool:
        failures = [item for item in pool.map(download, clips) if item]
    if failures:
        raise RuntimeError(
            f"Missing clips: {failures}. Rerun prepare; verified files are reused, no exclusions permitted."
        )
    # Stress variants are paired with originals and ALWAYS reported separately.
    variants = []
    for subject in range(1, 5):
        originals = [c for c in clips if c["subject"] == subject]
        for c in originals[:2] + [c for c in originals if c["targetFall"]][:2]:
            variants.append(
                {
                    **c,
                    "id": c["id"] + "-masked",
                    "sourceClipId": c["id"],
                    "synthetic": True,
                    "maskNormalizedXYXY": [0.35, 0.35, 0.65, 0.85],
                    "activityTags": c["activityTags"] + ["synthetic_occlusion"],
                }
            )
    dump(
        MANIFEST,
        {
            "schemaVersion": 1,
            "dataset": "GMDCSA24",
            "commit": COMMIT,
            "license": "CC-BY-4.0 (dataset Zenodo record)",
            "citation": "Ekram Alam et al. GMDCSA24 (2024). https://doi.org/10.5281/zenodo.12921216",
            "selection": "Per subject: first 2 lying ADL, first 2 picking/bending ADL, first 2 other ADL; 6 evenly spaced fall files. Metadata-only selection frozen before inference. Initial subset, not a random representative population sample.",
            "tagProvenance": "Author folder supplies binary fall truth; activity tags derived from author descriptions, not independently time-annotated. partial_visibility means framing/visibility limits, not necessarily physical occlusion. Synthetic mask is NOT an independently recorded event.",
            "clips": clips + variants,
        },
    )
    print(f"Manifest saved: {len(clips)} real clips + {len(variants)} paired synthetic variants")


def metrics(rows):
    counts = Counter()
    negative_seconds = negative_alarms = 0
    unknown = samples = 0
    for row in rows:
        truth, predicted = row["targetFall"], bool(row["alarmSeconds"])
        counts[("TP" if predicted else "FN") if truth else ("FP" if predicted else "TN")] += 1
        unknown += row["unknownSamples"]
        samples += row["sampleCount"]
        if not truth:
            negative_seconds += row["durationSeconds"]
            negative_alarms += len(row["alarmSeconds"])
    tp, fp, tn, fn = (counts[k] for k in ("TP", "FP", "TN", "FN"))

    def ratio(a, b):
        return a / b if b else None

    return {
        "clips": len(rows),
        "TP": tp,
        "FP": fp,
        "TN": tn,
        "FN": fn,
        "precision": ratio(tp, tp + fp),
        "recall": ratio(tp, tp + fn),
        "falsePositiveRate": ratio(fp, fp + tn),
        "missRate": ratio(fn, tp + fn),
        "f1": ratio(2 * tp, 2 * tp + fp + fn),
        "negativeVideoMinutes": negative_seconds / 60,
        "negativeAlarmEvents": negative_alarms,
        "falseAlarmEventsPerNegativeMinute": ratio(negative_alarms * 60, negative_seconds),
        "unknownSampleFraction": ratio(unknown, samples),
        "fullyUnknownClips": sum(r["unknownSamples"] == r["sampleCount"] for r in rows),
    }


def replay(clip, engine, sample_fps):
    import cv2
    from device_agent.vision.vision_input import infer_vision
    from edge_runtime import EdgeRuntime

    path = DATA / clip["path"]
    if digest(path.read_bytes()) != clip["sha256"]:
        raise ValueError(f"Dataset bytes changed: {clip['id']}")
    capture = cv2.VideoCapture(str(path))
    fps = capture.get(cv2.CAP_PROP_FPS)
    expected = int(capture.get(cv2.CAP_PROP_FRAME_COUNT))
    if not capture.isOpened() or fps <= 0 or expected <= 0:
        capture.release()
        raise ValueError(f"Invalid video: {path}")
    stride = max(1, round(fps / sample_fps))
    index = 0
    samples, alarms = [], []
    runtime = EdgeRuntime(":memory:")
    try:
        while True:
            ok, frame = capture.read()
            if not ok:
                break
            if index % stride == 0:
                height, width = frame.shape[:2]
                scale = min(1, 640 / width)  # same input width as browser camera path
                frame = cv2.resize(frame, (round(width * scale), round(height * scale)))
                if clip["synthetic"]:
                    h, w = frame.shape[:2]
                    x1, y1, x2, y2 = clip["maskNormalizedXYXY"]
                    frame[int(h * y1) : int(h * y2), int(w * x1) : int(w * x2)] = 0
                ok, encoded = cv2.imencode(".jpg", frame, [cv2.IMWRITE_JPEG_QUALITY, 75])
                if not ok:
                    raise ValueError("JPEG encoding failed")
                observation = engine.infer(encoded.tobytes(), reset=not samples)
                media = index / fps
                observation.update(
                    event_id=f"frame-{index}", observed_at=1000 + media, room="benchmark"
                )
                inference = infer_vision(observation)
                event = runtime.observe(observation, inference, now=1000 + media)
                if event and event["transition"] == "opened" and inference["topic"] == "fall":
                    alarms.append(round(media, 4))
                samples.append(
                    {
                        "mediaSeconds": round(media, 4),
                        "posture": observation["vision"]["posture"],
                        "topic": inference["topic"],
                        "people": observation["vision"]["person_count"],
                    }
                )
            index += 1
    finally:
        capture.release()
        runtime.close()
    if index != expected or not samples:
        raise ValueError(f"Truncated/empty decode {clip['id']}: {index}/{expected}")
    intervals = clip["fallIntervalsSeconds"]
    return {
        **clip,
        "durationSeconds": index / fps,
        "videoFps": fps,
        "effectiveSampleFps": fps / stride,
        "sampleCount": len(samples),
        "unknownSamples": sum(s["posture"] == "unknown" for s in samples),
        "alarmSeconds": alarms,
        "alarmsBeforeAuthorFallStart": [t for t in alarms if intervals and t < intervals[0][0]],
        "samples": samples,
    }


def evaluate(output, sample_fps):
    from browser_vision import BrowserVision

    manifest = json.loads(MANIFEST.read_text())
    clips = manifest["clips"]
    # Fail before inference on missing data; no silent sample exclusions.
    for clip in clips:
        if not (DATA / clip["path"]).is_file():
            raise ValueError("Missing data; run prepare first")
    engine = BrowserVision()
    engine.prepare()
    rows = []
    output.mkdir(parents=True, exist_ok=True)
    for i, clip in enumerate(clips):
        result = replay(clip, engine, sample_fps)
        rows.append(result)
        dump(output / "clips" / (clip["id"] + ".json"), result)
        print(
            f"{i + 1}/{len(clips)} {clip['id']}: truth={clip['targetFall']} alarms={result['alarmSeconds']} unknown={result['unknownSamples']}/{result['sampleCount']}",
            flush=True,
        )
    real = [r for r in rows if not r["synthetic"]]
    masked = [r for r in rows if r["synthetic"]]
    report = {
        "manifestSha256": digest(MANIFEST.read_bytes()),
        "modelSha256": digest((ROOT / "models/yolo11n-pose.pt").read_bytes()),
        "sourceSha256": {
            name: digest((ROOT / name).read_bytes())
            for name in (
                "scripts/benchmark_videos.py",
                "browser_vision.py",
                "device_agent/vision/vision_input.py",
                "edge_runtime.py",
            )
        },
        "sampleFpsRequested": sample_fps,
        "scope": "Offline CPU BrowserVision JPEG replay + EdgeRuntime confirmation using media time. Frozen experimental geometry rules, no training/tuning. Clip-positive means >=1 confirmed fall alarm anywhere in clip; timing is separately auditable. Unknown is NOT safe: missed positive clips remain FN; TN only means no fall alarm. No MQTT, device or real-time guarantee. No raw frames persisted. No extension of clip endings.",
        "real": metrics(real),
        "syntheticOcclusion": metrics(masked),
        "byRealActivityTag": {
            tag: metrics([r for r in real if tag in r["activityTags"]])
            for tag in sorted({tag for r in real for tag in r["activityTags"]})
        },
        "bySubject": {str(s): metrics([r for r in real if r["subject"] == s]) for s in range(1, 5)},
        "clipResults": [{k: v for k, v in r.items() if k != "samples"} for r in rows],
    }
    dump(output / "summary.json", report)
    with (output / "results.csv").open("w", newline="", encoding="utf-8-sig") as handle:
        writer = csv.writer(handle)
        writer.writerow(
            [
                "id",
                "subject",
                "true_fall",
                "predicted_fall",
                "alarm_seconds",
                "unknown_fraction",
                "synthetic",
                "tags",
            ]
        )
        for r in rows:
            writer.writerow(
                [
                    r["id"],
                    r["subject"],
                    r["targetFall"],
                    bool(r["alarmSeconds"]),
                    json.dumps(r["alarmSeconds"]),
                    r["unknownSamples"] / r["sampleCount"],
                    r["synthetic"],
                    ";".join(r["activityTags"]),
                ]
            )
    print(
        json.dumps(
            {"real": report["real"], "syntheticOcclusion": report["syntheticOcclusion"]}, indent=2
        )
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["prepare", "evaluate"])
    parser.add_argument("--labels-only", action="store_true")
    parser.add_argument("--output", type=Path, default=ROOT / "evidence/video-benchmark-20261201")
    parser.add_argument("--sample-fps", type=float, default=10)
    args = parser.parse_args()
    if not 0 < args.sample_fps <= 60:
        parser.error("sample FPS must be in (0,60]")
    with tempfile.TemporaryDirectory(prefix="edge-benchmark-") as config:
        os.environ.setdefault("YOLO_CONFIG_DIR", config)
        os.environ.setdefault("MPLCONFIGDIR", config)
        if args.action == "prepare":
            prepare(args.labels_only)
        else:
            evaluate(args.output, args.sample_fps)


if __name__ == "__main__":
    main()
