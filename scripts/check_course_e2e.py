"""Teacher scenes 1-7 against source, real model/Broker and generated virtual device.
Scene 8 (release packaging) is deliberately excluded until source sign-off.
"""

import http.client
import io
import json
import os
import secrets
import signal
import socket
import subprocess
import sys
import tempfile
import time
import zipfile
from pathlib import Path
from urllib.parse import urlencode
from uuid import uuid4

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from device_agent.config import load_local_env

ROOT = Path(__file__).resolve().parents[1]


def main():
    load_local_env()
    with tempfile.TemporaryDirectory() as temp:
        root = Path(temp)
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
        env = {
            key: value
            for key, value in os.environ.items()
            if not key.startswith(("FEISHU_", "TELEGRAM_", "DINGTALK_"))
        }
        env.update(
            EDGE_CARE_STATE_DIR=temp,
            DEVICE_AGENT_HOME=temp,
            EDGE_CARE_ENV_FILE=str(root / "absent.env"),
            DATABASE_DRIVER="sqlite",
            HTTP_TLS_ENABLED="false",
            VOICE_TLS_ENABLED="false",
        )
        log = (root / "gateway.log").open("w", encoding="utf-8")
        gateway = subprocess.Popen(
            [sys.executable, str(ROOT / "gateway.py"), "--port", str(port), "--mqtt-port", "21885"],
            cwd=temp,
            env=env,
            stdout=log,
            stderr=log,
        )
        sdk = None
        cookie = ""
        pid = "e2e-" + uuid4().hex[:10]
        did = "virtual-room"

        def request(method, path, data=None, expected=200):
            connection = http.client.HTTPConnection("127.0.0.1", port, timeout=45)
            try:
                connection.request(
                    method,
                    path,
                    json.dumps(data) if isinstance(data, dict) else data,
                    {
                        "Cookie": cookie,
                        "Content-Type": "application/json"
                        if isinstance(data, dict)
                        else "application/x-www-form-urlencoded",
                        "Idempotency-Key": uuid4().hex,
                    },
                )
                reply = connection.getresponse()
                raw = reply.read()
                assert reply.status == expected, (path, reply.status, raw[:180])
                return reply, json.loads(raw) if raw and reply.getheader(
                    "Content-Type", ""
                ).startswith("application/json") else raw
            finally:
                connection.close()

        def wait_for(operation, predicate, seconds):
            deadline = time.monotonic() + seconds
            while time.monotonic() < deadline:
                if gateway.poll() is not None:
                    raise RuntimeError("Source gateway exited")
                try:
                    value = operation()
                    if predicate(value):
                        return value
                except (ConnectionError, OSError):
                    pass
                time.sleep(0.25)
            raise TimeoutError("Expected state was not observed")

        try:
            wait_for(
                lambda: request("GET", "/readyz")[1],
                lambda value: value["checks"]["database"]["ready"],
                10,
            )
            response, _ = request(
                "POST",
                "/api/auth/setup",
                urlencode({"username": "course-fixture", "password": secrets.token_urlsafe(24)}),
                303,
            )
            cookie = response.getheader("Set-Cookie").split(";")[0]
            spec = json.loads(
                (ROOT / "examples/care-lamp.device-spec.json").read_text(encoding="utf-8")
            )
            request("POST", "/api/products", {"id": pid, "deviceSpec": spec}, 201)
            request("POST", f"/api/products/{pid}/devices", {"deviceId": did}, 201)
            _, archive = request("GET", f"/api/products/{pid}/device-sdk")
            with zipfile.ZipFile(io.BytesIO(archive)) as generated:
                generated.extractall(root / "sdk")
            sdk = subprocess.Popen(
                [sys.executable, str(root / "sdk/device.py"), "--port", "21885", "--device", did],
                stdout=log,
                stderr=log,
            )
            device_path = f"/api/products/{pid}/devices/{did}"
            wait_for(
                lambda: request("GET", device_path + "/inspect")[1],
                lambda value: value["device"]["status"] == "online",
                12,
            )
            _, receipt = request(
                "POST", device_path + "/commands", {"id": "set_light", "input": {"on": True}}
            )
            assert receipt["status"] == "succeeded"
            _, stream = request(
                "POST",
                "/api/chat",
                {
                    "productId": pid,
                    "deviceId": did,
                    "sessionId": "source-e2e",
                    "message": "调用 inspect_device，简短说明虚拟设备当前状态。",
                    "stream": True,
                },
            )
            assert b"event: complete" in stream and b"event: tool_result" in stream
            rule = {
                "id": "check-temperature",
                "name": "Virtual fixture threshold",
                "enabled": True,
                "productId": pid,
                "trigger": {"kind": "telemetry", "deviceId": did},
                "conditions": [{"path": "payload.temperature", "op": "gte", "value": 25}],
                "actions": [
                    {"type": "log_event", "message": "virtual telemetry {{payload.temperature}}"}
                ],
            }
            request("POST", "/api/workflows", rule, 201)
            wait_for(
                lambda: request("GET", "/api/workflows/check-temperature/runs")[1]["runs"],
                lambda value: bool(value) and value[0]["status"] == "completed",
                12,
            )
            start = time.monotonic()
            _, created = request(
                "POST",
                "/api/timers",
                {
                    "productId": pid,
                    "deviceId": did,
                    "instruction": "只调用 inspect_device 读取虚拟设备，再简短报告。",
                    "scheduleKind": "interval",
                    "scheduleExpr": "60s",
                    "timezone": "Asia/Shanghai",
                },
                201,
            )
            timer = created["timer"]["id"]
            history = wait_for(
                lambda: request("GET", "/api/timers/" + timer + "/runs")[1]["runs"],
                lambda value: bool(value) and value[0]["status"] == "completed",
                95,
            )
            elapsed = round(time.monotonic() - start, 2)
            assert elapsed >= 59
            request("PATCH", "/api/timers/" + timer, {"enabled": False})
            print(
                json.dumps(
                    {
                        "teacherSourceScenes": [1, 2, 3, 4, 5, 6, 7],
                        "status": "passed",
                        "sourceGatewayProcess": True,
                        "generatedSdk": True,
                        "broker": "real EMQX TCP",
                        "model": "live configured model",
                        "device": "virtual",
                        "physicalExecutionVerified": False,
                        "timerWallSeconds": elapsed,
                        "timerRunStatus": history[0]["status"],
                        "packaging": "not invoked",
                        "operatorStateModified": False,
                    }
                )
            )
        finally:
            if sdk is not None and sdk.poll() is None:
                sdk.send_signal(signal.SIGINT)
                sdk.wait(timeout=10)
            if gateway.poll() is None:
                gateway.send_signal(signal.SIGTERM)
                gateway.wait(timeout=45)
            log.close()
            import paho.mqtt.client as mqtt

            client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2)
            try:
                client.connect("127.0.0.1", 21885)
                client.loop_start()
                client.publish(
                    "device-agent/" + pid + "/device/" + did + "/in", b"", qos=1, retain=True
                ).wait_for_publish(timeout=3)
            finally:
                client.disconnect()
                client.loop_stop()


if __name__ == "__main__":
    main()
