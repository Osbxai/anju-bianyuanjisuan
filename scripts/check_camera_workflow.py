"""Actual camera -> local HTTP AI -> MQTT -> workflow receipts. No raw recording."""

import json
import time
import urllib.request
from collections import Counter
from getpass import getpass
from http.cookiejar import CookieJar
from pathlib import Path
from urllib.parse import urlencode

import cv2

root = Path(__file__).resolve().parents[1]
base = "http://127.0.0.1:3010"
client = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(CookieJar()))
form = urlencode({"username": input("本机照护账号："), "password": getpass("密码：")}).encode()
with client.open(base + "/api/auth/login", data=form, timeout=5):
    pass
started = time.time()
cap = cv2.VideoCapture(0)
observations = []
try:
    if not cap.isOpened():
        raise RuntimeError("Camera could not open")
    for i in range(180):
        ok, frame = cap.read()
        if not ok:
            raise RuntimeError("Camera read failed")
        frame = cv2.resize(frame, (640, 480))
        ok, jpeg = cv2.imencode(".jpg", frame)
        if not ok:
            raise RuntimeError("JPEG encode failed")
        req = urllib.request.Request(
            base + "/api/camera-frame",
            data=jpeg.tobytes(),
            headers={"Origin": base, "Content-Type": "image/jpeg"},
        )
        with client.open(req, timeout=60) as response:
            obs = json.load(response)
        observations.append(obs)
        print(
            json.dumps(
                {
                    "frame": i,
                    "posture": obs["vision"]["posture"],
                    "people": obs["vision"]["person_count"],
                },
                ensure_ascii=False,
            ),
            flush=True,
        )
        time.sleep(0.35)
finally:
    cap.release()
time.sleep(2)
with client.open(base + "/api/status") as response:
    state = json.load(response)
events = [
    e
    for e in state["events"]
    if e["received_at"] >= started
    and e["data"].get("room") == "browser-camera"
    and e["topic"] == "care/events"
]
ids = {e["data"].get("event_id") for e in events}
receipts = [
    e for e in state["events"] if e["topic"] == "care/receipts" and e["data"].get("event_id") in ids
]
report = {
    "test": "real camera HTTP AI MQTT workflow",
    "started": started,
    "frames": len(observations),
    "postures": dict(Counter(o["vision"]["posture"] for o in observations)),
    "person_counts": dict(Counter(o["vision"]["person_count"] for o in observations)),
    "events": events,
    "receipts": receipts,
    "raw_frames_saved": False,
    "scope": "Only observed branches verified; no simulated feedback, no staged fall, no NPU or KubeEdge verification",
}
print(json.dumps(report, ensure_ascii=False, indent=2))
