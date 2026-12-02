"""Real cloud API + independent worker integration. Uses a supplied test PostgreSQL."""

import http.client
import json
import os
import secrets
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from urllib.parse import urlencode

ROOT = Path(__file__).resolve().parents[1]


def main():
    processes = []
    with tempfile.TemporaryDirectory() as temp:
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
        env = dict(os.environ, DATABASE_DRIVER="postgres", PYTHONDONTWRITEBYTECODE="1")
        db = Path(temp) / "devices.sqlite"
        cookie = ""

        def request(method, path, data=None):
            connection = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
            body = data if isinstance(data, str) else json.dumps(data) if data is not None else None
            try:
                connection.request(
                    method,
                    path,
                    body,
                    {"Cookie": cookie, "Idempotency-Key": "acceptance-" + str(port)},
                )
                response = connection.getresponse()
                raw = response.read()
                assert response.status in (200, 201, 202, 303), (response.status, raw[:200])
                return response, json.loads(
                    raw
                ) if raw and "application/json" in response.getheader("Content-Type", "") else None
            finally:
                connection.close()

        try:
            processes.append(
                subprocess.Popen(
                    [
                        sys.executable,
                        str(ROOT / "gateway.py"),
                        "--role",
                        "cloud-api",
                        "--db",
                        str(db),
                        "--port",
                        str(port),
                    ],
                    env=env,
                    stdout=subprocess.DEVNULL,
                    cwd=ROOT,
                )
            )
            for _ in range(100):
                try:
                    request("GET", "/readyz")
                    break
                except OSError:
                    time.sleep(0.1)
            else:
                raise RuntimeError("API readiness timeout")
            response, _ = request(
                "POST",
                "/api/auth/setup",
                urlencode({"username": "test", "password": secrets.token_urlsafe(24)}),
            )
            cookie = response.getheader("Set-Cookie").split(";")[0]
            request(
                "POST",
                "/api/products",
                {
                    "id": "p",
                    "deviceSpec": {
                        "name": "Monitor",
                        "description": "",
                        "commands": {},
                        "properties": {},
                        "events": {},
                    },
                },
            )
            request("POST", "/api/products/p/devices", {"id": "d"})
            processes.append(
                subprocess.Popen(
                    [
                        sys.executable,
                        str(ROOT / "scripts/start_cloud_worker.py"),
                        "--device-db",
                        str(db),
                    ],
                    env=env,
                    stdout=subprocess.DEVNULL,
                    cwd=ROOT,
                )
            )
            _, run = request(
                "POST",
                "/api/cloud/runs",
                {
                    "productId": "p",
                    "deviceId": "d",
                    "message": "调用 inspect_device 并简短回复设备状态。",
                },
            )
            request("GET", "/manage")
            for _ in range(60):
                _, result = request("GET", "/api/cloud/runs/" + run["id"])
                if result["status"] in ("failed", "completed"):
                    break
                time.sleep(1)
            assert result["status"] == "completed", result.get("result")
            assert any(e.get("name") == "inspect_device" for e in result["result"]["events"])
            definition = {
                "name": "Sequential review",
                "steps": [
                    {
                        "id": "observe",
                        "productId": "p",
                        "deviceId": "d",
                        "message": "调用 inspect_device，简短回复。",
                    },
                    {
                        "id": "review",
                        "requires": ["observe"],
                        "productId": "p",
                        "deviceId": "d",
                        "message": "调用 inspect_device，说明数据是否充分。",
                    },
                ],
            }
            request("POST", "/api/cloud/scenes/review", {"revision": 0, "definition": definition})
            _, scene = request("POST", "/api/cloud/scenes/review/runs", {})
            for _ in range(100):
                _, scene = request("GET", "/api/cloud/scene-runs/" + scene["id"])
                if scene["status"] in ("completed", "failed"):
                    break
                time.sleep(1)
            assert scene["status"] == "completed", scene
            assert set(scene["steps"]) == {"observe", "review"}
            assert all(step["status"] == "completed" for step in scene["steps"].values())
            print("PASS two-stage PostgreSQL scene, background scheduling and independent worker")
            print(
                "PASS authenticated HTTP submission, PostgreSQL, independent worker, live model and result retrieval"
            )
        finally:
            for process in processes:
                process.terminate()
            for process in processes:
                process.wait(timeout=40)


if __name__ == "__main__":
    main()
