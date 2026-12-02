"""Browser camera-render regression with synthetic video, not a real webcam.

Requires Playwright and Chrome/Edge. No camera permission or raw-frame files.
Optional BROWSER_EXECUTABLE selects a browser installed on Windows or macOS.
"""

import asyncio
import json
import os
import secrets
import sys
import tempfile
import threading
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest.mock import Mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from playwright.async_api import async_playwright

from device_agent.auth import protect
from device_agent.device_service import DeviceService
from gateway import combined_handler
from mqtt_dashboard import Monitor


async def check(base):
    statistics = {"requests": 0, "preparations": 0}
    async with async_playwright() as runner:
        candidates = [
            os.getenv("BROWSER_EXECUTABLE", ""),
            "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
        ]
        for folder in (
            os.getenv("PROGRAMFILES", ""),
            os.getenv("PROGRAMFILES(X86)", ""),
            os.getenv("LOCALAPPDATA", ""),
        ):
            if folder:
                candidates.extend(
                    [
                        str(Path(folder) / "Google/Chrome/Application/chrome.exe"),
                        str(Path(folder) / "Microsoft/Edge/Application/msedge.exe"),
                    ]
                )
        executable = next((value for value in candidates if value and Path(value).is_file()), None)
        browser = await runner.chromium.launch(
            headless=True, **({"executable_path": executable} if executable else {})
        )
        context = await browser.new_context()
        await context.add_init_script("""
            window.syntheticCamera=true;
            Object.defineProperty(navigator.mediaDevices, 'enumerateDevices', {value: async () => [
                {kind:'videoinput', deviceId:'fixture1', label:'Synthetic camera 1'},
                {kind:'videoinput', deviceId:'fixture2', label:'Synthetic camera 2'},
            ]});
            Object.defineProperty(navigator.mediaDevices, 'getUserMedia', {value: async (constraints) => {
                window.requestedCameraConstraints=constraints;
                const source=document.createElement('canvas');source.width=1280;source.height=720;
                const ctx=source.getContext('2d');
                const paint=()=>{ctx.fillStyle='red';ctx.fillRect(0,0,640,720);ctx.fillStyle='blue';ctx.fillRect(640,0,640,720);};
                paint();setInterval(paint,50);
                const stream=source.captureStream(20),track=stream.getVideoTracks()[0],settings=track.getSettings();
                track.getSettings=()=>({...settings,deviceId:constraints.video.deviceId?.exact || 'fixture1'});
                window.syntheticStream=stream;return stream;
            }});
        """)

        async def status(route):
            await route.fulfill(
                json={
                    "connected": True,
                    "events": [],
                    "nodes": {},
                    "waiting": [],
                    "replay_status": "idle",
                }
            )

        async def inference(route):
            statistics["requests"] += 1
            assert route.request.post_data_buffer.startswith(b"\xff\xd8\xff")
            await asyncio.sleep(0.8)
            try:
                await route.fulfill(
                    json={
                        "vision": {
                            "keypoints": [],
                            "person_count": 0,
                            "action": {"label": "synthetic fixture"},
                            "inference_ms": 800,
                        }
                    }
                )
            except Exception:
                # Stopping the session intentionally aborts its pending request.
                pass

        await context.route("**/api/status", status)
        await context.route("**/api/camera-frame*", inference)

        async def prepare(route):
            statistics["preparations"] += 1
            await asyncio.sleep(1)
            await route.fulfill(json={"ready": True, "observationPublished": False})

        await context.route("**/api/camera-prepare", prepare)
        response = await context.request.post(
            base + "/api/auth/setup",
            form={"username": "camera-check", "password": secrets.token_urlsafe(24)},
        )
        assert response.ok
        page = await context.new_page()
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        await page.goto(base + "/")
        await page.wait_for_function(
            "document.querySelector('#status').textContent.includes('已连接')"
        )
        await page.click("#camera-start")
        await page.wait_for_function(
            "!document.querySelector('#camera-preview').hidden && document.querySelector('#camera-video').currentTime > 0"
        )
        native = await page.evaluate("""async () => {
            const video=document.querySelector('#camera-video'),overlay=document.querySelector('#camera-skeleton');
            const before=video.currentTime;
            let ticks=0;const until=performance.now()+500;
            while(performance.now()<until){await new Promise(requestAnimationFrame);ticks++;}
            return {nativeVisible:getComputedStyle(video).display!=='none',elapsed:video.currentTime-before,ticks,
                size:[overlay.width,overlay.height],transparent:overlay.getContext('2d').getImageData(100,200,1,1).data[3]===0};
        }""")
        assert native["nativeVisible"] and native["transparent"] and native["elapsed"] > 0.15, (
            native
        )
        assert native["size"] == [640, 360], native
        await page.check("#camera-compatible")
        await page.uncheck("#camera-overlay")
        await page.wait_for_function(
            "document.querySelector('#camera-skeleton').getContext('2d').getImageData(100,200,1,1).data[3] > 0"
        )
        colors = await page.evaluate("""()=>{
            const c=document.querySelector('#camera-skeleton').getContext('2d');
            return [Array.from(c.getImageData(100,200,1,1).data),Array.from(c.getImageData(540,200,1,1).data)];
        }""")
        assert (
            colors[0][0] > 200 and colors[0][2] < 50 and colors[1][2] > 200 and colors[1][0] < 50
        ), colors
        await page.evaluate("window.previousSyntheticStream=window.syntheticStream")
        await page.select_option("#camera-device", "fixture2")
        await page.wait_for_function(
            "window.requestedCameraConstraints.video.deviceId?.exact === 'fixture2' && !document.querySelector('#camera-preview').hidden && document.querySelector('#camera-video').currentTime > 0"
        )
        assert await page.evaluate(
            "window.previousSyntheticStream.getTracks().every(t=>t.readyState==='ended')"
        )
        await page.click("#camera-stop")
        assert await page.evaluate(
            "document.querySelector('#camera-preview').hidden && window.syntheticStream.getTracks().every(t=>t.readyState==='ended')"
        )
        await page.wait_for_timeout(150)
        count = statistics["requests"]
        await page.wait_for_timeout(1000)
        assert statistics["requests"] == count
        await page.set_input_files("#video-file", str(ROOT / "examples/videos/fall-demo.mp4"))
        await page.wait_for_function(
            "document.querySelector('#feedback-result').textContent.includes('正在准备')"
        )
        assert await page.evaluate(
            "document.querySelector('#camera-video').paused && document.querySelector('#camera-video').currentTime < 0.1"
        )
        await page.wait_for_function("document.querySelector('#camera-video').currentTime > 0.1")
        assert statistics["preparations"] == 1
        await page.click("#camera-stop")
        assert not errors, errors
        await browser.close()
        return {
            "browserCameraRendering": "passed",
            "source": "generated live panels and supplied-video import; explicit inference fixture, not physical camera",
            "videoWaitsForWarmup": True,
            "nativeVideoIndependentOfSlowInference": True,
            "transparentOverlay": True,
            "aspectRatioPreserved": True,
            "compatibilityColorsPreserved": True,
            "stopReleasesTracksAndRequests": True,
            "deviceSwitchReleasesOldTracks": True,
            "pageErrors": errors,
            "physicalWindowsCameraVerified": False,
        }


def main():
    with tempfile.TemporaryDirectory(prefix="camera-render-check-") as temp:
        service = DeviceService(Path(temp) / "db")
        client = Mock()
        client.is_connected.return_value = False
        handler = protect(combined_handler(service, Monitor(client)), service)
        server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
        worker = threading.Thread(target=server.serve_forever)
        worker.start()
        try:
            print(
                json.dumps(
                    asyncio.run(check("http://127.0.0.1:" + str(server.server_port))),
                    ensure_ascii=False,
                )
            )
        finally:
            handler.streams.shutdown()
            server.shutdown()
            worker.join()
            server.server_close()
            service.db.close()


if __name__ == "__main__":
    main()
