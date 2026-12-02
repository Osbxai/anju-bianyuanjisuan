"""Guide MQTT ingress and correlated device commands; callbacks never run workflows."""

import hashlib
import json
import threading
import time
from uuid import uuid4

from device_agent.device_contract import matches
from device_agent.device_service import ServiceError
from device_agent.mqtt_contract import TOPICS, match_topic, render_topic, wildcard_topic


class MqttProvider:
    def __init__(self, service, client, automation):
        self.service, self.client, self.automation = service, client, automation
        self.lock = threading.Lock()
        self.pending = {}
        self.metrics = getattr(getattr(automation, "agent", None), "channels", None)
        with service.lock, service.db:
            service.db.executescript("""
                CREATE TABLE IF NOT EXISTS device_connections(product_id TEXT,device_id TEXT,last_seen REAL,
                    status TEXT CHECK(status IN ('online','offline','error')),PRIMARY KEY(product_id,device_id));
                CREATE TABLE IF NOT EXISTS mqtt_event_inbox(id TEXT PRIMARY KEY,event TEXT NOT NULL,processed INTEGER NOT NULL DEFAULT 0);
            """)

    def subscribe(self):
        for name in ("deviceTelemetry", "deviceEvent", "deviceResponses", "deviceIn"):
            self.client.subscribe(wildcard_topic(TOPICS[name]), qos=1)

    def receive(self, topic, raw):
        kind = None
        ids = None
        for name, value in [
            ("deviceTelemetry", "telemetry"),
            ("deviceEvent", "device_event"),
            ("deviceResponses", "command_response"),
            ("deviceIn", "status"),
        ]:
            ids = match_topic(TOPICS[name], topic)
            if ids:
                kind = value
                break
        if not ids:
            return False
        if self.metrics:
            self.metrics.received("mqtt")
        if len(raw) > 32768:
            if self.metrics:
                self.metrics.failure("mqtt")
            return True
        try:
            data = json.loads(raw)
            json.dumps(data, allow_nan=False)
            if not isinstance(data, dict):
                if self.metrics:
                    self.metrics.failure("mqtt")
                return True
            pid = self.service.identifier(ids["productId"])
            did = self.service.identifier(ids["deviceId"])
            spec = self.service.product(pid)
            if kind == "command_response":
                self.service.inspect(pid, did)
                if type(data.get("code")) is not int:
                    return True
                rid = data.get("requestId")
                with self.lock:
                    pending = self.pending.get(rid)
                    if pending and pending["scope"] == (pid, did):
                        result = {
                            "requestId": rid,
                            "code": data.get("code"),
                            "transport": "mqtt",
                            "physicalExecutionVerified": False,
                        }
                        if data.get("virtual") is True:
                            result["virtual"] = True
                        message = data.get("message", data.get("error"))
                        if isinstance(message, str):
                            result["message"] = message[:2000]
                        state = data.get(
                            "state",
                            data.get("data", {}).get("state")
                            if isinstance(data.get("data"), dict)
                            else None,
                        )
                        if isinstance(state, dict):
                            result["state"] = state
                        pending["result"] = result
                        pending["done"].set()
                return True
            self.service.register(pid, {"id": did})
            payload = data.get("payload", data)
            if not isinstance(payload, dict):
                return True
            event_name = data.get("eventName")
            fields = (
                spec["properties"]
                if kind == "telemetry"
                else spec["events"].get(event_name, {}).get("outputData", {})
            )
            valid = True
            if kind in ("telemetry", "device_event"):
                valid = (kind != "device_event" or event_name in spec["events"]) and not set(
                    payload
                ) - set(fields)
                valid = valid and all(
                    key in payload or not definition.get("required", False)
                    for key, definition in fields.items()
                )
                valid = valid and all(
                    matches(fields[key]["type"], value)
                    and ("enum" not in fields[key] or value in fields[key]["enum"])
                    for key, value in payload.items()
                )
            status = data.get("status", "online")
            if status not in ("online", "offline", "error"):
                valid = False
            if not valid:
                if self.metrics:
                    self.metrics.failure("mqtt")
                kind = "validation_error"
                payload = {"code": "INVALID_DEVICE_PAYLOAD"}
            message_id = data.get("eventId", data.get("id"))
            identity = (
                hashlib.sha256(json.dumps([pid, did, kind, message_id]).encode()).hexdigest()
                if isinstance(message_id, str)
                else uuid4().hex
            )
            event = {
                "id": identity,
                "kind": kind,
                "productId": pid,
                "deviceId": did,
                "payload": payload,
                "source": "mqtt",
            }
            if kind == "device_event":
                event.update(
                    eventName=event_name, eventType=spec["events"][event_name]["eventType"]
                )
            now = time.time()
            with self.service.lock, self.service.db:
                inserted = self.service.db.execute(
                    "INSERT OR IGNORE INTO device_events VALUES(?,?,?,?,?,?)",
                    (identity, pid, did, kind, now, json.dumps(payload)),
                ).rowcount
                if not inserted:
                    return True
                if kind != "validation_error":
                    prior = self.service.db.execute(
                        "SELECT status FROM device_connections WHERE product_id=? AND device_id=?",
                        (pid, did),
                    ).fetchone()
                    logger = getattr(self, "logger", None)
                    if logger and (prior is None or prior[0] != status):
                        logger.write(
                            "Device",
                            "device connected" if status == "online" else "device " + status,
                            detail={"productId": pid, "deviceId": did, "transport": "mqtt"},
                        )
                    self.service.db.execute(
                        "INSERT OR REPLACE INTO device_connections VALUES(?,?,?,?)",
                        (pid, did, now, status),
                    )
                    if kind == "telemetry":
                        state = self.service.inspect(pid, did)["state"]
                        state.update(payload)
                        state["observedAt"] = now
                        self.service.db.execute(
                            "UPDATE devices SET state=? WHERE product_id=? AND id=?",
                            (json.dumps(state), pid, did),
                        )
                self.service.db.execute(
                    "INSERT INTO mqtt_event_inbox VALUES(?,?,0)", (identity, json.dumps(event))
                )
        except (ValueError, TypeError, KeyError, RecursionError):
            if self.metrics:
                self.metrics.failure("mqtt")
        return True

    def process_one(self):
        with self.service.lock:
            row = self.service.db.execute(
                "SELECT id,event FROM mqtt_event_inbox WHERE processed=0 ORDER BY rowid LIMIT 1"
            ).fetchone()
        if row is None:
            return False
        self.automation.ingest(json.loads(row["event"]))
        with self.service.lock, self.service.db:
            self.service.db.execute(
                "UPDATE mqtt_event_inbox SET processed=1 WHERE id=?", (row["id"],)
            )
        return True

    def execute(self, command):
        pid, did = command["productId"], command["deviceId"]
        with self.service.lock:
            remote = self.service.db.execute(
                "SELECT 1 FROM device_connections WHERE product_id=? AND device_id=?", (pid, did)
            ).fetchone()
        if not remote:
            return {
                "requestId": command["requestId"],
                "code": 0,
                "state": command["input"],
                "virtual": True,
            }
        if not self.client.is_connected():
            raise ServiceError("TIMEOUT_BEFORE_PUBLISH", "MQTT is disconnected", 504)
        rid = command["requestId"]
        waiter = {"scope": (pid, did), "done": threading.Event(), "result": None}
        timeout = command.get("timeoutMs", 10000) / 1000
        deadline = time.monotonic() + timeout
        with self.lock:
            self.pending[rid] = waiter
        try:
            result = self.client.publish(
                render_topic(TOPICS["deviceCommands"], {"productId": pid, "deviceId": did}),
                json.dumps(command),
                qos=1,
            )
            if result.rc:
                raise ServiceError("TIMEOUT_BEFORE_PUBLISH", "MQTT publish failed", 504)
            self.service.mark_published(rid)
            if not waiter["done"].wait(max(0, deadline - time.monotonic())):
                raise TimeoutError()
            return waiter["result"]
        finally:
            with self.lock:
                self.pending.pop(rid, None)
