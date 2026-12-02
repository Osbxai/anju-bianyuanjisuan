"""Telegram long-poll adapter with explicit chat bindings and durable update state."""

import json
import threading
import urllib.request

from device_agent.device_service import ServiceError


class TelegramChannel:
    def __init__(self, service, agent, token, bindings, transport=None):
        self.service, self.agent, self.token, self.bindings = service, agent, token, bindings
        self.transport = transport or self.request
        self.stop = threading.Event()
        with service.lock, service.db:
            service.db.executescript("""
                CREATE TABLE IF NOT EXISTS telegram_updates(
                    id INTEGER PRIMARY KEY,status TEXT NOT NULL,result TEXT);
                CREATE TABLE IF NOT EXISTS telegram_cursor(
                    id INTEGER PRIMARY KEY CHECK(id=1),offset INTEGER NOT NULL);
                INSERT OR IGNORE INTO telegram_cursor VALUES(1,0);
            """)
            service.db.execute("UPDATE telegram_updates SET status='failed' WHERE status='running'")

    def request(self, method, data):
        req = urllib.request.Request(
            "https://api.telegram.org/bot" + self.token + "/" + method,
            data=json.dumps(data).encode(),
            headers={"Content-Type": "application/json"},
        )
        try:
            with urllib.request.urlopen(req, timeout=35) as response:
                result = json.load(response)
        except Exception:
            raise ServiceError("TELEGRAM_UNAVAILABLE", "Telegram request failed", 503)
        if not result.get("ok"):
            raise ServiceError("TELEGRAM_REJECTED", "Telegram rejected request", 502)
        return result["result"]

    def handle(self, update):
        metrics = getattr(self.agent, "channels", None)
        if metrics:
            metrics.received("im")
        try:
            result = self._handle(update)
            if result == "failed" and metrics:
                metrics.failure("im")
            return result
        except Exception:
            if metrics:
                metrics.failure("im")
            raise

    def _handle(self, update):
        uid = update.get("update_id")
        if type(uid) is not int or uid < 0:
            raise ServiceError("INVALID_UPDATE", "Invalid update identifier")
        message = update.get("message") or {}
        chat = str((message.get("chat") or {}).get("id", ""))
        text = message.get("text")
        with self.service.lock, self.service.db:
            existing = self.service.db.execute(
                "SELECT status,result FROM telegram_updates WHERE id=?", (uid,)
            ).fetchone()
            if existing:
                return existing["status"]
            self.service.db.execute("INSERT INTO telegram_updates VALUES(?,'running',NULL)", (uid,))
        status = "ignored"
        answer = None
        if chat in self.bindings and isinstance(text, str) and 0 < len(text) <= 8000:
            pid, did = self.bindings[chat]
            try:
                events = list(
                    self.agent.turn(
                        pid,
                        did,
                        text,
                        session_id="telegram-" + chat,
                        allowed_tools={"inspect_device", "use_command", "log_event"},
                    )
                )
                answer = events[-1]["content"]
                status = "completed"
            except Exception as exc:
                answer = "任务执行失败，错误代码 " + getattr(exc, "code", "AGENT_FAILED")
                status = "failed"
        # Store the result before external delivery. A retry never repeats device effects.
        with self.service.lock, self.service.db:
            self.service.db.execute(
                "UPDATE telegram_updates SET status=?,result=? WHERE id=?", (status, answer, uid)
            )
        if answer:
            self.transport("sendMessage", {"chat_id": chat, "text": answer[:4096]})
        return status

    def run(self):
        while not self.stop.is_set():
            try:
                with self.service.lock:
                    offset = self.service.db.execute(
                        "SELECT offset FROM telegram_cursor WHERE id=1"
                    ).fetchone()[0]
                updates = self.transport(
                    "getUpdates", {"offset": offset, "timeout": 25, "allowed_updates": ["message"]}
                )
                for update in updates:
                    if self.stop.is_set():
                        break
                    self.handle(update)
                    with self.service.lock, self.service.db:
                        self.service.db.execute(
                            "UPDATE telegram_cursor SET offset=? WHERE id=1",
                            (update["update_id"] + 1,),
                        )
            except Exception:
                self.stop.wait(5)
