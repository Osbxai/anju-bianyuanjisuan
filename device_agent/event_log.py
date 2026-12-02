"""Bounded JSONL logs with daily/size rotation and best-effort file writes."""

import json
import queue
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path


class EventLog:
    levels = {"debug": 10, "info": 20, "warn": 30, "error": 40}

    def __init__(
        self, directory, level="info", max_bytes=50 * 1024 * 1024, io_timeout=5, capacity=100
    ):
        self.directory = Path(directory)
        self.level = level
        self.max_bytes = max_bytes
        self.lock = threading.RLock()
        self.failures = 0
        self.dropped = 0
        self.io_timeout = io_timeout
        self.fatal = threading.Event()
        self.on_fatal = None
        self.pending = queue.Queue(maxsize=capacity)
        self.writer = threading.Thread(target=self._drain, daemon=True)
        self.writer.start()

    def write(self, module, msg, level="info", detail=None):
        if self.levels[level] < self.levels.get(self.level, 20):
            return

        def redact(value):
            if isinstance(value, dict):
                return {
                    key: (
                        "***"
                        if any(
                            term in key.lower()
                            for term in ("key", "secret", "password", "token", "authorization")
                        )
                        else redact(item)
                    )
                    for key, item in value.items()
                }
            if isinstance(value, list):
                return [redact(item) for item in value]
            return value

        now = datetime.now(timezone.utc)
        row = {"time": now.isoformat(), "level": level, "module": module, "msg": msg}
        if detail is not None:
            row["detail"] = redact(detail)
        line = json.dumps(row, ensure_ascii=False, default=str)
        if len(line.encode()) > 8191:
            row.pop("detail", None)
            row["msg"] = str(msg).encode()[:6000].decode(errors="ignore")
            row["truncated"] = True
            line = json.dumps(row, ensure_ascii=False)
            while len(line.encode()) > 8191:
                row["msg"] = row["msg"][: len(row["msg"]) // 2]
                line = json.dumps(row, ensure_ascii=False)
        try:
            print(line, flush=True)
        except (OSError, ValueError):
            pass
        if self.fatal.is_set():
            return
        job = {"line": line, "now": now, "done": threading.Event(), "timedOut": False}
        try:
            self.pending.put_nowait(job)
        except queue.Full:
            self._failure(dropped=True)
            return
        if not job["done"].wait(self.io_timeout):
            with self.lock:
                if job["done"].is_set():
                    return
                job["timedOut"] = True
            self._failure()

    def _failure(self, dropped=False):
        with self.lock:
            if dropped:
                self.dropped += 1
            else:
                self.failures += 1
            notify = (self.failures >= 20 or self.dropped >= 100) and not self.fatal.is_set()
            if notify:
                self.fatal.set()
        if notify:
            try:
                print(
                    json.dumps(
                        {
                            "time": datetime.now(timezone.utc).isoformat(),
                            "level": "error",
                            "module": "Logging",
                            "msg": "Log sink fatal threshold reached",
                            "failures": self.failures,
                            "dropped": self.dropped,
                        }
                    ),
                    flush=True,
                )
            except (OSError, ValueError):
                pass
            if self.on_fatal:
                self.on_fatal()

    def _drain(self):
        while True:
            job = self.pending.get()
            try:
                if job is None:
                    return
                failed = False
                try:
                    self._append(job["line"], job["now"])
                except Exception:
                    failed = True
                with self.lock:
                    count_failure = failed and not job["timedOut"]
                    if not failed and not job["timedOut"]:
                        self.failures = 0
                    if count_failure:
                        self._failure()
                    job["done"].set()
            finally:
                self.pending.task_done()

    def _append(self, line, now):
        self.directory.mkdir(parents=True, exist_ok=True)
        path = self.directory / ("device-agent-" + now.strftime("%Y-%m-%d") + ".log")
        if path.exists() and path.stat().st_size + len(line.encode()) + 1 > self.max_bytes:
            path.replace(path.with_suffix(".log.1"))
        with path.open("a", encoding="utf-8") as stream:
            stream.write(line + "\n")
        files = sorted(
            self.directory.glob("device-agent-*.log*"),
            key=lambda item: item.stat().st_mtime,
            reverse=True,
        )
        total = 0
        cutoff = (now - timedelta(days=14)).timestamp()
        for item in files:
            stat = item.stat()
            total += stat.st_size
            if stat.st_mtime < cutoff or total > 1024 * 1024 * 1024:
                item.unlink()

    def close(self, timeout=5):
        import time

        deadline = time.monotonic() + timeout
        try:
            self.pending.put(None, timeout=timeout)
        except queue.Full:
            return False
        self.writer.join(max(0, deadline - time.monotonic()))
        return not self.writer.is_alive()
