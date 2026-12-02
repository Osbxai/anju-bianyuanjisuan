"""MQTT request/reply collaboration with explicit targets and durable deduplication."""

import json
import threading
import time
from uuid import uuid4

from device_agent.device_service import ServiceError


class Collaboration:
    def __init__(self, service, client, agent, identity):
        self.service, self.client, self.agent, self.identity = service, client, agent, identity
        service.identifier(identity)
        self.waiters = {}
        self.lock = threading.Lock()
        with service.lock, service.db:
            service.db.executescript("""
                CREATE TABLE IF NOT EXISTS a2a_targets(
                    agent_id TEXT PRIMARY KEY, product_id TEXT, device_id TEXT);
                CREATE TABLE IF NOT EXISTS a2a_requests(
                    id TEXT PRIMARY KEY, response TEXT, status TEXT);
            """)
            service.db.execute(
                "UPDATE a2a_requests SET response=?,status='failed' WHERE status='running'",
                (json.dumps({"code": "PROCESS_RESTARTED"}),),
            )

    def reconnect(self):
        self.client.subscribe(
            [(f"a2a/requests/{self.identity}", 1), (f"a2a/responses/{self.identity}", 1)]
        )

    def allow(self, target, pid, did):
        self.service.identifier(target)
        self.service.identifier(pid)
        self.service.identifier(did)
        with self.service.lock, self.service.db:
            self.service.db.execute(
                "INSERT OR REPLACE INTO a2a_targets VALUES(?,?,?)", (target, pid, did)
            )

    def call(self, target, prompt, timeout=30):
        with self.service.lock:
            row = self.service.db.execute(
                "SELECT * FROM a2a_targets WHERE agent_id=?", (target,)
            ).fetchone()
        if not row:
            raise ServiceError("A2A_FORBIDDEN", "Target is outside the collaboration policy", 403)
        if not isinstance(prompt, str) or not 0 < len(prompt) <= 8000:
            raise ServiceError("INVALID_PROMPT", "Prompt required")
        rid = uuid4().hex
        signal = threading.Event()
        state = {}
        with self.lock:
            self.waiters[rid] = (signal, state, target)
        try:
            request = {
                "id": rid,
                "sender": self.identity,
                "productId": row["product_id"],
                "deviceId": row["device_id"],
                "message": prompt,
                "expiresAt": time.time() + timeout,
            }
            result = self.client.publish(f"a2a/requests/{target}", json.dumps(request), qos=1)
            if result.rc:
                raise ServiceError("MQTT_UNAVAILABLE", "Collaboration transport unavailable", 503)
            if not signal.wait(timeout):
                raise ServiceError("A2A_TIMEOUT", "Collaboration timed out", 504)
            return state
        finally:
            with self.lock:
                self.waiters.pop(rid, None)

    def receive(self, topic, payload):
        if len(payload) > 32768:
            return
        try:
            data = json.loads(payload)
            if not isinstance(data, dict):
                return
            rid = self.service.identifier(data.get("id"))
            sender = self.service.identifier(data.get("sender"))
            if topic == f"a2a/responses/{self.identity}":
                with self.lock:
                    waiting = self.waiters.get(rid)
                    if waiting and waiting[2] == sender:
                        waiting[1].update(data)
                        waiting[0].set()
                return
            if topic != f"a2a/requests/{self.identity}":
                return
            if (
                type(data.get("expiresAt")) not in (int, float)
                or not time.time() < data["expiresAt"] <= time.time() + 120
            ):
                return
            with self.service.lock:
                policy = self.service.db.execute(
                    "SELECT * FROM a2a_targets WHERE agent_id=?", (sender,)
                ).fetchone()
            if not policy or (policy["product_id"], policy["device_id"]) != (
                data.get("productId"),
                data.get("deviceId"),
            ):
                return
            if not isinstance(data.get("message"), str) or not 0 < len(data["message"]) <= 8000:
                return
            with self.service.lock, self.service.db:
                previous = self.service.db.execute(
                    "SELECT response FROM a2a_requests WHERE id=?", (rid,)
                ).fetchone()
                if previous:
                    if previous[0]:
                        self.reply(sender, rid, json.loads(previous[0]))
                    return
                self.service.db.execute("INSERT INTO a2a_requests VALUES(?,NULL,'running')", (rid,))
            threading.Thread(target=self.execute, args=(sender, rid, data), daemon=True).start()
        except (ValueError, TypeError):
            metrics = getattr(self.agent, "channels", None)
            if metrics:
                metrics.failure("a2a")
            return

    def execute(self, sender, rid, data):
        try:
            # A2A tools are excluded from incoming collaboration turns to prevent recursion.
            events = list(
                self.agent.turn(
                    data["productId"],
                    data["deviceId"],
                    data["message"],
                    session_id="a2a-" + rid,
                    allowed_tools={"inspect_device", "use_command", "log_event"},
                )
            )
            response = {"status": "completed", "content": events[-1]["content"]}
        except Exception as exc:
            metrics = getattr(self.agent, "channels", None)
            if metrics:
                metrics.failure("a2a")
            response = {"status": "failed", "code": getattr(exc, "code", "A2A_FAILED")}
        with self.service.lock, self.service.db:
            self.service.db.execute(
                "UPDATE a2a_requests SET response=?,status=? WHERE id=?",
                (json.dumps(response), response["status"], rid),
            )
        self.reply(sender, rid, response)

    def reply(self, target, rid, response):
        self.client.publish(
            f"a2a/responses/{target}",
            json.dumps({**response, "id": rid, "sender": self.identity}),
            qos=1,
        )
