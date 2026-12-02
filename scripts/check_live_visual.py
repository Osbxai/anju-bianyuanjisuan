"""Opt-in real multimodal HTTP/tool-loop check using a generated in-memory image.

Requires configured agent and vision models. Uses disposable state, no IM sends,
no camera capture and no raw image files. Run with the optional vision environment.
"""

import io
import json
import os
import secrets
import sys
import tempfile
import threading
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest.mock import Mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import requests
from PIL import Image, ImageDraw, ImageFont

from device_agent.auth import protect
from device_agent.config import RuntimeConfigStore, load_local_env
from device_agent.device_service import DeviceService
from gateway import combined_handler
from mqtt_dashboard import Monitor


def main():
    load_local_env()
    # Read configured model credentials, but never copy operator permissions/state
    # into the disposable HTTP fixture or print any credential.
    home = Path(
        os.environ.get("DEVICE_AGENT_HOME", Path(__file__).resolve().parents[1] / ".device_agent")
    )
    model = RuntimeConfigStore(home).snapshot().get("models", {}).get("vision", {})
    for suffix, field in (("BASE_URL", "baseUrl"), ("NAME", "model"), ("API_KEY", "apiKey")):
        if model.get(field):
            os.environ.setdefault("VISION_MODEL_" + suffix, model[field])
    challenge = "".join(secrets.choice("23456789ABCDEFGHJKLMNPRSTUVWXYZ") for _ in range(6))
    image = Image.new("RGB", (800, 400), "white")
    draw = ImageDraw.Draw(image)
    draw.rectangle((30, 30, 370, 150), fill="red")
    draw.rectangle((430, 30, 770, 150), fill="blue")
    font = ImageFont.truetype("/System/Library/Fonts/Supplemental/Arial.ttf", 100)
    draw.text((150, 220), challenge, font=font, fill="black")
    buffer = io.BytesIO()
    image.save(buffer, format="PNG")
    with tempfile.TemporaryDirectory(prefix="care-live-vision-") as temp:
        service = DeviceService(Path(temp) / "db")
        client = Mock()
        client.is_connected.return_value = False
        handler = protect(combined_handler(service, Monitor(client)), service)
        handler.settings.update(
            {"permissions": {"tools": ["inspect_device", "inspect_visual_context"]}},
            handler.settings.revision,
        )
        server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
        worker = threading.Thread(target=server.serve_forever)
        worker.start()
        base = "http://127.0.0.1:" + str(server.server_port)
        session = requests.Session()
        session.headers["Origin"] = base
        try:
            response = session.post(
                base + "/api/auth/setup",
                data={"username": "vision-check", "password": secrets.token_urlsafe(24)},
                allow_redirects=False,
                timeout=10,
            )
            assert response.status_code == 303
            response = session.post(
                base + "/api/products",
                json={
                    "id": "vision-check",
                    "deviceSpec": {
                        "name": "只读图片验收",
                        "description": "",
                        "commands": {},
                        "properties": {},
                        "events": {},
                    },
                },
                timeout=10,
            )
            assert response.status_code == 201
            response = session.post(
                base + "/api/products/vision-check/devices", json={"id": "fixture"}, timeout=10
            )
            assert response.status_code == 201
            response = session.post(
                base + "/api/vision/frames",
                data=buffer.getvalue(),
                headers={"Content-Type": "image/png"},
                timeout=10,
            )
            assert response.status_code == 201
            frame = response.json()
            response = session.post(
                base + "/api/chat",
                json={
                    "productId": "vision-check",
                    "deviceId": "fixture",
                    "message": "请先调用inspect_visual_context分析所附图片，读出图片下方的六位字符，并说明上方左右两个矩形各是什么颜色。字符只能从图片读取，不得猜测。此回合只读，不操作任何设备。",
                    "visionRefs": [{"frameId": frame["id"]}],
                    "stream": False,
                },
                timeout=180,
            )
            assert response.status_code == 200
            result = response.json()
            assert result["status"] == "completed", result.get("error")
            assert challenge in result["content"], "Image-only challenge was not read correctly"
            tools = [event for event in result["events"] if event["type"] == "tool_result"]
            assert any("analysis" in json.dumps(event) for event in tools)
            assert session.get(base + "/api/vision/frames", timeout=10).json()["frames"] == []
            assert "data:image" not in json.dumps(result)
            for row in service.db.execute("SELECT body FROM agent_messages"):
                assert "data:image" not in row[0]
            browser_verified = False
            if "--browser" in sys.argv:
                from playwright.sync_api import sync_playwright

                # A fresh image-only challenge prevents reusing the first answer.
                challenge = "".join(
                    secrets.choice("23456789ABCDEFGHJKLMNPRSTUVWXYZ") for _ in range(6)
                )
                draw.rectangle((0, 180, 799, 399), fill="white")
                draw.text((150, 220), challenge, font=font, fill="black")
                browser_image = io.BytesIO()
                image.save(browser_image, format="PNG")
                with sync_playwright() as runner:
                    browser = runner.chromium.launch(
                        executable_path="/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
                        headless=True,
                        args=["--disable-gpu"],
                    )
                    context = browser.new_context(viewport={"width": 1440, "height": 1000})
                    context.add_cookies(
                        [
                            {"name": key, "value": value, "url": base}
                            for key, value in session.cookies.items()
                        ]
                    )
                    page = context.new_page()
                    page.goto(base + "/manage")
                    page.wait_for_function("document.querySelector('#device').value === 'fixture'")
                    page.get_by_text("附加图片进行视觉分析", exact=True).click()
                    page.locator("#vision-image").set_input_files(
                        {
                            "name": "generated-challenge.png",
                            "mimeType": "image/png",
                            "buffer": browser_image.getvalue(),
                        }
                    )
                    page.click("#vision-upload")
                    page.wait_for_function(
                        "document.querySelector('#vision-state').textContent.includes('已暂存1张')"
                    )
                    page.fill(
                        "#message",
                        "请调用inspect_visual_context读取新图片下方的六位字符，以及上方左右色块的颜色。只根据本轮新图片回答，不复用历史字符。",
                    )
                    page.click("#chat")
                    page.wait_for_function(
                        "expected => document.querySelector('#answer').textContent.includes(expected)",
                        arg=challenge,
                        timeout=180000,
                    )
                    page.wait_for_function(
                        "document.querySelector('#vision-state').textContent.includes('图片已清除')"
                    )
                    assert context.request.get(base + "/api/vision/frames").json()["frames"] == []
                    page.screenshot(path="evidence/console-live-vision.png", full_page=True)
                    browser.close()
                    browser_verified = True
            print(
                json.dumps(
                    {
                        "liveVisualModel": "passed",
                        "realAgentToolLoop": True,
                        "imageOnlyRandomChallengeMatched": True,
                        "analysis": result["content"],
                        "frameStoreEmptyAfterTurn": True,
                        "rawImagePersisted": False,
                        "deviceEffects": False,
                        "operatorStateModified": False,
                        "browserLiveModelAndCleanupVerified": browser_verified,
                        "toolPolicy": ["inspect_device", "inspect_visual_context"],
                    },
                    ensure_ascii=False,
                )
            )
        finally:
            handler.streams.shutdown()
            server.shutdown()
            worker.join()
            server.server_close()
            session.close()
            service.db.close()


if __name__ == "__main__":
    main()
