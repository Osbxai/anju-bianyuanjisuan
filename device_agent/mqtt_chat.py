"""Durable scoped MQTT chat; retries replay replies instead of repeating turns."""

import hashlib
import json
from uuid import uuid4

from device_agent.mqtt_contract import TOPICS, match_topic, render_topic, wildcard_topic


class MqttChat:
    def __init__(self, service, client, agent):
        self.service, self.client, self.agent = service, client, agent
        with service.lock, service.db:
            service.db.execute("""CREATE TABLE IF NOT EXISTS mqtt_chat_inbox(
    id TEXT PRIMARY KEY,product_id TEXT,device_id TEXT,session TEXT,prompt TEXT,status TEXT,result TEXT,reply_topic TEXT)""")
            for row in service.db.execute(
                "SELECT id,result FROM mqtt_chat_inbox WHERE status='running'"
            ).fetchall():
                service.db.execute(
                    "UPDATE mqtt_chat_inbox SET status='ready',result=? WHERE id=?",
                    (
                        json.dumps(
                            {
                                "requestId": json.loads(row["result"] or "{}").get(
                                    "requestId", row["id"]
                                ),
                                "status": "failed",
                                "code": "PROCESS_RESTARTED",
                            }
                        ),
                        row["id"],
                    ),
                )

    def subscribe(self):
        self.client.subscribe(wildcard_topic(TOPICS["productIn"]), qos=1)
        self.client.subscribe(wildcard_topic(TOPICS["deviceIn"]), qos=1)

    def receive(self, topic, raw):
        handled, failed = self._receive(topic, raw)
        metrics = getattr(self.agent, "channels", None)
        if handled and metrics:
            metrics.received("mqtt")
            if failed:
                metrics.failure("mqtt")
        return handled

    def _receive(self, topic, raw):
        product = match_topic(TOPICS["productIn"], topic)
        device = match_topic(TOPICS["deviceIn"], topic)
        ids = product or device
        if not ids or len(raw) > 16384:
            return False, False
        try:
            data = json.loads(raw)
            json.dumps(data, allow_nan=False)
            if not isinstance(data, dict) or not any(key in data for key in ("text", "message")):
                return False, False
            prompt = data.get("text", data.get("message"))
            if not isinstance(prompt, str) or not 0 < len(prompt) <= 8000:
                return True, True
            pid = self.service.identifier(ids["productId"])
            did = ids.get("deviceId", data.get("deviceId"))
            if did is None:
                devices = self.service.devices(pid)
                if len(devices) != 1:
                    return True, True
                did = devices[0]["id"]
            self.service.inspect(pid, self.service.identifier(did))
            session = self.service.identifier(
                data.get(
                    "sessionId",
                    "mqtt-" + hashlib.sha256(json.dumps([pid, did]).encode()).hexdigest()[:24],
                )
            )
            request = data.get("requestId", data.get("id", uuid4().hex))
            if not isinstance(request, str) or not 1 <= len(request) <= 128:
                return True, True
            identity = hashlib.sha256(json.dumps([topic, request]).encode()).hexdigest()
            reply = render_topic(
                TOPICS["productOut" if product else "deviceOut"],
                {"productId": pid, "deviceId": did},
            )
            with self.service.lock, self.service.db:
                previous = self.service.db.execute(
                    "SELECT * FROM mqtt_chat_inbox WHERE id=?", (identity,)
                ).fetchone()
                if previous:
                    if (
                        previous["prompt"] == prompt
                        and previous["session"] == session
                        and previous["status"] == "delivered"
                    ):
                        self.service.db.execute(
                            "UPDATE mqtt_chat_inbox SET status='ready' WHERE id=?", (identity,)
                        )
                    return True, False
                self.service.db.execute(
                    "INSERT INTO mqtt_chat_inbox VALUES(?,?,?,?,?,?,?,?)",
                    (
                        identity,
                        pid,
                        did,
                        session,
                        prompt,
                        "queued",
                        json.dumps({"requestId": request}),
                        reply,
                    ),
                )
            return True, False
        except (ValueError, TypeError, RecursionError):
            return True, True

    def process_one(self):
        with self.service.lock, self.service.db:
            row = self.service.db.execute(
                "SELECT * FROM mqtt_chat_inbox WHERE status IN ('queued','ready') ORDER BY rowid LIMIT 1"
            ).fetchone()
            if row is None:
                return False
            if row["status"] == "queued":
                self.service.db.execute(
                    "UPDATE mqtt_chat_inbox SET status='running' WHERE id=?", (row["id"],)
                )
        if row["status"] == "queued":
            request_id = json.loads(row["result"] or "{}").get("requestId", row["id"])
            try:
                trace = list(
                    self.agent.turn(
                        row["product_id"],
                        row["device_id"],
                        row["prompt"],
                        session_id=row["session"],
                        idempotency_scope=row["id"][:32],
                    )
                )
                answer = {
                    "requestId": request_id,
                    "sessionId": row["session"],
                    "status": "completed",
                    "text": trace[-1].get("content", ""),
                }
            except Exception as exc:
                metrics = getattr(self.agent, "channels", None)
                if metrics:
                    metrics.failure("mqtt")
                answer = {
                    "requestId": request_id,
                    "sessionId": row["session"],
                    "status": "failed",
                    "code": getattr(exc, "code", "AGENT_FAILED"),
                }
            with self.service.lock, self.service.db:
                self.service.db.execute(
                    "UPDATE mqtt_chat_inbox SET status='ready',result=? WHERE id=?",
                    (json.dumps(answer), row["id"]),
                )
        else:
            answer = json.loads(row["result"])
        if not self.client.is_connected():
            return False
        try:
            delivery = self.client.publish(row["reply_topic"], json.dumps(answer), qos=1)
            if delivery.rc:
                return False
            delivery.wait_for_publish(timeout=3)
            if not delivery.is_published():
                return False
        except (OSError, RuntimeError):
            return False
        with self.service.lock, self.service.db:
            self.service.db.execute(
                "UPDATE mqtt_chat_inbox SET status='delivered' WHERE id=?", (row["id"],)
            )
        return True
