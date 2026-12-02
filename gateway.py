"""Unified localhost gateway: Device Agent REST/SSE plus MQTT camera console."""

import argparse
import json
import os
import signal
import sys
import threading
import time
from http.server import ThreadingHTTPServer
from pathlib import Path
from uuid import uuid4

import paho.mqtt.client as mqtt

from device_agent.care_events import CareEvents
from device_agent.collaboration import Collaboration
from device_agent.device_service import DeviceService
from device_agent.discovery import AgentDirectory
from device_agent.version import __version__
from device_api import handler_for as device_handler
from mqtt_dashboard import Monitor
from mqtt_dashboard import handler_for as panel_handler


class ManagedHTTPServer(ThreadingHTTPServer):
    """Observe active requests so a bounded shutdown never closes their database."""

    def __init__(self, *args, **kwargs):
        self.active = set()
        self.active_lock = threading.Lock()
        super().__init__(*args, **kwargs)

    def process_request(self, request, client_address):
        with self.active_lock:
            self.active.add(request)
        try:
            super().process_request(request, client_address)
        except Exception:
            with self.active_lock:
                self.active.discard(request)
            raise

    def process_request_thread(self, request, client_address):
        try:
            super().process_request_thread(request, client_address)
        finally:
            with self.active_lock:
                self.active.discard(request)

    def drain(self, timeout=35):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            with self.active_lock:
                if not self.active:
                    return True
            time.sleep(0.02)
        with self.active_lock:
            return not self.active


def combined_handler(service, monitor, cloud=None):
    directory = AgentDirectory(service, monitor.client)
    Device = device_handler(service, directory, cloud)
    Panel = panel_handler(monitor)
    from device_agent.mqtt_provider import MqttProvider

    provider = MqttProvider(service, monitor.client, Device.automation)
    Device.agent.execute = provider.execute
    Device.automation.execute = provider.execute
    Device.automation.mqtt_client = monitor.client
    Device.provider = provider
    from device_agent.mqtt_chat import MqttChat

    Device.mqtt_chat = MqttChat(service, monitor.client, Device.agent)
    collaboration = Collaboration(service, monitor.client, Device.agent, "care-gateway")
    Device.agent.capabilities.collaboration = collaboration

    class Handler(Panel, Device):
        def log_request(self, code="-", size="-"):
            self.agent.channels.received("http")
            if str(code).isdigit() and int(code) >= 400:
                self.agent.channels.failure("http")
            logger = getattr(self.server, "event_log", None)
            if logger:
                from device_agent.transport_security import request_identity

                logger.write(
                    "HTTP",
                    "request",
                    detail={
                        "requestId": request_identity(self),
                        "method": getattr(self, "command", None),
                        "path": str(getattr(self, "path", "")).split("?", 1)[0],
                        "status": code,
                    },
                )

        def do_GET(self):
            if self.path == "/api/voice/state":
                return self.send(
                    200,
                    {
                        "port": getattr(self, "voice_port", 0),
                        "transport": "transcript-websocket",
                        "pcmEnabled": getattr(self, "voice_pcm", False),
                        "pcmIssue": getattr(self, "voice_pcm_issue", None),
                        "secure": getattr(self, "voice_tls", False),
                    },
                )
            route = self.path.split("?", 1)[0]
            if route.startswith(
                (
                    "/api/device-events",
                    "/api/agent-replies",
                    "/api/agent-config",
                    "/api/voice",
                    "/api/cloud",
                    "/api/chat",
                    "/api/sessions",
                    "/api/vision",
                    "/api/a2a",
                    "/api/monitoring",
                    "/api/logs",
                    "/api/webhooks",
                    "/api/providers",
                    "/api/products",
                    "/api/tools",
                    "/api/tool-catalog",
                    "/api/prompt-tasks",
                    "/api/dashboard/quick-actions",
                    "/api/tool-approvals",
                    "/api/skills",
                    "/api/workflow",
                    "/api/timers",
                )
            ) or route in ("/health", "/livez", "/readyz", "/metrics"):
                return Device.do_GET(self)
            return Panel.do_GET(self)

        def do_POST(self):
            if self.path in ("/api/a2a/policy", "/api/a2a/call"):
                from device_agent.device_service import ServiceError

                try:
                    origin = self.headers.get("Origin")
                    from device_agent.transport_security import origins

                    if origin and origin not in origins(self.server):
                        return self.send(403, {"code": "ORIGIN_DENIED"})
                    size = int(self.headers.get("Content-Length", "0"))
                    if not 0 < size <= 16384:
                        raise ValueError()
                    data = json.loads(self.rfile.read(size))
                    if self.path.endswith("/policy"):
                        collaboration.allow(data["agentId"], data["productId"], data["deviceId"])
                        return self.send(200, {"saved": True})
                    return self.send(200, collaboration.call(data["agentId"], data["message"]))
                except ServiceError as exc:
                    return self.send(exc.status, {"code": exc.code})
                except (ValueError, KeyError, TypeError):
                    return self.send(400, {"code": "INVALID_REQUEST"})

            if self.path == "/api/voice-help":
                return Panel.do_POST(self)

            if self.path.startswith(
                (
                    "/api/tools",
                    "/api/tool-catalog",
                    "/api/prompt-tasks",
                    "/api/dashboard/quick-actions",
                    "/api/skills",
                    "/api/logs",
                    "/api/a2a/agents",
                    "/api/tool-approvals",
                    "/api/agent-config",
                    "/api/voice",
                    "/api/cloud",
                    "/api/chat",
                    "/api/sessions",
                    "/api/vision",
                    "/api/webhooks",
                    "/api/providers",
                    "/api/products",
                    "/api/workflow",
                    "/api/workflows",
                    "/api/timers",
                )
            ) or self.path in (
                "/api/agent-config",
                "/api/voice",
                "/api/cloud",
                "/api/chat",
                "/api/device-events",
            ):
                return Device.do_POST(self)
            return Panel.do_POST(self)

        def do_PUT(self):
            return Device.do_PUT(self)

        def do_PATCH(self):
            return Device.do_PATCH(self)

    Handler.collaboration = collaboration
    Handler.directory = directory
    Handler.schedules = Device.schedules
    return Handler


def main():
    if sys.argv[1:] == ["--version"]:
        print("edge-eldercare " + __version__)
        return
    if getattr(sys, "frozen", False):
        os.environ.setdefault("EDGE_CARE_ENV_FILE", str(Path.cwd() / ".env"))
        os.environ.setdefault("EDGE_CARE_STATE_DIR", str(Path.cwd() / ".device_agent"))
    if sys.argv[1:] == ["--check-assets"]:
        import hashlib

        root = Path(__file__).resolve().parent
        names = [
            "demo_frontend/manage.html",
            "demo_frontend/manage.js",
            "demo_frontend/json_editor.js",
            "demo_frontend/audio_codec.js",
            "demo_frontend/sidebar.html",
            "config/config.schema.json",
            ".agents/skills/care-review/SKILL.md",
            ".agents/skills/device-control/jobs.txt",
            "knowledge/care_protocols.json",
        ]
        for name in names:
            if not (root / name).is_file():
                raise RuntimeError("Missing distribution resource: " + name)
        print(
            json.dumps(
                {
                    "status": "passed",
                    "resourceSha256": {
                        name: hashlib.sha256((root / name).read_bytes()).hexdigest()
                        for name in names
                    },
                }
            )
        )
        return
    if sys.argv[1:] == ["--check-vision"]:
        import cv2
        import numpy as np

        from browser_vision import BrowserVision

        ok, jpeg = cv2.imencode(".jpg", np.zeros((480, 640, 3), dtype=np.uint8))
        if not ok:
            raise RuntimeError("JPEG encoder unavailable")
        result = BrowserVision().infer(jpeg.tobytes())
        print(json.dumps({"input": "blank diagnostic image", "vision": result["vision"]}))
        return
    if sys.argv[1:2] == ["--mqtt-worker"]:
        import mqtt_edge

        del sys.argv[1]
        return mqtt_edge.main()
    from device_agent.config import load_local_env

    load_local_env()
    from device_agent.config import apply_runtime_config, load_runtime_config

    runtime_config, config_issues = load_runtime_config()
    apply_runtime_config(runtime_config, apply_model=False)
    from device_agent.transport_security import tls_context

    http_tls, http_tls_info = tls_context("HTTP")
    voice_tls, voice_tls_info = tls_context("VOICE")
    if http_tls and not any(name.startswith("VOICE_TLS_") for name in os.environ):
        voice_tls = http_tls
        voice_tls_info = {
            "enabled": True,
            "mode": "inherit-http",
            "certificateSource": "HTTP certificate",
        }
    state_dir = Path(
        os.environ.get("DEVICE_AGENT_HOME")
        or os.environ.get("EDGE_CARE_STATE_DIR", ".device_agent")
    )
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--voice-port", type=int, default=0)
    parser.add_argument(
        "--role", choices=["standalone", "cloud-api", "cloud-all"], default="standalone"
    )
    parser.add_argument("--version", action="version", version="edge-eldercare " + __version__)
    parser.add_argument("--port", type=int, default=3000)
    parser.add_argument("--mqtt-host", default=os.environ.get("MQTT_HOST", "127.0.0.1"))
    parser.add_argument("--mqtt-port", type=int, default=int(os.environ.get("MQTT_PORT", "21885")))
    parser.add_argument("--db", type=Path, default=state_dir / "device-agent.sqlite")
    args = parser.parse_args()
    if runtime_config["voice"].get("enabled") and not any(
        value == "--voice-port" or value.startswith("--voice-port=") for value in sys.argv[1:]
    ):
        args.voice_port = runtime_config["voice"].get("port", args.port + 1)
    from device_agent.event_log import EventLog

    log = EventLog(state_dir / "logs", runtime_config["logging"]["level"])
    log.write("Gateway", "Loading configuration")
    if config_issues:
        log.write("Configuration", "Using default configuration", "warn", {"issues": config_issues})
    log.write("Gateway", "Starting gateway")
    log.write(
        "TLS", "Transport configuration", detail={"http": http_tls_info, "voice": voice_tls_info}
    )
    args.db.parent.mkdir(parents=True, exist_ok=True)
    service = DeviceService(args.db)
    client = mqtt.Client(
        mqtt.CallbackAPIVersion.VERSION2,
        client_id=runtime_config["mqtt"].get("clientId", ""),
        clean_session=runtime_config["mqtt"]["cleanStart"],
        reconnect_on_failure=runtime_config["mqtt"]["autoReconnect"],
    )
    monitor = Monitor(client, args.mqtt_host, args.mqtt_port)
    from device_agent.auth import protect
    from device_agent.config import load_local_env

    load_local_env()
    cloud_store = None
    cloud = None
    if os.environ.get("DATABASE_DRIVER") == "postgres":
        from device_agent.cloud_api import CloudApi
        from device_agent.cloud_store import CloudStore

        cloud_store = CloudStore(os.environ["DATABASE_URL"])
        cloud = CloudApi(cloud_store, service)
    if args.role in ("cloud-api", "cloud-all") and cloud_store is None:
        parser.error("cloud-api requires DATABASE_DRIVER=postgres and DATABASE_URL")
    handler = protect(combined_handler(service, monitor, cloud), service)
    handler.provider.logger = log
    telegram = None
    telegram_thread = None
    token = os.environ.get("TELEGRAM_BOT_TOKEN")
    if token and args.role == "standalone":
        try:
            from device_agent.telegram_channel import TelegramChannel

            bindings = json.loads(os.environ.get("TELEGRAM_CHAT_BINDINGS", "{}"))
            if not isinstance(bindings, dict) or any(
                not isinstance(value, list)
                or len(value) != 2
                or any(not isinstance(item, str) for item in value)
                for value in bindings.values()
            ):
                raise ValueError("Invalid Telegram bindings")
            telegram = TelegramChannel(service, handler.agent, token, bindings)
            telegram_thread = threading.Thread(target=telegram.run, daemon=True)
            telegram_thread.start()
        except Exception as exc:
            telegram = None
            log.write(
                "IM",
                "Telegram channel disabled by invalid configuration",
                "warn",
                {"code": getattr(exc, "code", "INVALID_IM_CONFIG")},
            )
    feishu_stop = threading.Event()
    feishu_thread = None
    if os.environ.get("FEISHU_APP_ID") and args.role == "standalone":
        try:
            from device_agent.feishu_channel import run as run_feishu
            from device_agent.feishu_channel import validate_bindings

            validate_bindings(json.loads(os.environ.get("FEISHU_CHAT_BINDINGS", "{}")))
            if not os.environ.get("FEISHU_APP_SECRET"):
                raise ValueError("Missing Feishu secret")

            def feishu_entry():
                try:
                    run_feishu(service, handler.agent, feishu_stop, log)
                except Exception:
                    log.write(
                        "IM", "Feishu channel stopped", "warn", {"code": "FEISHU_UNAVAILABLE"}
                    )

            feishu_thread = threading.Thread(target=feishu_entry, daemon=True)
            feishu_thread.start()
            log.write("IM", "Feishu channel starting")
        except Exception:
            log.write(
                "IM",
                "Feishu channel disabled by invalid configuration",
                "warn",
                {"code": "INVALID_IM_CONFIG"},
            )
    cloud_worker = None
    cloud_worker_stop = threading.Event()
    cloud_worker_thread = None
    if args.role == "cloud-all":
        from device_agent.cloud_worker import CloudWorker

        cloud_worker = CloudWorker(cloud_store, handler.agent)
        cloud_worker_thread = threading.Thread(
            target=cloud_worker.serve, args=(cloud_worker_stop,), daemon=True
        )
        cloud_worker_thread.start()
    inbox = CareEvents(service, handler.automation)
    from device_agent.telemetry import CareTelemetry

    telemetry = CareTelemetry(service)

    def connect(c, u, flags, reason, properties):
        if not reason.is_failure:
            log.write("MQTT", "MQTT connected")
            c.subscribe("care/#", qos=1)
            handler.provider.subscribe()
            handler.mqtt_chat.subscribe()
            handler.directory.reconnect()
            handler.collaboration.reconnect()

    def receive(c, u, msg):
        if len(msg.payload) > 32768:
            handler.agent.channels.received("mqtt")
            handler.agent.channels.failure("mqtt")
            return
        legacy = False
        try:
            if handler.mqtt_chat.receive(msg.topic, msg.payload):
                return
            if handler.provider.receive(msg.topic, msg.payload):
                return
            if msg.topic.startswith(("a2a/requests/", "a2a/responses/")):
                handler.agent.channels.received("a2a")
                handler.collaboration.receive(msg.topic, msg.payload)
                return
            if msg.topic.startswith(AgentDirectory.prefix):
                handler.agent.channels.received("a2a")
                handler.directory.receive(msg.topic, msg.payload)
                return
            legacy = True
            handler.agent.channels.received("mqtt")
            if msg.topic == "care/observations":
                telemetry.receive(msg.payload)
            monitor.receive(msg.topic, msg.payload)
            if msg.topic == "care/events":
                if args.role == "cloud-all":
                    event = json.loads(msg.payload)
                    if event.get("transition") == "opened":
                        cloud.submit(
                            {
                                "productId": "edge-care",
                                "deviceId": "home-monitor",
                                "message": "复核边缘事件：" + json.dumps(event, ensure_ascii=False),
                            },
                            "care-" + service.identifier(event.get("event_id")),
                        )
                else:
                    inbox.receive(msg.payload)
        except (ValueError, TypeError):
            if legacy:
                handler.agent.channels.failure("mqtt")

    client.on_connect = connect
    client.on_message = receive
    if args.role in ("standalone", "cloud-all"):
        if runtime_config["mqtt"]["brokerUrl"].startswith("mqtts://"):
            client.tls_set()
        period = max(1, runtime_config["mqtt"]["reconnectPeriodMs"] // 1000)
        client.reconnect_delay_set(period, max(period, 5))
        log.write("MQTT", "MQTT connecting")
        client.connect_async(
            args.mqtt_host, args.mqtt_port, keepalive=runtime_config["mqtt"]["keepAliveSeconds"]
        )
        client.loop_start()
    stop = threading.Event()

    def process_events():
        while not stop.is_set():
            processed = inbox.process_one()
            processed = handler.provider.process_one() or processed
            processed = handler.mqtt_chat.process_one() or processed
            if not processed:
                stop.wait(0.25)

    reviewer = threading.Thread(target=process_events, daemon=True)
    if args.role in ("standalone", "cloud-all"):
        reviewer.start()
    cloud_identity = uuid4().hex

    def tick():
        cleanup_at = 0
        while not stop.wait(1):
            if cloud_store:
                cloud_store.heartbeat(cloud_identity, "cloud-api")
                cloud.scenes.tick()
            if time.monotonic() >= cleanup_at:
                service.cleanup_events()
                handler.broadcasts.cleanup()
                cleanup_at = time.monotonic() + 600
            handler.frames.expire()
            cache = getattr(handler.agent, "voice_cache", None)
            if cache:
                cache.expire()
            if args.role == "standalone":
                handler.schedules.tick()

    worker = threading.Thread(target=tick, daemon=True)
    worker.start()
    server = ManagedHTTPServer(("127.0.0.1", args.port), handler)
    if http_tls:
        server.socket = http_tls.wrap_socket(
            server.socket, server_side=True, do_handshake_on_connect=False
        )
        handler.timeout = 10
    server.event_log = log
    log.on_fatal = lambda: threading.Thread(target=server.shutdown, daemon=True).start()
    handler.voice_port = args.voice_port
    handler.voice_tls = voice_tls is not None
    voice_server = None
    voice_thread = None
    if args.voice_port:
        from device_agent.voice_channel import VoiceChannel, serve

        speech = None
        if (
            runtime_config["voice"].get("enabled")
            and runtime_config["voice"].get("provider") == "local-whisper"
        ):
            from device_agent.local_speech import LocalSpeech

            try:
                speech = LocalSpeech(
                    runtime_config["voice"].get("model", "tiny"),
                    cache=runtime_config["voice"].get("modelCache"),
                )
                speech.prepare()
            except Exception as exc:
                speech = None
                handler.voice_pcm_issue = getattr(exc, "code", "LOCAL_SPEECH_UNAVAILABLE")
                log.write(
                    "Speech",
                    "Local PCM unavailable; transcript channel remains active",
                    "warn",
                    {"code": handler.voice_pcm_issue},
                )
        handler.voice_pcm = speech is not None
        voice_server = serve(
            VoiceChannel(
                service,
                handler.agent,
                {
                    f"{'https' if http_tls else 'http'}://127.0.0.1:{args.port}",
                    f"{'https' if http_tls else 'http'}://localhost:{args.port}",
                },
                speech=speech,
            ),
            args.voice_port,
            ssl_context=voice_tls,
        )
        voice_thread = threading.Thread(target=voice_server.serve_forever, daemon=True)
        voice_thread.start()
    log.write(
        "HTTP",
        "HTTP listening",
        detail={"url": f"{'https' if http_tls else 'http'}://127.0.0.1:{args.port}"},
    )
    log.write("Gateway", "Gateway ready")

    # shutdown must run on another thread: serve_forever owns the main thread.
    def shutdown(signum, frame):
        threading.Thread(target=server.shutdown, daemon=True).start()

    signal.signal(signal.SIGTERM, shutdown)
    if hasattr(signal, "SIGBREAK"):
        signal.signal(signal.SIGBREAK, shutdown)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        log.write("Gateway", "draining")
        stop.set()
        handler.broadcasts.closed.set()
        cloud_worker_stop.set()
        feishu_stop.set()
        if telegram:
            telegram.stop.set()
        handler.agent.capabilities.jobs.stopping.set()
        streams_stopped = handler.streams.shutdown()
        log.write("Gateway", "closing channels")
        if voice_server:
            voice_server.shutdown()
        server.server_close()
        http_stopped = server.drain(35)
        if voice_thread:
            voice_thread.join(35)
        if telegram_thread:
            telegram_thread.join(35)
        if feishu_thread:
            feishu_thread.join(35)
        log.write("Gateway", "stopping timers")
        worker.join(35)
        if cloud_worker_thread:
            cloud_worker_thread.join(35)
        if reviewer.ident is not None:
            reviewer.join(35)
        client.disconnect()
        client.loop_stop()
        cloud_stopped = cloud_worker_thread is None or not cloud_worker_thread.is_alive()
        if cloud_store and cloud_stopped and http_stopped:
            cloud_store.close()
        tasks = [
            worker,
            reviewer,
            voice_thread,
            telegram_thread,
            feishu_thread,
            cloud_worker_thread,
        ]
        safe_to_close = (
            streams_stopped
            and (voice_server is None or getattr(voice_server, "voice_drained", False))
            and http_stopped
            and all(task is None or not task.is_alive() for task in tasks)
        )
        if safe_to_close:
            log.write("Gateway", "closing db")
            service.db.close()
        else:
            log.write(
                "Gateway", "Shutdown deadline reached; database left open for active work", "warn"
            )
        log.write("Gateway", "Gateway stopped")
        log.close()
        if log.fatal.is_set():
            raise SystemExit(1)


if __name__ == "__main__":
    main()
