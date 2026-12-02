"""Loopback MQTT evidence panel, explicit feedback only; no fabricated outcomes."""

import argparse
import gzip
import hashlib
import json
import os
import subprocess
import sys
import threading
import time
from collections import deque
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from uuid import uuid4

import paho.mqtt.client as mqtt

ROOT = Path(__file__).resolve().parent


class Monitor:
    def __init__(self, client, host="localhost", port=1883):
        self.client = client
        self.host, self.port = host, port
        from browser_vision import BrowserVision

        self.browser_vision = BrowserVision()
        self.replay_status = "idle"
        self.replay_error = None
        self.lock = threading.Lock()
        self.events = deque(maxlen=300)
        self.nodes = {}
        self.waiting = {}

    def receive(self, topic, payload):
        data = json.loads(payload)
        if not isinstance(data, dict):
            return
        with self.lock:
            if topic.startswith("care/nodes/"):
                self.nodes[topic.split("/")[-1]] = data
            if topic == "care/events":
                event_id = data.get("event_id")
                if data.get("transition") == "await_response":
                    self.waiting[event_id] = data
                elif data.get("transition") in (
                    "resolved",
                    "explicit_help",
                    "persistent_risk",
                    "acknowledged_followup",
                    "escalate",
                    "observation_unavailable",
                ):
                    self.waiting.pop(event_id, None)
            self.events.append({"topic": topic, "received_at": time.time(), "data": data})

    def snapshot(self):
        now = time.time()
        with self.lock:
            return {
                "connected": self.client.is_connected(),
                "replay_status": self.replay_status,
                "replay_error": self.replay_error,
                "mqtt_port": self.port,
                "events": list(self.events),
                "nodes": self.nodes.copy(),
                "waiting": [v for v in self.waiting.values() if v.get("deadline", 0) > now],
            }

    def start_replay(self):
        if not self.client.is_connected():
            raise ValueError("Broker 未连接，无法开始回放")
        with self.lock:
            if self.replay_status == "running":
                raise ValueError("回放正在运行")
            self.replay_status, self.replay_error = "running", None
        threading.Thread(target=self._replay, daemon=True).start()

    def _replay(self):
        try:
            state_dir = Path(os.environ.get("EDGE_CARE_STATE_DIR", ROOT / ".device_agent"))
            state_dir.mkdir(parents=True, exist_ok=True)
            worker = (
                "--mqtt-worker" if getattr(sys, "frozen", False) else str(ROOT / "mqtt_edge.py")
            )
            result = subprocess.run(
                [
                    sys.executable,
                    worker,
                    "replay",
                    "--host",
                    self.host,
                    "--port",
                    str(self.port),
                    "--node",
                    "dashboard-replay",
                    "--db",
                    str(state_dir / "mqtt-dashboard-replay.sqlite"),
                ],
                cwd=ROOT,
                capture_output=True,
                text=True,
                timeout=45,
            )
            with self.lock:
                self.replay_status = "complete" if result.returncode == 0 else "failed"
                self.replay_error = (
                    (result.stderr + result.stdout)[-1500:] if result.returncode else None
                )
        except (OSError, subprocess.TimeoutExpired) as exc:
            with self.lock:
                self.replay_status, self.replay_error = "failed", str(exc)

    def trigger_voice_help(self, transcript):
        from device_agent.voice_help import is_explicit_help

        if not self.client.is_connected():
            raise ValueError("Broker 未连接")
        if not is_explicit_help(transcript):
            raise ValueError("请提供明确的求助语句；否定、假设或测试语句不会自动报警")
        text = transcript.strip()
        now = time.time()
        event_id = "voice-" + uuid4().hex[:24]
        result = self.client.publish(
            "care/help",
            json.dumps(
                {
                    "event_id": event_id,
                    "room": "voice-monitor",
                    "observed_at": now,
                    "transcript": text,
                }
            ),
            qos=1,
        )
        result.wait_for_publish(timeout=3)
        if not result.is_published():
            raise RuntimeError("求助请求尚未获得Broker确认，请重试")
        return event_id

    def feedback(self, data):
        if not isinstance(data, dict) or data.get("response") not in ("safe", "help"):
            raise ValueError("无效反馈")
        with self.lock:
            pending = self.waiting.get(data.get("event_id"))
            if not pending or pending["deadline"] <= time.time():
                raise ValueError("事件不存在或已经过期")
        if not self.client.is_connected():
            raise ValueError("Broker 未连接")
        result = self.client.publish(
            "care/feedback",
            json.dumps(
                {
                    "event_id": data["event_id"],
                    "response": data["response"],
                    "source": "explicit local web input",
                }
            ),
            qos=1,
        )
        result.wait_for_publish(timeout=3)
        if not result.is_published():
            raise ValueError("Broker 尚未确认，不能视为反馈成功")


def handler_for(monitor):
    directory = ROOT / "demo_frontend"
    fingerprints = {}
    compressed = {}
    for path in directory.iterdir():
        if path.suffix in (".js", ".css", ".svg"):
            data = path.read_bytes()
            url = "/assets/" + path.stem + "-" + hashlib.sha256(data).hexdigest()[:12] + path.suffix
            fingerprints[path.name] = url
            compressed[url] = (
                data,
                gzip.compress(data),
                {".js": "text/javascript", ".css": "text/css", ".svg": "image/svg+xml"}[
                    path.suffix
                ],
            )

    class Handler(BaseHTTPRequestHandler):
        def send(
            self,
            code,
            body,
            content_type="application/json; charset=utf-8",
            cache_control="no-store",
            encoding=None,
        ):
            if code >= 400 and isinstance(body, dict):
                body = {
                    "code": {
                        400: "INVALID_REQUEST",
                        401: "UNAUTHORIZED",
                        403: "FORBIDDEN",
                        404: "NOT_FOUND",
                        405: "METHOD_NOT_ALLOWED",
                        409: "CONFLICT",
                    }.get(code, "HTTP_ERROR"),
                    **body,
                }
            allowed = body.get("allowed", ["GET"]) if isinstance(body, dict) else ["GET"]
            if not isinstance(body, bytes):
                body = json.dumps(body, ensure_ascii=False, default=str).encode()
            self.send_response(code)
            from device_agent.transport_security import request_identity

            self.send_header("X-Request-ID", request_identity(self))
            if code == 405:
                self.send_header("Allow", ", ".join(allowed))
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", cache_control)
            if encoding:
                self.send_header("Content-Encoding", encoding)
            if cache_control.startswith("public"):
                self.send_header("Vary", "Accept-Encoding")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("X-Frame-Options", "DENY")
            self.send_header("Referrer-Policy", "no-referrer")
            self.send_header("Content-Security-Policy", "frame-ancestors 'none'; base-uri 'self'")
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            path = self.path.split("?", 1)[0]
            if path in compressed:
                original, zipped, kind = compressed[path]
                accepted = self.headers.get("Accept-Encoding", "")
                qualities = {}
                for part in accepted.split(","):
                    pieces = part.strip().split(";")
                    try:
                        qualities[pieces[0]] = float(
                            next(
                                (
                                    piece.strip()[2:]
                                    for piece in pieces[1:]
                                    if piece.strip().startswith("q=")
                                ),
                                "1",
                            )
                        )
                    except ValueError:
                        qualities[pieces[0]] = 0
                use_gzip = qualities.get("gzip", qualities.get("*", 0)) > 0
                return self.send(
                    200,
                    zipped if use_gzip else original,
                    kind,
                    cache_control="public, max-age=31536000, immutable",
                    encoding="gzip" if use_gzip else None,
                )
            if path == "/api/status":
                return self.send(200, monitor.snapshot())
            assets = {
                "/camera_preview.js": ("camera_preview.js", "text/javascript"),
                "/voice_help.js": ("voice_help.js", "text/javascript"),
                "/json_editor.js": ("json_editor.js", "text/javascript"),
                "/sse.js": ("sse.js", "text/javascript"),
                "/voice.js": ("voice.js", "text/javascript"),
                "/audio_codec.js": ("audio_codec.js", "text/javascript"),
                "/workspace/logs": ("logs.html", "text/html"),
                "/logs.js": ("logs.js", "text/javascript"),
                "/manage": ("manage.html", "text/html"),
                "/manage.js": ("manage.js", "text/javascript"),
                "/": ("mqtt.html", "text/html"),
                "/mqtt.js": ("mqtt.js", "text/javascript"),
                "/mqtt.css": ("mqtt.css", "text/css"),
                "/icons.svg": ("icons.svg", "image/svg+xml"),
            }
            views = {
                "/workspace/about": "about",
                "/workspace/create": "product",
                "/workspace/devices": "product",
                "/workspace/settings": "settings",
                "/workspace/tools": "settings",
                "/workspace/workflows": "workflow",
                "/workspace/schedules": "timer",
                "/workspace/a2a": "scene",
                "/workspace/voice": "voice",
                "/workspace/monitoring": "monitor",
            }
            if path.startswith("/workspace/") and path not in views and path not in assets:
                views[path] = "monitor"
            if path in views:
                assets[path] = (
                    "mqtt.html" if views[path] == "monitor" else "manage.html",
                    "text/html",
                )
            if path not in assets:
                return self.send(404, {"error": "not found"})
            name, kind = assets[path]
            directory = ROOT / "demo_frontend"
            body = (directory / name).read_bytes()
            if kind == "text/html":
                page = {"manage.html": "manage", "logs.html": "logs", "mqtt.html": "monitor"}[name]
                navigation = (
                    (directory / "sidebar.html")
                    .read_text(encoding="utf-8")
                    .replace(f'data-page="{page}"', 'class="active" aria-current="page"')
                )
                if path in views:
                    target = {
                        "/workspace/devices": "/workspace/create",
                        "/workspace/tools": "/workspace/settings",
                        "/workspace/monitoring": "/#overview",
                    }.get(path, "/#overview" if views[path] == "monitor" else path)
                    navigation = navigation.replace(
                        'class="active" aria-current="page"', ""
                    ).replace(
                        'href="' + target + '"',
                        'class="active" aria-current="page" href="' + target + '"',
                    )
                body = body.replace(b"<!-- console-navigation -->", navigation.encode())
                titles = {
                    "product": "产品与设备",
                    "settings": "模型与权限",
                    "workflow": "工作流",
                    "timer": "定时任务",
                    "scene": "Agent 协作",
                    "voice": "语音助手",
                    "about": "关于与诊断",
                }
                if path in views and views[path] in titles:
                    body = body.replace("设备与自动化".encode(), titles[views[path]].encode())
                if path in views and views[path] != "monitor":
                    body = body.replace(
                        b"<body>", ('<body data-view="' + views[path] + '">').encode()
                    )
            if kind == "text/html":
                for filename, url in fingerprints.items():
                    body = body.replace(("/" + filename).encode(), url.encode())
            self.send(200, body, kind + "; charset=utf-8")

        def do_POST(self):
            expected = {
                f"http://localhost:{self.server.server_port}",
                f"http://127.0.0.1:{self.server.server_port}",
            }
            if self.headers.get("Origin") not in expected:
                return self.send(403, {"error": "只允许本地页面提交反馈"})
            if self.path == "/api/camera-prepare":
                try:
                    size = int(self.headers.get("Content-Length", "0"))
                    if not 0 <= size <= 1024:
                        raise ValueError("Invalid preparation request")
                    self.rfile.read(size)
                    return self.send(200, monitor.browser_vision.prepare())
                except (ValueError, RuntimeError, ImportError) as exc:
                    return self.send(400, {"error": str(exc)})
            if self.path.split("?", 1)[0] == "/api/camera-frame":
                try:
                    size = int(self.headers.get("Content-Length", "0"))
                    if not 0 < size <= 1000000 or self.headers.get("Content-Type") != "image/jpeg":
                        raise ValueError("仅接受小于 1MB 的 JPEG")
                    if not monitor.client.is_connected():
                        raise ValueError("Broker 未连接")
                    reset = "reset=1" in self.path
                    observation = monitor.browser_vision.infer(self.rfile.read(size), reset=reset)
                    summary = {
                        **observation,
                        "vision": {
                            k: v for k, v in observation["vision"].items() if k != "keypoints"
                        },
                    }
                    if reset:
                        summary["reset_session"] = True
                    result = monitor.client.publish("care/observations", json.dumps(summary), qos=1)
                    result.wait_for_publish(timeout=3)
                    if not result.is_published():
                        raise ValueError("观测未送达 Broker")
                    return self.send(200, observation)
                except (ValueError, RuntimeError, ImportError) as exc:
                    return self.send(400, {"error": str(exc)})
            if self.path not in ("/api/feedback", "/api/replay", "/api/voice-help"):
                return self.send(404, {"error": "not found"})
            try:
                size = int(self.headers.get("Content-Length", "0"))
                if not 0 < size <= 1024:
                    raise ValueError("invalid size")
                data = json.loads(self.rfile.read(size))
                if not isinstance(data, dict):
                    raise ValueError("Expected a JSON object")
                if self.path == "/api/replay":
                    if data != {"mode": "feature_replay"}:
                        raise ValueError("仅支持显式特征回放")
                    monitor.start_replay()
                elif self.path == "/api/voice-help":
                    monitor.trigger_voice_help(data.get("transcript"))
                else:
                    monitor.feedback(data)
            except (ValueError, TypeError, RuntimeError) as exc:
                return self.send(400, {"error": str(exc)})
            self.send(
                202,
                {
                    "message": "特征回放已启动；不是摄像头扫描。"
                    if self.path == "/api/replay"
                    else "求助请求已由Broker接收，请查看事件确认边缘处理结果。"
                    if self.path == "/api/voice-help"
                    else "Broker 已接收；是否采纳请查看后续事件。"
                },
            )

        def log_message(self, *args):
            pass

    return Handler


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--host", default=os.getenv("MQTT_HOST", "localhost"))
    parser.add_argument("--mqtt-port", type=int, default=1883)
    parser.add_argument("--port", type=int, default=8089)
    args = parser.parse_args()
    client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2)
    monitor = Monitor(client, args.host, args.mqtt_port)
    if os.getenv("MQTT_USERNAME"):
        client.username_pw_set(os.environ["MQTT_USERNAME"], os.getenv("MQTT_PASSWORD"))

    def connected(c, u, flags, reason, properties):
        if not reason.is_failure:
            for topic in (
                "care/events",
                "care/nodes/+",
                "care/receipts",
                "care/observations",
                "care/history",
                "care/plans",
            ):
                c.subscribe(topic, qos=1)

    def received(c, u, msg):
        try:
            monitor.receive(msg.topic, msg.payload)
        except (ValueError, TypeError):
            pass

    client.on_connect, client.on_message = connected, received
    client.connect_async(args.host, args.mqtt_port)
    client.loop_start()
    server = ThreadingHTTPServer(("127.0.0.1", args.port), handler_for(monitor))
    print(f"MQTT 实时面板：http://127.0.0.1:{args.port}", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
        client.disconnect()
        client.loop_stop()


if __name__ == "__main__":
    main()
