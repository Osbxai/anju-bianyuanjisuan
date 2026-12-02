"""Durable SSE events survive client disconnects while the worker continues."""

import hashlib
import json
import threading
from uuid import uuid4

from device_agent.device_service import ServiceError


def normalize_chat(data):
    """Accept a single-element deviceIds alias without broadening device scope."""
    data = dict(data)
    if "deviceIds" in data:
        ids = data["deviceIds"]
        if not isinstance(ids, list) or len(ids) != 1 or not isinstance(ids[0], str) or not ids[0]:
            raise ServiceError("INVALID_DEVICE_SCOPE", "Select exactly one device")
        if "deviceId" in data and data["deviceId"] != ids[0]:
            raise ServiceError("INVALID_DEVICE_SCOPE", "deviceId and deviceIds must agree")
        data["deviceId"] = ids[0]
    return data


class Streams:
    def __init__(self, service, agent):
        self.service, self.agent = service, agent
        self.lock = threading.Lock()
        self.running = {}
        self.workers = set()
        self.closing = False
        with service.lock, service.db:
            service.db.executescript("""
                CREATE TABLE IF NOT EXISTS chat_runs(id TEXT PRIMARY KEY,session TEXT,status TEXT);
                CREATE TABLE IF NOT EXISTS chat_events(id INTEGER PRIMARY KEY,run_id TEXT,body TEXT);
                CREATE TABLE IF NOT EXISTS chat_idempotency(key TEXT PRIMARY KEY,digest TEXT NOT NULL,run_id TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS chat_run_scopes(run_id TEXT PRIMARY KEY,product_id TEXT,device_id TEXT);
            """)
            for row in service.db.execute(
                "SELECT id FROM chat_runs WHERE status='running'"
            ).fetchall():
                self.append(row[0], {"type": "error", "code": "PROCESS_RESTARTED"})
            service.db.execute("UPDATE chat_runs SET status='failed' WHERE status='running'")

    def append(self, rid, event):
        with self.service.lock, self.service.db:
            self.service.db.execute(
                "INSERT INTO chat_events(run_id,body) VALUES(?,?)", (rid, json.dumps(event))
            )

    def start(self, data, key=None, visual_context=None):
        data = normalize_chat(data)
        allowed_tools = None
        if data.get("quickAction") is not None:
            from device_agent.prompt_tasks import QUICK_ACTIONS

            action = next(
                (item for item in QUICK_ACTIONS if item["id"] == data["quickAction"]), None
            )
            if action is None:
                raise ServiceError("INVALID_QUICK_ACTION", "Unknown quick action")
            data["message"] = action["message"]
            allowed_tools = set(action["tools"])
        sid = self.service.identifier(data.get("sessionId", "default"))
        self.service.inspect(data.get("productId"), data.get("deviceId"))
        if not isinstance(data.get("message"), str) or not 0 < len(data["message"]) <= 8000:
            raise ServiceError("INVALID_PROMPT", "Message required")
        if key is not None and (not isinstance(key, str) or not 1 <= len(key) <= 128):
            raise ServiceError("INVALID_IDEMPOTENCY_KEY", "Key must be 1..128 characters")
        digest = hashlib.sha256(
            json.dumps(
                [
                    data.get("productId"),
                    data.get("deviceId"),
                    sid,
                    data["message"],
                    data.get("quickAction"),
                    visual_context.get("frameIds") if visual_context else None,
                    visual_context.get("owner") if visual_context else None,
                ],
                sort_keys=True,
            ).encode()
        ).hexdigest()
        with self.lock, self.service.lock, self.service.db:
            if self.closing:
                raise ServiceError("GATEWAY_STOPPING", "Gateway is stopping", 503)
            if key is not None:
                previous = self.service.db.execute(
                    "SELECT digest,run_id FROM chat_idempotency WHERE key=?", (key,)
                ).fetchone()
                if previous:
                    if previous["digest"] != digest:
                        raise ServiceError(
                            "IDEMPOTENCY_CONFLICT", "Key reused for another request", 409
                        )
                    return previous["run_id"]
            if sid in self.running:
                raise ServiceError("SESSION_BUSY", "Session already running", 409)
            if len(self.running) >= 8:
                raise ServiceError("ADMISSION_LIMIT", "At most eight concurrent chat runs", 429)
            rid = uuid4().hex
            stop = threading.Event()
            self.service.db.execute(
                "INSERT INTO chat_run_scopes VALUES(?,?,?)",
                (rid, data["productId"], data["deviceId"]),
            )
            self.service.db.execute("INSERT INTO chat_runs VALUES(?,?,?)", (rid, sid, "running"))
            if key is not None:
                self.service.db.execute(
                    "INSERT INTO chat_idempotency VALUES(?,?,?)", (key, digest, rid)
                )
            self.running[sid] = stop

        def work():
            status = "completed"
            try:
                for event in self.agent.turn(
                    data["productId"],
                    data["deviceId"],
                    data["message"],
                    session_id=sid,
                    cancel=stop,
                    allowed_tools=allowed_tools,
                    visual_context=visual_context,
                ):
                    self.append(rid, event)
            except Exception as exc:
                status = "failed"
                self.append(rid, {"type": "error", "code": getattr(exc, "code", "AGENT_FAILED")})
            finally:
                if visual_context and getattr(self.agent, "visual_context", None):
                    self.agent.visual_context.clear(visual_context)
                with self.service.lock, self.service.db:
                    self.service.db.execute(
                        "UPDATE chat_runs SET status=? WHERE id=?", (status, rid)
                    )
                with self.lock:
                    self.running.pop(sid, None)
                    self.workers.discard(threading.current_thread())

        worker = threading.Thread(target=work, daemon=True)
        with self.lock:
            if self.closing:
                self.running.pop(sid, None)
                with self.service.lock, self.service.db:
                    self.service.db.execute(
                        "UPDATE chat_runs SET status='failed' WHERE id=?", (rid,)
                    )
                raise ServiceError("GATEWAY_STOPPING", "Gateway is stopping", 503)
            self.workers.add(worker)
            worker.start()
        return rid

    def interrupt(self, sid):
        with self.lock:
            stop = self.running.get(sid)
            if stop:
                stop.set()
        return bool(stop)

    def read(self, rid, after):
        with self.service.lock:
            run = self.service.db.execute(
                "SELECT status FROM chat_runs WHERE id=?", (rid,)
            ).fetchone()
            if not run:
                raise ServiceError("NOT_FOUND", "Run not found", 404)
            rows = self.service.db.execute(
                "SELECT id,body FROM chat_events WHERE run_id=? AND id>? ORDER BY id", (rid, after)
            ).fetchall()
        return [(r[0], json.loads(r[1])) for r in rows], run[0]

    def shutdown(self, timeout=35):
        import time

        with self.lock:
            self.closing = True
            for stop in self.running.values():
                stop.set()
            workers = list(self.workers)
        deadline = time.monotonic() + timeout
        for worker in workers:
            worker.join(max(0, deadline - time.monotonic()))
        return not any(worker.is_alive() for worker in workers)

    def interrupt_run(self, rid):
        with self.lock, self.service.lock:
            row = self.service.db.execute(
                "SELECT session,status FROM chat_runs WHERE id=?", (rid,)
            ).fetchone()
            if not row or row["status"] != "running":
                return False
            stop = self.running.get(row["session"])
            if stop:
                stop.set()
            return bool(stop)
