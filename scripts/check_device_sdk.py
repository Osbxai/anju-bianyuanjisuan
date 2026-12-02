"""Execute the generated virtual SDK against a real Broker, using disposable state."""

import argparse
import io
import json
import signal
import subprocess
import sys
import tempfile
import threading
import time
import zipfile
from pathlib import Path
from uuid import uuid4

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import paho.mqtt.client as mqtt

from device_agent.automation import Automation
from device_agent.device_sdk import generate_sdk
from device_agent.device_service import DeviceService
from device_agent.mqtt_provider import MqttProvider


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=21885)
    parser.add_argument(
        "--language", choices=["python", "nodejs", "bun", "c", "all"], default="python"
    )
    args = parser.parse_args()
    if args.language == "all":
        for language in ("python", "nodejs", "bun", "c"):
            subprocess.run(
                [sys.executable, __file__, "--port", str(args.port), "--language", language],
                check=True,
            )
        return
    pid = "sdk-" + uuid4().hex[:12]
    did = "sdk-device"
    service = DeviceService(":memory:")
    spec = json.loads(
        (Path(__file__).resolve().parents[1] / "examples/care-lamp.device-spec.json").read_text(
            encoding="utf-8"
        )
    )
    service.create_product({"id": pid, "deviceSpec": spec})
    client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2)
    provider = MqttProvider(service, client, Automation(service, None))
    ready = threading.Event()
    subscriptions = []
    client.on_connect = lambda *unused: provider.subscribe()

    def subscribed(c, u, mid, reasons, properties):
        subscriptions.append(mid)
        if len(subscriptions) >= 4:
            ready.set()

    client.on_subscribe = subscribed
    client.on_message = lambda c, u, message: provider.receive(message.topic, message.payload)
    process = None
    try:
        client.connect("127.0.0.1", args.port)
        client.loop_start()
        if not ready.wait(5):
            raise TimeoutError("Subscriptions not ready")
        with tempfile.TemporaryDirectory() as temp:
            with zipfile.ZipFile(io.BytesIO(generate_sdk(pid, spec, args.language))) as archive:
                archive.extractall(temp)
            if args.language in ("nodejs", "bun"):
                install = subprocess.run(
                    ["bun", "install", "--ignore-scripts"], cwd=temp, capture_output=True, text=True
                )
                if install.returncode:
                    raise RuntimeError("SDK dependency install failed: " + install.stderr[-1000:])
                command = [
                    "node" if args.language == "nodejs" else "bun",
                    "device.mjs",
                    "--port",
                    str(args.port),
                    "--device",
                    did,
                ]
            elif args.language == "c":
                for command in (
                    ["cmake", "-S", temp, "-B", str(Path(temp) / "build")],
                    ["cmake", "--build", str(Path(temp) / "build")],
                ):
                    build = subprocess.run(command, cwd=temp, capture_output=True, text=True)
                    if build.returncode:
                        raise RuntimeError("C SDK build failed: " + build.stderr[-1500:])
                command = [str(Path(temp) / "build/device"), "127.0.0.1", str(args.port), did]
            else:
                command = [sys.executable, "device.py", "--port", str(args.port), "--device", did]
            process = subprocess.Popen(
                command, cwd=temp, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL
            )
            deadline = time.monotonic() + 10
            while time.monotonic() < deadline:
                if process.poll() is not None:
                    raise RuntimeError("Generated SDK exited")
                try:
                    if service.inspect(pid, did)["state"].get("temperature") == 25:
                        break
                except ValueError:
                    pass
                time.sleep(0.05)
            else:
                raise TimeoutError("SDK telemetry unavailable")
            result = service.command(
                pid,
                did,
                {"id": "set_light", "input": {"on": True}},
                "sdk-command",
                provider.execute,
            )
            assert (
                result["status"] == "succeeded" and service.inspect(pid, did)["state"]["on"] is True
            )
            from device_agent.device_jobs import DeviceJobs

            jobs = DeviceJobs(service, lambda: provider.execute)
            approval = jobs.request(pid, did, {"jobId": "signal_test"}, "sdk-job")
            assert approval["status"] == "pending"
            job = jobs.decide(approval["approvalId"], True)
            assert job["status"] == "completed" and job["result"]["completedSteps"] == 2
            print(
                json.dumps(
                    {
                        "sdk": "generated standalone " + args.language + " SDK",
                        "telemetry": "real MQTT",
                        "commandStatus": result["status"],
                        "approvedJobStatus": job["status"],
                        "approvedJobSteps": job["result"]["completedSteps"],
                        "states": [row["state"] for row in result["states"]],
                        "virtualDevice": True,
                        "physicalExecutionVerified": False,
                    }
                )
            )
            process.send_signal(signal.SIGINT)
            process.wait(timeout=10)
            process = None
    finally:
        if process is not None and process.poll() is None:
            process.terminate()
            process.wait(timeout=10)
        if client.is_connected():
            client.publish(
                "device-agent/" + pid + "/device/" + did + "/in", b"", qos=1, retain=True
            ).wait_for_publish(timeout=3)
        client.disconnect()
        client.loop_stop()
        service.db.close()


if __name__ == "__main__":
    main()
