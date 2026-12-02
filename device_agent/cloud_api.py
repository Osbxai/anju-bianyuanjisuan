"""Authenticated cloud job routes shared by the existing console."""

import hashlib
import json
from pathlib import Path

from device_agent.device_service import ServiceError


class CloudApi:
    def __init__(self, store, devices):
        self.store, self.devices = store, devices
        from device_agent.config import RuntimeConfigStore
        self.settings = RuntimeConfigStore(Path(devices.path).parent if devices.path != ":memory:" else None)
        from device_agent.admission import Admission

        self.admission = Admission(devices)
        from device_agent.scenes import Scenes

        self.scenes = Scenes(self)

    def submit(self, data, key):
        self.admission.require("cloud-runs")
        if not isinstance(key, str) or not 1 <= len(key) <= 128:
            raise ServiceError("IDEMPOTENCY_REQUIRED", "Idempotency-Key required")
        if not isinstance(data, dict) or set(data) - {"productId", "deviceId", "message"}:
            raise ServiceError("INVALID_REQUEST", "Invalid cloud task")
        if not isinstance(data.get("message"), str) or not 0 < len(data["message"]) <= 8000:
            raise ServiceError("INVALID_PROMPT", "Message required")
        self.devices.inspect(data.get("productId"), data.get("deviceId"))
        spec = self.devices.product(data["productId"])
        revision = hashlib.sha256(json.dumps(spec, sort_keys=True).encode()).hexdigest()
        config = self.settings.snapshot()
        config_digest = hashlib.sha256(json.dumps(config, sort_keys=True).encode()).hexdigest()
        payload = {**data, "deviceSpec": spec, "configurationDigest": config_digest,
                   "productPolicy": self.devices.product_policy(data["productId"]),
                   "configurationSnapshot": self.settings._secrets(config, True)}
        return self.store.enqueue(key, payload, revision)
