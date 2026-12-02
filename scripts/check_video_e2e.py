"""Existing video -> actual HTTP CPU pose -> isolated TCP MQTT -> virtual receipts.

Requires optional ultralytics/OpenCV and test-only amqtt. No IM, remote model, or camera.
"""

import argparse
import asyncio
from collections import Counter
import hashlib
import http.client
import json
import os
from pathlib import Path
import secrets
import signal
import socket
import sys
import tempfile
import time
from urllib.parse import urlencode

ROOT = Path(__file__).resolve().parents[1]


def free_port():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


async def browser_samples(video, base, cookie):
    """Use the real video picker, canvas resize, JPEG encoding and request cadence."""
    from playwright.async_api import async_playwright

    samples, preparations, failures, tasks = [], [], [], []
    async with async_playwright() as runner:
        candidates = [
            os.getenv("BROWSER_EXECUTABLE", ""),
            "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
        ]
        for directory in (
            os.getenv("PROGRAMFILES", ""),
            os.getenv("PROGRAMFILES(X86)", ""),
            os.getenv("LOCALAPPDATA", ""),
        ):
            if directory:
                candidates.extend(
                    str(Path(directory) / path)
                    for path in (
                        "Google/Chrome/Application/chrome.exe",
                        "Microsoft/Edge/Application/msedge.exe",
                    )
                )
        executable = next((p for p in candidates if p and Path(p).is_file()), None)
        browser = await runner.chromium.launch(
            headless=True, **({"executable_path": executable} if executable else {})
        )
        context = await browser.new_context()
        name, value = cookie.split("=", 1)
        await context.add_cookies([{"name": name, "value": value, "url": base}])
        page = await context.new_page()
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))

        async def collect(response):
            path = response.url.split("?", 1)[0]
            if not path.endswith(("/api/camera-frame", "/api/camera-prepare")):
                return
            if not response.ok:
                failures.append({"url": path, "status": response.status})
                return
            body = await response.json()
            if path.endswith("camera-prepare"):
                preparations.append(body)
            else:
                samples.append(
                    {
                        "posture": body["vision"]["posture"],
                        "people": body["vision"]["person_count"],
                        "inferenceMs": body["vision"]["inference_ms"],
                        "observedAt": body["observed_at"],
                        "consecutiveHorizontal": body["vision"]["consecutive_horizontal"],
                    }
                )

        page.on("response", lambda response: tasks.append(asyncio.create_task(collect(response))))
        try:
            await page.goto(base)
            await page.wait_for_function(
                "document.querySelector('#status').textContent.includes('已连接')"
            )
            await page.set_input_files("#video-file", str(video.resolve()))
            await page.wait_for_function(
                "document.querySelector('#feedback-result').textContent.includes('测试视频播放完成') || document.querySelector('#feedback-result').textContent.includes('视觉推理停止') || document.querySelector('#feedback-result').textContent.includes('无法导入视频')",
                timeout=90000,
            )
            note = await page.locator("#feedback-result").inner_text()
            assert "测试视频播放完成" in note, note
            await asyncio.gather(*tasks)
            assert not failures and not errors, (failures, errors)
            assert preparations and preparations[0]["ready"], "No actual model preparation"
            assert len(samples) >= 3, "Too few actual browser inference samples"
            return (
                samples,
                preparations[0],
                {
                    "actualBrowser": True,
                    "inferenceFixture": False,
                    "inputCanvasMaxWidth": 640,
                    "jpegQuality": 0.75,
                    "pageErrors": errors,
                    "completedPlayback": True,
                    "nativePlayback": True,
                },
            )
        finally:
            await browser.close()


async def check(video, sample_fps, use_browser=False):
    from amqtt.broker import Broker

    mqtt_port, http_port = free_port(), free_port()
    broker = Broker(
        {
            "listeners": {"default": {"type": "tcp", "bind": f"127.0.0.1:{mqtt_port}"}},
            "plugins": {
                "amqtt.plugins.authentication.AnonymousAuthPlugin": {"allow_anonymous": True}
            },
        }
    )
    await broker.start()
    process = None
    cookie = ""
    with tempfile.TemporaryDirectory(prefix="edge-video-e2e-") as temporary:
        temp = Path(temporary)
        env = {
            k: v
            for k, v in os.environ.items()
            if not k.startswith(
                (
                    "AGENT_MODEL_",
                    "VISION_MODEL_",
                    "DECISION_MODEL_",
                    "FEISHU_",
                    "TELEGRAM_",
                    "DINGTALK_",
                )
            )
        }
        env.update(
            EDGE_CARE_ENV_FILE=str(temp / "absent.env"),
            DATABASE_DRIVER="sqlite",
            HTTP_TLS_ENABLED="false",
            VOICE_TLS_ENABLED="false",
            PYTHONDONTWRITEBYTECODE="1",
            YOLO_CONFIG_DIR=str(temp / "model-config"),
            MPLCONFIGDIR=str(temp / "mpl"),
        )
        log = (temp / "launcher.log").open("w+", encoding="utf-8")

        def request(method, path, body=None, content_type="application/json"):
            connection = http.client.HTTPConnection("127.0.0.1", http_port, timeout=90)
            try:
                if isinstance(body, dict):
                    body = json.dumps(body)
                connection.request(
                    method,
                    path,
                    body,
                    {
                        "Cookie": cookie,
                        "Content-Type": content_type,
                        "Origin": f"http://127.0.0.1:{http_port}",
                    },
                )
                response = connection.getresponse()
                raw = response.read()
                if response.status >= 400:
                    raise RuntimeError(f"{path}: {response.status} {raw[:160]!r}")
                return response.getheader("Set-Cookie"), json.loads(raw) if raw else None
            finally:
                connection.close()

        async def wait_for(function, timeout=40):
            deadline = time.monotonic() + timeout
            while time.monotonic() < deadline:
                if process.returncode is not None:
                    log.seek(0)
                    raise RuntimeError("Demo launcher exited: " + log.read()[-2000:])
                try:
                    result = await asyncio.to_thread(function)
                    if result:
                        return result
                except OSError:
                    pass
                await asyncio.sleep(0.2)
            raise RuntimeError("Timed out waiting for demo state")

        try:
            process = await asyncio.create_subprocess_exec(
                sys.executable,
                str(ROOT / "scripts/demo.py"),
                "--port",
                str(http_port),
                "--mqtt-port",
                str(mqtt_port),
                "--state-dir",
                str(temp / "state"),
                cwd=ROOT,
                env=env,
                stdout=log,
                stderr=log,
                **(
                    {"creationflags": __import__("subprocess").CREATE_NEW_PROCESS_GROUP}
                    if os.name == "nt"
                    else {}
                ),
            )
            await wait_for(lambda: request("GET", "/readyz"))
            header, _ = await asyncio.to_thread(
                request,
                "POST",
                "/api/auth/setup",
                urlencode({"username": "video-test", "password": secrets.token_urlsafe(24)}),
                "application/x-www-form-urlencoded",
            )
            cookie = header.split(";", 1)[0]

            def nodes_ready():
                state = request("GET", "/api/status")[1]
                actuator = state["nodes"].get("demo-actuator", {})
                return state if state["connected"] and actuator.get("online") else None

            await wait_for(nodes_ready)
            if use_browser:
                samples, preparation, browser_report = await browser_samples(
                    video, f"http://127.0.0.1:{http_port}", cookie
                )
            else:
                samples, preparation, browser_report = [], None, None
            if not use_browser:
                samples, preparation = await http_samples(video, sample_fps, request)
            # Camera input has stopped; verify the real edge watchdog, then inspect receipts.
            await asyncio.sleep(6)
            state = (await asyncio.to_thread(request, "GET", "/api/status"))[1]
            events = [e["data"] for e in state["events"] if e["topic"] == "care/events"]
            opened = {e["event_id"] for e in events if e.get("transition") == "opened"}
            receipts = [
                e["data"]
                for e in state["events"]
                if e["topic"] == "care/receipts" and e["data"].get("event_id") in opened
            ]
            checks = {
                "openedIncident": bool(opened),
                "successfulVirtualReceipt": any(
                    r.get("status") == "ok" and r.get("virtual_device") is True for r in receipts
                ),
                "observationFault": any(e.get("transition") == "observation_fault" for e in events),
            }
            return {
                "status": "passed" if all(checks.values()) else "failed",
                "checks": checks,
                "videoSha256": hashlib.sha256(video.read_bytes()).hexdigest(),
                "sourceName": video.name,
                "sampleCount": len(samples),
                "sampleFps": None if use_browser else sample_fps,
                "visionPreparation": preparation,
                "browser": browser_report,
                "postures": dict(Counter(s["posture"] for s in samples)),
                "samples": samples,
                "openedEvents": len(opened),
                "transitions": [
                    {k: v for k, v in e.items() if k in ("event_id", "transition", "tool")}
                    for e in events
                ],
                "successfulVirtualReceipts": sum(r.get("status") == "ok" for r in receipts),
                "receiptTools": sorted({r.get("tool", "") for r in receipts}),
                "rawFramesSaved": False,
                "physicalExecutionVerified": False,
                "remoteModelInvoked": False,
                "imMessagesSent": 0,
                "operatorStateModified": False,
                "scope": (
                    "Real browser video import and native playback -> 640px canvas JPEG -> "
                    if use_browser
                    else "Processing-time video frame replay -> JPEG HTTP -> "
                )
                + "actual CPU YOLO -> isolated amqtt TCP -> edge state machine -> virtual receipts. "
                "No inference fixture. Not accuracy, KubeEdge, cloud LLM or physical execution certification.",
            }
        finally:
            if process and process.returncode is None:
                process.send_signal(signal.CTRL_BREAK_EVENT if os.name == "nt" else signal.SIGINT)
                try:
                    await asyncio.wait_for(process.wait(), timeout=50)
                except asyncio.TimeoutError:
                    process.kill()
                    await process.wait()
            if process and process.returncode != 0:
                log.seek(0)
                print(log.read()[-3000:], file=sys.stderr)
            log.close()
            await broker.shutdown()


async def http_samples(video, sample_fps, request):
    import cv2

    capture = None
    try:
        _, preparation = await asyncio.to_thread(request, "POST", "/api/camera-prepare", {})
        assert preparation["ready"] and not preparation["observationPublished"]
        capture = cv2.VideoCapture(str(video))
        if not capture.isOpened():
            raise RuntimeError("Cannot open supplied video")
        fps = capture.get(cv2.CAP_PROP_FPS)
        stride = max(1, round(fps / sample_fps))
        samples = []
        index = 0
        while True:
            ok, frame = capture.read()
            if not ok:
                break
            if index % stride == 0:
                ok, jpeg = cv2.imencode(".jpg", frame)
                if not ok:
                    raise RuntimeError("JPEG encode failed")
                _, observation = await asyncio.to_thread(
                    request,
                    "POST",
                    "/api/camera-frame" + ("?reset=1" if not samples else ""),
                    jpeg.tobytes(),
                    "image/jpeg",
                )
                samples.append(
                    {
                        "mediaSeconds": round(index / fps, 3),
                        "posture": observation["vision"]["posture"],
                        "people": observation["vision"]["person_count"],
                    }
                )
                await asyncio.sleep(1 / sample_fps)
            index += 1
        return samples, preparation
    finally:
        if capture is not None:
            capture.release()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--video", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--sample-fps", type=float, default=10)
    parser.add_argument("--repeat", type=int, default=1, help="Repeat isolated checks (1..5)")
    parser.add_argument(
        "--browser",
        action="store_true",
        help="Drive the actual browser video importer without inference fixtures",
    )
    args = parser.parse_args()
    if not args.video.is_file() or not 0 < args.sample_fps <= 30 or not 1 <= args.repeat <= 5:
        parser.error("An existing video and sample FPS in (0,30] are required")
    runs = [
        asyncio.run(check(args.video, args.sample_fps, args.browser)) for _ in range(args.repeat)
    ]
    report = (
        runs[0]
        if args.repeat == 1
        else {
            "status": "passed" if all(r["status"] == "passed" for r in runs) else "failed",
            "repeatCount": len(runs),
            "passedRuns": sum(r["status"] == "passed" for r in runs),
            "runs": runs,
        }
    )
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(
        json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    print(
        json.dumps(
            {
                k: (
                    [{n: x for n, x in run.items() if n != "samples"} for run in v]
                    if k == "runs"
                    else v
                )
                for k, v in report.items()
                if k != "samples"
            },
            ensure_ascii=False,
            indent=2,
        )
    )
    if report["status"] != "passed":
        raise SystemExit(1)


if __name__ == "__main__":
    main()
