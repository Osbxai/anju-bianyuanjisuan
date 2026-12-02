"""Private JSONL session journals with atomic replacement and tool-signature rotation."""

import hashlib
import json
import os
import shutil
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

from device_agent.device_service import ServiceError


class SessionFiles:
    def __init__(self, database):
        self.root = Path(database).parent / "sessions" if str(database) != ":memory:" else None
        self.active = {}

    def directory(self, scope):
        parts = json.loads(scope)
        if (
            not isinstance(parts, list)
            or len(parts) != 3
            or any(
                not isinstance(item, str)
                or not item
                or "/" in item
                or "\\" in item
                or any(ord(char) < 32 or ord(char) == 127 for char in item)
                for item in parts
            )
        ):
            raise ServiceError("INVALID_SESSION_SCOPE", "Invalid session scope")
        folder = self.root / hashlib.sha256(scope.encode()).hexdigest()
        if (
            self.root.is_symlink()
            or getattr(self.root, "is_junction", lambda: False)()
            or folder.is_symlink()
            or getattr(folder, "is_junction", lambda: False)()
            or not folder.resolve().is_relative_to(self.root.resolve())
        ):
            raise ServiceError("PATH_DENIED", "Session directory outside state root", 403)
        return folder

    def load(self, scope, signature):
        if self.root is None:
            return None
        folder = self.directory(scope)
        if not folder.exists():
            self.active.pop(scope, None)
            return None
        files = sorted(
            folder.glob("*.jsonl"), key=lambda path: path.stat().st_mtime_ns, reverse=True
        )
        for path in files:
            try:
                if path.is_symlink() or path.stat().st_size > 4 * 1024 * 1024:
                    continue
                with path.open(encoding="utf-8") as stream:
                    header = json.loads(stream.readline())
                    if (
                        not isinstance(header, dict)
                        or header.get("type") != "session"
                        or not isinstance(header.get("id"), str)
                        or header.get("scope") != json.loads(scope)
                    ):
                        continue
                    if header.get("toolSignature") != signature:
                        self.active.pop(scope, None)
                        return []
                    messages = []
                    for line in stream:
                        record = json.loads(line)
                        message = (
                            record.get("message")
                            if isinstance(record, dict) and record.get("type") == "message"
                            else None
                        )
                        if not isinstance(message, dict) or message.get("role") not in (
                            "user",
                            "assistant",
                            "tool",
                        ):
                            raise ValueError("Invalid message")
                        messages.append(message)
                self.active[scope] = (path, header)
                return messages[-40:]
            except (ValueError, OSError, RecursionError):
                continue
        self.active.pop(scope, None)
        return [] if files else None

    def save(self, scope, signature, messages):
        if self.root is None:
            return
        folder = self.directory(scope)
        from device_agent.private_files import protect

        # Windows mode bits are ignored by the OS but Python may still build a
        # protected DACL from them, so owner-only access is enforced by protect().
        mode = 0o700 if os.name != "nt" else 0o777
        self.root.mkdir(parents=True, exist_ok=True, mode=mode)
        protect(self.root, directory=True)
        folder.mkdir(parents=True, exist_ok=True, mode=mode)
        protect(folder, directory=True)
        active = self.active.get(scope)
        if active and active[1]["toolSignature"] == signature:
            path, header = active
        else:
            identity = uuid4().hex
            header = {
                "type": "session",
                "version": 1,
                "id": identity,
                "timestamp": datetime.now(timezone.utc).isoformat(),
                "scope": json.loads(scope),
                "toolSignature": signature,
            }
            path = folder / (
                datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ") + "-" + identity + ".jsonl"
            )
        fd, temporary = tempfile.mkstemp(dir=folder, prefix=".session-")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as stream:
                stream.write(json.dumps(header, ensure_ascii=False) + "\n")
                for message in messages[-40:]:
                    stream.write(
                        json.dumps({"type": "message", "message": message}, ensure_ascii=False)
                        + "\n"
                    )
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temporary, path)
            self.active[scope] = (path, header)
        finally:
            if os.path.exists(temporary):
                os.unlink(temporary)

    def clear(self, scope):
        if self.root is None:
            return
        folder = self.directory(scope)
        if folder.exists():
            shutil.rmtree(folder)
        self.active.pop(scope, None)
