"""Bounded read-only speech reply cache; effects are never cached."""

import json
import math
import os
import re
import threading
import time
import urllib.request
from collections import OrderedDict
from difflib import SequenceMatcher
from uuid import uuid4


def normalize(text):
    text = text.translate(
        str.maketrans(
            {
                "請": "请",
                "檢": "检",
                "設": "设",
                "備": "备",
                "狀": "状",
                "態": "态",
                "讀": "读",
                "詢": "询",
                "當": "当",
                "這": "这",
                "個": "个",
                "虛": "虚",
                "擬": "拟",
            }
        )
    ).lower()
    return re.sub(r"[\W_]+", "", text)


def cacheable_status_query(text):
    text = normalize(text)
    for polite in ("请", "帮我", "一下", "当前", "现在", "这个", "虚拟", "的"):
        text = text.replace(polite, "")
    return (
        re.fullmatch(r"((检查|查看|读取|查询)设备(状态)?|设备状态(查询|检查|查看|读取))", text)
        is not None
    )


def unit_vector(values):
    if not isinstance(values, (list, tuple)) or not 1 <= len(values) <= 4096:
        return None
    try:
        if any(type(value) not in (int, float) or not math.isfinite(value) for value in values):
            return None
        norm = math.sqrt(math.fsum(value * value for value in values))
        if not math.isfinite(norm) or norm <= 0:
            return None
        return tuple(value / norm for value in values)
    except (OverflowError, ValueError):
        return None


class EmbeddingClient:
    def __init__(self, configuration):
        self.configuration = configuration

    def settings(self):
        settings = self.configuration().get("voice", {}).get("embedding", {})
        return {
            key: os.environ.get("VOICE_EMBEDDING_" + environment, settings.get(key, ""))
            for key, environment in [
                ("baseUrl", "BASE_URL"),
                ("model", "MODEL"),
                ("apiKey", "API_KEY"),
            ]
        }

    @property
    def enabled(self):
        settings = self.settings()
        return bool(
            self.configuration().get("voice", {}).get("semanticCacheEnabled", False)
            and settings["baseUrl"]
            and settings["model"]
        )

    def __call__(self, text):
        settings = self.settings()
        if not settings["baseUrl"] or not settings["model"]:
            return None
        body = json.dumps({"model": settings["model"], "input": text}).encode()
        headers = {"Content-Type": "application/json"}
        if settings["apiKey"]:
            headers["Authorization"] = "Bearer " + settings["apiKey"]
        request = urllib.request.Request(
            settings["baseUrl"].rstrip("/") + "/embeddings", data=body, headers=headers
        )
        with urllib.request.urlopen(request, timeout=2) as response:
            raw = response.read(262145)
        if len(raw) > 262144:
            return None
        return unit_vector(json.loads(raw)["data"][0]["embedding"])


class VoiceCache:
    def __init__(self, ttl=60, max_bytes=8 * 1024 * 1024, clock=time.monotonic):
        self.ttl, self.max_bytes, self.clock = ttl, max_bytes, clock
        self.entries = OrderedDict()
        self.lock = threading.RLock()
        self.hits = {"lexical": 0, "semantic": 0}
        self.misses = 0
        self.enrich_slots = threading.BoundedSemaphore(2)

    def _expire(self):
        for identity, entry in list(self.entries.items()):
            if entry["expires"] <= self.clock():
                del self.entries[identity]

    def expire(self):
        with self.lock:
            self._expire()

    def clear(self):
        with self.lock:
            self.entries.clear()

    def put(self, scope, query, text, frames, vector=None):
        frames = tuple(bytes(frame) for frame in frames)
        size = sum(map(len, frames)) + len(text.encode())
        if size > self.max_bytes:
            return None
        identity = uuid4().hex
        now = self.clock()
        with self.lock:
            self._expire()
            for key, entry in list(self.entries.items()):
                if entry["scope"] == scope and entry["query"] == normalize(query):
                    del self.entries[key]
            while self.entries and (
                len(self.entries) >= 32
                or sum(entry["bytes"] for entry in self.entries.values()) + size > self.max_bytes
            ):
                self.entries.popitem(last=False)
            self.entries[identity] = {
                "scope": scope,
                "query": normalize(query),
                "text": text,
                "frames": frames,
                "vector": unit_vector(vector),
                "created": now,
                "expires": now + self.ttl,
                "bytes": size,
            }
        return identity

    def enrich(self, identity, query, embedder):
        if not identity or not embedder or not self.enrich_slots.acquire(blocking=False):
            return

        def work():
            try:
                vector = unit_vector(embedder(normalize(query)))
                with self.lock:
                    if identity in self.entries:
                        self.entries[identity]["vector"] = vector
            except Exception:
                pass
            finally:
                self.enrich_slots.release()

        threading.Thread(target=work, daemon=True).start()

    def _miss(self):
        with self.lock:
            self.misses += 1
        return None

    def render(self):
        with self.lock:
            self._expire()
            lines = [
                f"device_agent_voice_cache_entries {len(self.entries)}",
                f"device_agent_voice_cache_bytes {sum(entry['bytes'] for entry in self.entries.values())}",
                f"device_agent_voice_cache_miss_total {self.misses}",
            ]
            lines.extend(
                f'device_agent_voice_cache_hit_total{{kind="{kind}"}} {count}'
                for kind, count in self.hits.items()
            )
            return ("\n".join(lines) + "\n").encode()

    def get(self, scope, query, embedder=None):
        query = normalize(query)
        with self.lock:
            self._expire()
            candidates = [
                (identity, dict(entry))
                for identity, entry in self.entries.items()
                if entry["scope"] == scope
            ]
        if not candidates:
            return self._miss()
        ranked = sorted(
            (
                (SequenceMatcher(None, query, entry["query"]).ratio(), identity, entry)
                for identity, entry in candidates
            ),
            key=lambda item: item[0],
            reverse=True,
        )
        if ranked[0][0] >= 0.75:
            _, identity, entry = ranked[0]
            kind = "lexical"
        elif embedder:
            try:
                vector = unit_vector(embedder(query))
            except Exception:
                return self._miss()
            if vector is None:
                return self._miss()
            ranked = sorted(
                (
                    (math.fsum(a * b for a, b in zip(vector, entry["vector"])), identity, entry)
                    for identity, entry in candidates
                    if entry["vector"] is not None and len(entry["vector"]) == len(vector)
                ),
                key=lambda item: item[0],
                reverse=True,
            )
            if (
                not ranked
                or ranked[0][0] < 0.9
                or (len(ranked) > 1 and ranked[0][0] - ranked[1][0] < 0.03)
            ):
                return self._miss()
            _, identity, entry = ranked[0]
            kind = "semantic"
        else:
            return self._miss()
        with self.lock:
            current = self.entries.get(identity)
            if current is None or current["expires"] <= self.clock():
                return self._miss()
            self.entries.move_to_end(identity)
            self.hits[kind] += 1
        return {**entry, "match": kind, "ageSeconds": round(self.clock() - entry["created"], 2)}
