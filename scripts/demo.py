"""Start/check the local demo; stop only processes created by this launcher."""

import argparse
import json
import os
from pathlib import Path
import shutil
import signal
import socket
import subprocess
import sys
import time
from urllib.request import urlopen
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[1]


def reachable(host, port):
    try:
        with socket.create_connection((host, port), timeout=0.5):
            return True
    except OSError:
        return False


def gateway_ready(base):
    """HTTP readiness alone does not certify the local device control path."""
    try:
        with urlopen(base + "/readyz", timeout=1) as reply:
            if reply.status != 200:
                return False
        with urlopen(base + "/health", timeout=1) as reply:
            health = json.load(reply)
        return (
            health.get("status") == "ok"
            and health.get("checks", {}).get("database", {}).get("ready") is True
            and health.get("checks", {}).get("mqtt", {}).get("connected") is True
        )
    except (OSError, ValueError, TypeError):
        return False


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--check", action="store_true", help="Check prerequisites without starting services"
    )
    parser.add_argument(
        "--python", default=sys.executable, help="Interpreter with the project dependencies"
    )
    parser.add_argument("--port", type=int, default=3010)
    parser.add_argument("--mqtt-port", type=int, default=21885)
    parser.add_argument(
        "--broker", action="store_true", help="Start a temporary Docker EMQX if the port is free"
    )
    parser.add_argument(
        "--video", type=Path, help="Optional existing video; uses real CPU pose inference"
    )
    parser.add_argument("--state-dir", type=Path, default=ROOT / ".device_agent")
    parser.add_argument(
        "--with-im", action="store_true", help="Explicitly enable configured IM channels"
    )
    args = parser.parse_args()
    if not 1 <= args.port <= 65534 or not 1 <= args.mqtt_port <= 65535:
        parser.error("Invalid HTTP or MQTT port")
    if len({args.port, args.port + 1, args.mqtt_port}) != 3:
        parser.error("HTTP, voice and MQTT ports must differ")
    if args.video and not args.video.is_file():
        parser.error("Video file does not exist")
    code = "import importlib.util,json; names=['paho','websockets','cryptography','psycopg','authlib']; "
    if args.video:
        code += "names += ['cv2','ultralytics']; "
    code += "print(json.dumps([n for n in names if importlib.util.find_spec(n) is None]))"
    try:
        missing = json.loads(subprocess.check_output([args.python, "-c", code], text=True))
    except (OSError, subprocess.CalledProcessError):
        parser.error("Python cannot run; use --python to select the prepared environment")
    if missing:
        parser.error("Missing dependencies: " + ", ".join(missing) + "; see 源码运行说明.md")
    model = ROOT / "models/yolo11n-pose.pt"
    if args.video and not model.is_file():
        parser.error("Local pose model is missing")
    broker_online = reachable("127.0.0.1", args.mqtt_port)
    report = {
        "python": args.python,
        "dependencies": "ready",
        "httpPortFree": not reachable("127.0.0.1", args.port),
        "voicePortFree": not reachable("127.0.0.1", args.port + 1),
        "brokerReachable": broker_online,
        "brokerProbe": "TCP only; startup also waits for the gateway MQTT handshake",
        "dockerAvailable": bool(shutil.which("docker")),
        "poseModelAvailable": model.is_file(),
        "imEnabledByLauncher": args.with_im,
    }
    print(json.dumps(report, ensure_ascii=False, indent=2), flush=True)
    if args.check:
        return
    if not report["httpPortFree"] or not report["voicePortFree"]:
        parser.error("HTTP or voice port is occupied; stop that service or choose --port")
    if not broker_online and not args.broker:
        parser.error("Broker is not reachable; start it first or add --broker (requires Docker)")
    if not broker_online and not shutil.which("docker"):
        parser.error("Docker executable is unavailable; use an existing MQTT Broker")
    children, logs, container = [], [], None
    state = args.state_dir.resolve()
    logdir = state / "demo-logs"
    logdir.mkdir(parents=True, exist_ok=True)
    env = {
        **os.environ,
        "DEVICE_AGENT_HOME": str(state),
        "EDGE_CARE_STATE_DIR": str(state),
        "PYTHONDONTWRITEBYTECODE": "1",
    }
    if not args.with_im:
        env.update(
            FEISHU_APP_ID="", FEISHU_APP_SECRET="", TELEGRAM_BOT_TOKEN="", DINGTALK_CLIENT_ID=""
        )

    def start(name, command):
        log = (logdir / (name + ".log")).open("w", encoding="utf-8")
        logs.append(log)
        process = subprocess.Popen(
            [args.python, "-u", *command],
            cwd=ROOT,
            env=env,
            stdout=log,
            stderr=subprocess.STDOUT,
            creationflags=subprocess.CREATE_NEW_PROCESS_GROUP if os.name == "nt" else 0,
        )
        children.append((name, process))
        return process

    try:
        if not broker_online:
            container = "edge-care-demo-" + uuid4().hex[:10]
            subprocess.run(
                [
                    "docker",
                    "run",
                    "--rm",
                    "-d",
                    "--name",
                    container,
                    "-p",
                    f"127.0.0.1:{args.mqtt_port}:1883",
                    "emqx/emqx:5.8.8",
                ],
                check=True,
            )
            deadline = time.monotonic() + 120
            while not reachable("127.0.0.1", args.mqtt_port):
                if time.monotonic() >= deadline:
                    raise RuntimeError("EMQX startup timeout")
                time.sleep(0.5)
        start(
            "edge",
            [
                "mqtt_edge.py",
                "edge",
                "--host",
                "127.0.0.1",
                "--port",
                str(args.mqtt_port),
                "--node",
                "demo-edge",
                "--db",
                str(state / "demo-edge.sqlite"),
            ],
        )
        start(
            "actuator",
            [
                "mqtt_edge.py",
                "actuator",
                "--host",
                "127.0.0.1",
                "--port",
                str(args.mqtt_port),
                "--node",
                "demo-actuator",
                "--db",
                str(state / "demo-actuator.sqlite"),
            ],
        )
        start(
            "gateway",
            [
                "gateway.py",
                "--port",
                str(args.port),
                "--mqtt-host",
                "127.0.0.1",
                "--mqtt-port",
                str(args.mqtt_port),
            ],
        )
        # A cold Docker/EMQX start can take longer than the MQTT handshake window.
        deadline = time.monotonic() + 90
        while True:
            for name, process in children:
                if process.poll() is not None:
                    raise RuntimeError(name + " exited; inspect " + str(logdir / (name + ".log")))
            if gateway_ready(f"http://127.0.0.1:{args.port}"):
                break
            if time.monotonic() >= deadline:
                raise RuntimeError(
                    "Gateway/MQTT readiness timeout after 90s; inspect demo-logs/gateway.log"
                )
            time.sleep(0.2)
        if args.video:
            start(
                "video",
                [
                    "mqtt_vision.py",
                    "--video",
                    str(args.video.resolve()),
                    "--pose-model",
                    str(model),
                    "--host",
                    "127.0.0.1",
                    "--port",
                    str(args.mqtt_port),
                    "--room",
                    "browser-camera",
                    "--db",
                    str(state / "demo-video.sqlite"),
                    "--interval",
                    "0.1",
                ],
            )
        print(
            f"Demo ready: http://127.0.0.1:{args.port} ; first visit: create local account.\n"
            f"Logs: {logdir}\nVirtual actuator; Ctrl+C stops this demo. "
            "AI review requires your model settings. Video publishing uses processing time, not media time.",
            flush=True,
        )
        while True:
            for name, process in children:
                code = process.poll()
                if code is not None and (name != "video" or code != 0):
                    raise RuntimeError(
                        f"{name} exited ({code}); inspect {logdir / (name + '.log')}"
                    )
            time.sleep(0.5)
    except KeyboardInterrupt:
        pass
    finally:
        for _, process in reversed(children):
            if process.poll() is None:
                process.send_signal(signal.CTRL_BREAK_EVENT if os.name == "nt" else signal.SIGTERM)
        for _, process in reversed(children):
            try:
                process.wait(timeout=40)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()
        for log in logs:
            log.close()
        if container:
            subprocess.run(
                ["docker", "rm", "-f", container],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                check=False,
            )


if __name__ == "__main__":
    main()
