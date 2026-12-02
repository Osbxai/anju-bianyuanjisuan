"""Smoke-test the distributed gateway with a disposable account and database."""

import hashlib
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

ROOT = Path(__file__).resolve().parents[1]


def main():
    mqtt_host = os.environ.get("MQTT_TEST_HOST", "127.0.0.1")
    mqtt_port = int(os.environ.get("MQTT_TEST_PORT", "21885"))
    pid = "release-" + secrets.token_hex(6)
    archive = ROOT / "dist/edge-eldercare.pyz"
    manifest = json.loads((archive.parent / "manifest.json").read_text(encoding="utf-8"))
    target = manifest["native"] if "--native" in sys.argv[1:] else manifest
    archive = archive.parent / target["artifact"]
    with archive.open("rb") as stream:
        assert hashlib.file_digest(stream, "sha256").hexdigest() == target["sha256"]
    launch = [str(archive)] if "--native" in sys.argv[1:] else [sys.executable, str(archive)]
    version = subprocess.check_output([*launch, "--version"], text=True).strip()
    assert version == "edge-eldercare " + manifest["version"]
    assets = json.loads(subprocess.check_output([*launch, "--check-assets"], text=True))
    assert assets["status"] == "passed"
    for name, digest in assets["resourceSha256"].items():
        assert manifest["files"][name] == digest
    with tempfile.TemporaryDirectory() as tmp:
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
        process = subprocess.Popen(
            [*launch, "--port", str(port), "--mqtt-host", mqtt_host, "--mqtt-port", str(mqtt_port)],
            cwd=tmp,
            stdout=subprocess.DEVNULL,
            creationflags=subprocess.CREATE_NEW_PROCESS_GROUP if os.name == "nt" else 0,
            env={
                **os.environ,
                "EDGE_CARE_ENV_FILE": str(Path(tmp) / "absent.env"),
                "DEVICE_AGENT_HOME": str(Path(tmp) / "state"),
                "EDGE_CARE_STATE_DIR": str(Path(tmp) / "state"),
                "HTTP_TLS_ENABLED": "false",
                "VOICE_TLS_ENABLED": "false",
                "TELEGRAM_BOT_TOKEN": "",
                "FEISHU_APP_ID": "",
                "FEISHU_APP_SECRET": "",
                "DATABASE_DRIVER": "sqlite",
            },
        )
        cookie = ""
        sdk = None

        def request(method, path, data=None, expected=200):
            connection = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
            try:
                body = (
                    data
                    if isinstance(data, str)
                    else json.dumps(data)
                    if data is not None
                    else None
                )
                connection.request(method, path, body, {"Cookie": cookie})
                response = connection.getresponse()
                content = response.read()
                assert response.status == expected, (path, response.status, content[:200])
                return response, content
            finally:
                connection.close()

        try:
            for _ in range(600):
                if process.poll() is not None:
                    raise RuntimeError("Gateway failed to start")
                try:
                    request("GET", "/readyz")
                    break
                except OSError:
                    time.sleep(0.1)
            else:
                raise RuntimeError("Readiness timeout")
            request("GET", "/api/products", expected=401)
            reply, _ = request(
                "POST",
                "/api/auth/setup",
                urlencode({"username": "demo", "password": secrets.token_urlsafe(24)}),
                303,
            )
            cookie = reply.getheader("Set-Cookie").split(";")[0]
            request("GET", "/manage")
            request(
                "POST",
                "/api/products",
                {
                    "id": pid,
                    "deviceSpec": {
                        "name": "Lamp",
                        "description": "Demo",
                        "commands": {"light_on": {"description": "Turn on lamp", "parameters": {}}},
                        "properties": {},
                        "events": {},
                    },
                },
                201,
            )
            request("POST", f"/api/products/{pid}/devices", {"deviceId": "bedside"}, 201)
            _, bundle = request("GET", f"/api/products/{pid}/device-sdk?language=python")
            sdk_root = Path(tmp) / "sdk"
            with zipfile.ZipFile(io.BytesIO(bundle)) as archive:
                archive.extractall(sdk_root)
            sdk = subprocess.Popen(
                [
                    sys.executable,
                    str(sdk_root / "device.py"),
                    "--host",
                    mqtt_host,
                    "--port",
                    str(mqtt_port),
                    "--device",
                    "bedside",
                ],
                cwd=sdk_root,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            for _ in range(120):
                _, current = request("GET", f"/api/products/{pid}/devices/bedside/inspect")
                if json.loads(current)["device"]["status"] == "online":
                    break
                if sdk.poll() is not None:
                    raise RuntimeError("Release SDK exited before telemetry")
                time.sleep(0.1)
            else:
                raise RuntimeError("Release virtual SDK did not register with the real broker")

            request(
                "POST",
                "/api/workflows",
                {
                    "id": "assist",
                    "name": "Assist",
                    "enabled": True,
                    "trigger": {"kind": "device_event", "eventName": "request_light"},
                    "actions": [{"type": "use_command", "id": "light_on"}],
                },
                201,
            )
            event = {
                "id": "one",
                "kind": "device_event",
                "eventName": "request_light",
                "productId": pid,
                "deviceId": "bedside",
            }
            _, result = request("POST", "/api/device-events", event)
            run = json.loads(result)["runs"][0]
            assert (
                run["status"] == "completed"
                and run["steps"][0]["result"]["result"]["virtual"] is True
            )
            _, result = request("POST", "/api/device-events", event)
            assert json.loads(result)["runs"][0]["id"] == run["id"]
            for path in ("/", "/manage", "/workspace/logs"):
                _, page = request("GET", path)
                assert b'aria-current="page"' in page and b"/assets/mqtt-" in page
            _, result = request("GET", "/api/logs")
            assert {"command", "workflow"} <= {
                entry["kind"] for entry in json.loads(result)["logs"]
            }
            # Cover update/delete and scoped history through the actual distributed API.
            request("PATCH", f"/api/products/{pid}/devices/bedside", {"desiredState": {"on": True}})
            request("GET", f"/api/products/{pid}/devices/bedside/events")
            request("GET", "/api/tool-catalog")
            request("GET", "/api/skills")
            request("GET", "/metrics")
            request("GET", "/livez")
            request("GET", "/health")
            request("GET", "/api/workflows")
            request("GET", "/api/workflows/assist/runs")
            _, result = request(
                "POST",
                "/api/timers",
                {
                    "productId": pid,
                    "deviceId": "bedside",
                    "instruction": "inspect",
                    "scheduleKind": "interval",
                    "scheduleExpr": "3600s",
                },
                201,
            )
            timer = json.loads(result)["timer"]
            request("PATCH", "/api/timers/" + timer["id"], {"enabled": False})
            request("GET", "/api/timers/" + timer["id"] + "/runs")
            request("GET", "/api/timers")
            request(
                "POST",
                "/api/products",
                {
                    "id": "disposable",
                    "deviceSpec": {
                        "name": "Temporary",
                        "description": "",
                        "commands": {},
                        "properties": {},
                        "events": {},
                    },
                },
                201,
            )
            request("POST", "/api/products/disposable/devices", {"deviceId": "temporary"}, 201)
            request(
                "PATCH",
                "/api/products/disposable",
                {
                    "deviceSpec": {
                        "name": "Updated",
                        "description": "",
                        "commands": {},
                        "properties": {},
                        "events": {},
                    }
                },
            )
            request("DELETE", "/api/products/disposable/devices/temporary")
            request("DELETE", "/api/products/disposable")
            request("GET", "/api/products/disposable", expected=404)
            request("POST", "/api/auth/logout", expected=303)
            request("GET", "/api/products", expected=401)
            print(
                json.dumps(
                    {
                        "release": "passed",
                        "artifact": target["artifact"],
                        "version": manifest["version"],
                        "sha256Verified": True,
                        "resourceHashesVerified": True,
                        "realMqtt": True,
                        "virtualSdk": True,
                        "workflowReceipt": "succeeded",
                        "crudAuthTimersProbes": True,
                        "physicalExecutionVerified": False,
                    }
                )
            )
        finally:
            if sdk is not None and sdk.poll() is None:
                sdk.terminate()
                sdk.wait(timeout=10)
            import paho.mqtt.client as mqtt

            cleanup = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2)
            try:
                cleanup.connect(mqtt_host, mqtt_port)
                cleanup.loop_start()
                cleanup.publish(
                    "device-agent/" + pid + "/device/bedside/in", b"", qos=1, retain=True
                ).wait_for_publish(timeout=3)
            except Exception:
                # A failed transport must not leave the gateway process or its database open.
                pass
            finally:
                cleanup.disconnect()
                cleanup.loop_stop()
            if process.poll() is None:
                process.send_signal(signal.CTRL_BREAK_EVENT if os.name == "nt" else signal.SIGTERM)
                process.wait(timeout=35)
            assert process.returncode == 0, "Release did not stop cleanly"


if __name__ == "__main__":
    main()
