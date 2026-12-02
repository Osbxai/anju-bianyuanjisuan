"""Bounded in-memory visual evidence, isolated by authenticated session."""

import time
from collections import deque
from threading import Lock
from uuid import uuid4

from device_agent.device_service import ServiceError


class FrameStore:
    max_bytes = 6 * 1024 * 1024

    def __init__(self, clock=time.monotonic):
        self.clock = clock
        self.frames = {}
        self.lock = Lock()

    def _expire(self, now):
        for session, frames in list(self.frames.items()):
            while frames and frames[0][0] <= now:
                frames.popleft()
            if not frames:
                del self.frames[session]

    def expire(self):
        with self.lock:
            self._expire(self.clock())

    def add(self, session, mime, body):
        if mime not in ("image/jpeg", "image/png"):
            raise ServiceError("INVALID_MIME", "Expected JPEG or PNG")
        if len(body) > self.max_bytes:
            raise ServiceError("FRAME_TOO_LARGE", "Maximum frame size is 6 MiB", 413)
        signature = b"\xff\xd8\xff" if mime == "image/jpeg" else b"\x89PNG\r\n\x1a\n"
        if not body.startswith(signature):
            raise ServiceError("INVALID_IMAGE", "Image signature does not match MIME")
        frame_id = uuid4().hex
        with self.lock:
            now = self.clock()
            self._expire(now)
            if session not in self.frames and len(self.frames) >= 32:
                raise ServiceError("FRAME_CAPACITY", "Frame sessions at capacity", 429)
            frames = self.frames.setdefault(session, deque(maxlen=20))
            used = sum(len(f[3]) for group in self.frames.values() for f in group)
            reclaimed = len(frames[0][3]) if len(frames) == 20 else 0
            if used - reclaimed + len(body) > 128 * 1024 * 1024:
                raise ServiceError("FRAME_CAPACITY", "Frame store at capacity", 429)
            frames.append((now + 900, frame_id, mime, body))
        return {"id": frame_id, "mimeType": mime, "bytes": len(body)}

    def latest(self, session, count):
        if not 1 <= count <= 3:
            raise ServiceError("INVALID_COUNT", "Choose one to three frames")
        with self.lock:
            self._expire(self.clock())
            return list(self.frames.get(session, ()))[-count:]

    def select(self, session, identities):
        with self.lock:
            self._expire(self.clock())
            available = {frame[1]: frame for frame in self.frames.get(session, ())}
            if not identities or any(identity not in available for identity in identities):
                raise ServiceError(
                    "NO_VISUAL_CONTEXT",
                    "Visual frame unavailable in this authenticated session",
                    404,
                )
            return [available[identity] for identity in identities]

    def discard(self, session, identities):
        with self.lock:
            existing = self.frames.get(session)
            if existing is not None:
                retained = deque(
                    (frame for frame in existing if frame[1] not in identities), maxlen=20
                )
                if retained:
                    self.frames[session] = retained
                else:
                    self.frames.pop(session, None)

    def clear(self, session):
        with self.lock:
            self.frames.pop(session, None)
