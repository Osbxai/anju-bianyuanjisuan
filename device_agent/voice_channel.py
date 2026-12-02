"""Authenticated transcript and framed PCM WebSocket channel."""

import hashlib
import json
import os
import struct
import threading
import time
from http.cookies import CookieError, SimpleCookie
from uuid import uuid4

from device_agent.auth import Sessions


def encode_frame(kind, payload):
    if (
        kind not in (1, 2)
        or not isinstance(payload, bytes)
        or not 2 <= len(payload) <= 1920
        or len(payload) % 2
    ):
        raise ValueError("Invalid PCM frame")
    return struct.pack("!BBH", kind, 0, len(payload)) + payload


def decode_frame(packet, expected_kind):
    if not isinstance(packet, bytes) or len(packet) < 4:
        raise ValueError("Missing audio frame header")
    kind, reserved, length = struct.unpack("!BBH", packet[:4])
    if (
        kind != expected_kind
        or reserved != 0
        or length != len(packet) - 4
        or not 2 <= length <= 1920
        or length % 2
    ):
        raise ValueError("Invalid audio frame header")
    return packet[4:]


class VoiceChannel:
    def __init__(self, service, agent, origins, speech=None):
        self.speech = speech
        self.metrics = getattr(agent, "channels", None)
        from device_agent.voice_cache import EmbeddingClient, VoiceCache

        self.cache = VoiceCache()
        agent.voice_cache = self.cache
        self.connections = {}
        self.jobs = set()
        self.connection_lock = threading.Lock()
        self.stopping = threading.Event()
        self.configuration = getattr(agent, "configuration", None) or (lambda: {})
        self.embedder = EmbeddingClient(self.configuration)
        self.sessions = Sessions(service)
        self.agent = agent
        self.origins = set(origins)

    def cache_context(self, data, token):
        from device_agent.voice_cache import cacheable_status_query

        configuration = self.configuration()
        if not configuration.get("voice", {}).get(
            "cacheEnabled", True
        ) or not cacheable_status_query(data["text"]):
            return None
        pid, did = data["productId"], data["deviceId"]
        device = self.sessions.service.inspect(pid, did)
        state = dict(device["state"])
        state.pop("observedAt", None)
        context = {
            "user": Sessions.key(token).hex(),
            "productId": pid,
            "deviceId": did,
            "state": state,
            "status": device["status"],
            "fresh": device["observationFresh"],
            "model": configuration,
            "environment": {
                key: os.environ.get(key, "")
                for key in ("AGENT_MODEL_BASE_URL", "AGENT_MODEL_NAME", "AGENT_MODEL_API_KEY")
            },
            "policy": self.sessions.service.product_policy(pid),
            "spec": self.sessions.service.product(pid),
        }
        return hashlib.sha256(json.dumps(context, sort_keys=True).encode()).hexdigest()

    def handler(self, connection):
        cancel = threading.Event()
        with self.connection_lock:
            accepted = (
                not self.stopping.is_set() and len(self.connections) < 8 and len(self.jobs) < 8
            )
            if accepted:
                self.connections[connection] = cancel
        if not accepted:
            connection.close(1013, "Voice service stopping or at capacity")
            return
        try:
            self._handler(connection, cancel)
        finally:
            cancel.set()
            with self.connection_lock:
                self.connections.pop(connection, None)

    def close(self, timeout=35):
        self.stopping.set()
        deadline = time.monotonic() + timeout
        with self.connection_lock:
            connections = list(self.connections.items())
        for connection, cancel in connections:
            cancel.set()
            try:
                connection.close(1001, "Gateway stopping")
            except Exception:
                pass
        while time.monotonic() < deadline:
            with self.connection_lock:
                if not self.connections and not self.jobs:
                    self.cache.clear()
                    return True
            time.sleep(0.02)
        self.cache.clear()
        with self.connection_lock:
            return not self.connections and not self.jobs

    def _handler(self, connection, cancel):
        cookie = SimpleCookie()
        try:
            cookie.load(connection.request.headers.get("Cookie", ""))
        except CookieError:
            connection.close(1008, "Invalid session")
            return
        token = cookie["care_session"].value if "care_session" in cookie else ""
        if (
            connection.request.path != "/voice"
            or connection.request.headers.get("Origin") not in self.origins
            or not self.sessions.valid(token)
        ):
            if self.metrics:
                self.metrics.received("voice")
                self.metrics.failure("voice")
            connection.close(1008, "Login required")
            return
        active = None
        audio = None
        send_lock = threading.Lock()

        def send(data):
            with send_lock:
                connection.send(json.dumps(data, ensure_ascii=False))

        def turn(data):
            from device_agent.voice_cache import cacheable_status_query

            try:
                if "pcm" in data:
                    data["text"] = self.speech.transcribe(data.pop("pcm"), cancel)
                    send({"type": "transcript", "text": data["text"]})
                cache_key = (
                    self.cache_context(data, token)
                    if data.get("audioReply") and self.speech is not None
                    else None
                )
                embedder = self.embedder if self.embedder.enabled else None
                cached = self.cache.get(cache_key, data["text"], embedder) if cache_key else None
                if cached:
                    send(
                        {
                            "type": "complete",
                            "runId": uuid4().hex,
                            "content": cached["text"],
                            "cached": True,
                            "cacheMatch": cached["match"],
                            "cacheAgeSeconds": cached["ageSeconds"],
                        }
                    )
                    send(
                        {
                            "type": "audio_start",
                            "sampleRate": 16000,
                            "channels": 1,
                            "encoding": "pcm_s16le",
                            "frameProtocol": "u8-u8-u16be",
                            "frameType": 2,
                            "cached": True,
                        }
                    )
                    for frame in cached["frames"]:
                        if cancel.is_set() or not self.sessions.valid(token):
                            return
                        with send_lock:
                            connection.send(encode_frame(2, frame))
                    send({"type": "audio_end"})
                    return
                used = set()
                failed_tool = False
                local = (
                    cacheable_status_query(data["text"])
                    and self.configuration().get("voice", {}).get("fastStatusEnabled", True)
                    and hasattr(self.agent, "local_status_turn")
                )
                runner = self.agent.local_status_turn if local else self.agent.turn
                for event in runner(
                    data["productId"],
                    data["deviceId"],
                    data["text"],
                    session_id="voice-" + uuid4().hex,
                    cancel=cancel,
                    allowed_tools=(
                        {"inspect_device"}
                        if cacheable_status_query(data["text"])
                        else {"inspect_device", "use_command", "log_event"}
                    ),
                ):
                    if not self.sessions.valid(token):
                        cancel.set()
                        break
                    if event.get("type") == "tool_result":
                        used.add(event["name"])
                        failed_tool = failed_tool or event.get("result", {}).get("status") in (
                            "failed",
                            "error",
                        )
                    send(event)
                    if (
                        event.get("type") == "complete"
                        and data.get("audioReply")
                        and self.speech is not None
                    ):
                        send(
                            {
                                "type": "audio_start",
                                "sampleRate": 16000,
                                "channels": 1,
                                "encoding": "pcm_s16le",
                                "frameProtocol": "u8-u8-u16be",
                                "frameType": 2,
                                "textTruncated": len(event.get("content", "")) > 240,
                            }
                        )
                        generated = []
                        for frame in self.speech.synthesize(event.get("content", ""), cancel):
                            if not self.sessions.valid(token) or cancel.is_set():
                                break
                            with send_lock:
                                connection.send(encode_frame(2, frame))
                            generated.append(frame)
                        if (
                            cache_key
                            and generated
                            and used == {"inspect_device"}
                            and not failed_tool
                            and not cancel.is_set()
                            and self.sessions.valid(token)
                            and self.cache_context(data, token) == cache_key
                        ):
                            identity = self.cache.put(
                                cache_key, data["text"], event.get("content", ""), generated
                            )
                            if embedder:
                                self.cache.enrich(identity, data["text"], embedder)
                        send({"type": "audio_end"})
            except Exception as exc:
                if self.metrics:
                    self.metrics.failure("voice")
                try:
                    send({"type": "error", "code": getattr(exc, "code", "VOICE_FAILED")})
                except Exception:
                    pass

        def tracked_turn(data, identity):
            try:
                turn(data)
            finally:
                with self.connection_lock:
                    self.jobs.discard(identity)

        try:
            for raw in connection:
                if self.metrics:
                    self.metrics.received("voice")
                if not self.sessions.valid(token):
                    connection.close(1008, "Session expired")
                    break
                if not isinstance(raw, str):
                    if self.speech is None:
                        send({"type": "error", "code": "AUDIO_PROVIDER_NOT_CONFIGURED"})
                    elif audio is None:
                        send({"type": "error", "code": "AUDIO_NOT_STARTED"})
                    else:
                        try:
                            payload = decode_frame(raw, 1)
                            if len(payload) != 1920 or len(audio["pcm"]) + len(payload) > 960000:
                                raise ValueError("Audio frame limit")
                            audio["pcm"].extend(payload)
                        except ValueError:
                            if self.metrics:
                                self.metrics.failure("voice")
                            audio = None
                            send({"type": "error", "code": "INVALID_AUDIO_FRAME"})
                    continue
                try:
                    data = json.loads(raw)
                    if not isinstance(data, dict):
                        raise ValueError()
                    if data.get("type") == "interrupt":
                        audio = None
                        cancel.set()
                        continue
                    if data.get("type") == "audio_start":
                        if self.speech is None:
                            send({"type": "error", "code": "AUDIO_PROVIDER_NOT_CONFIGURED"})
                            continue
                        if active is not None and active.is_alive():
                            send({"type": "error", "code": "SESSION_BUSY"})
                            continue
                        if (
                            data.get("sampleRate") != 16000
                            or data.get("channels") != 1
                            or data.get("encoding") != "pcm_s16le"
                        ):
                            raise ValueError()
                        self.sessions.service.inspect(data.get("productId"), data.get("deviceId"))
                        audio = {**data, "pcm": bytearray(), "audioReply": True}
                        send(
                            {
                                "type": "audio_ready",
                                "frameMs": 60,
                                "frameProtocol": "u8-u8-u16be",
                                "frameType": 1,
                            }
                        )
                        continue
                    if data.get("type") == "audio_end":
                        if audio is None or not audio["pcm"]:
                            raise ValueError()
                        data = {**audio, "pcm": bytes(audio["pcm"])}
                        audio = None
                    elif (
                        data.get("type") != "transcript"
                        or not isinstance(data.get("text"), str)
                        or not 0 < len(data["text"]) <= 8000
                    ):
                        raise ValueError()
                    if active is not None and active.is_alive():
                        send({"type": "error", "code": "SESSION_BUSY"})
                        continue
                    cancel.clear()
                    identity = object()
                    with self.connection_lock:
                        self.jobs.add(identity)
                    active = threading.Thread(
                        target=tracked_turn, args=(data, identity), daemon=True
                    )
                    try:
                        active.start()
                    except Exception:
                        with self.connection_lock:
                            self.jobs.discard(identity)
                        raise
                except (ValueError, TypeError):
                    if self.metrics:
                        self.metrics.failure("voice")
                    send({"type": "error", "code": "INVALID_VOICE_MESSAGE"})
        finally:
            cancel.set()
            if active is not None:
                active.join(35)


def serve(channel, port, ssl_context=None):
    from websockets.sync.server import serve as websocket_server

    server = websocket_server(
        channel.handler,
        "127.0.0.1",
        port,
        ssl=ssl_context,
        max_size=32768,
        ping_interval=20,
        close_timeout=2,
    )
    original_shutdown = server.shutdown

    def shutdown(*args, **kwargs):
        drained = channel.close(timeout=30)
        closing = threading.Thread(target=original_shutdown, args=args, kwargs=kwargs, daemon=True)
        closing.start()
        closing.join(10)
        server.voice_drained = drained and not closing.is_alive()

    server.shutdown = shutdown
    return server
