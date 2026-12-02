"""Load local secrets without logging or overriding explicit environment."""

import os
from pathlib import Path


def load_local_env():
    path = Path(os.environ.get("EDGE_CARE_ENV_FILE", Path(__file__).resolve().parents[1] / ".env"))
    if path.exists():
        for line in path.read_text(encoding="utf-8").splitlines():
            if "=" in line and not line.lstrip().startswith("#"):
                key, value = line.split("=", 1)
                if key in (
                    "VOICE_MODEL_CACHE_DIR",
                    "MQTT_HOST",
                    "MQTT_PORT",
                    "DATABASE_DRIVER",
                    "DATABASE_URL",
                    "DEVICE_AGENT_VAULT_KEY",
                    "TELEGRAM_BOT_TOKEN",
                    "TELEGRAM_CHAT_BINDINGS",
                ) or key.startswith(
                    (
                        "AGENT_MODEL_",
                        "DECISION_MODEL_",
                        "VISION_MODEL_",
                        "OIDC_",
                        "DINGTALK_",
                        "FEISHU_",
                        "HTTP_TLS_",
                        "VOICE_TLS_",
                        "VOICE_EMBEDDING_",
                    )
                ):
                    os.environ.setdefault(key, value)


def secret_field(key):
    name = key.lower()
    return name.endswith(
        ("key", "token", "secret", "password", "authorization")
    ) or name.startswith("authorization")


def default_config():
    return {
        "version": 1,
        "cloud": {"worker": False},
        "mqtt": {
            "brokerUrl": "mqtt://127.0.0.1:21885",
            "keepAliveSeconds": 60,
            "autoReconnect": True,
            "reconnectPeriodMs": 1000,
            "cleanStart": True,
        },
        "models": {},
        "iotPlatform": {"providerId": "default", "config": {}},
        "voice": {"enabled": False},
        "im": {},
        "logging": {"level": "info"},
        "aiCredits": {"enabled": False},
        "permissions": {"writeFile": False, "executeCommand": False, "toolEditorMutations": False},
    }


def config_schema():
    return {
        "type": "object",
        "additionalProperties": False,
        "properties": {
            "version": {"type": "integer", "minimum": 1},
            "cloud": {
                "type": "object",
                "additionalProperties": False,
                "properties": {"worker": {"type": "boolean"}},
            },
            "mqtt": {
                "type": "object",
                "additionalProperties": False,
                "properties": {
                    "brokerUrl": {
                        "type": "string",
                        "minLength": 1,
                        "urlSchemes": ["mqtt", "mqtts"],
                    },
                    "wsUrl": {"type": "string", "urlSchemes": ["ws", "wss"]},
                    "clientId": {"type": "string"},
                    "keepAliveSeconds": {"type": "integer", "minimum": 1},
                    "autoReconnect": {"type": "boolean"},
                    "reconnectPeriodMs": {"type": "integer", "minimum": 1},
                    "cleanStart": {"type": "boolean"},
                },
            },
            "models": {
                "type": "object",
                "additionalProperties": False,
                "properties": {
                    name: {
                        "type": "object",
                        "additionalProperties": False,
                        "properties": {
                            "provider": {
                                "type": "string",
                                "enum": [
                                    "openai",
                                    "anthropic",
                                    "volcengine",
                                    "dashscope",
                                    "openai-compatible",
                                ],
                            },
                            "baseUrl": {"type": "string", "urlSchemes": ["http", "https"]},
                            "model": {"type": "string"},
                            "apiKey": {"type": "string"},
                            "temperature": {"type": "number", "minimum": 0, "maximum": 2},
                            "maxTokens": {"type": "integer", "minimum": 1},
                            **({"maxIterations": {"type": "integer", "minimum": 1, "maximum": 40}}
                               if name == "agent" else {}),
                        },
                    }
                    for name in ("agent", "vision", "decision")
                },
            },
            "iotPlatform": {
                "type": "object",
                "additionalProperties": False,
                "properties": {
                    "providerId": {"type": "string", "enum": ["default"]},
                    "config": {"type": "object"},
                },
            },
            "voice": {
                "type": "object",
                "additionalProperties": False,
                "properties": {
                    "enabled": {"type": "boolean"},
                    "cacheEnabled": {"type": "boolean"},
                    "fastStatusEnabled": {"type": "boolean"},
                    "semanticCacheEnabled": {"type": "boolean"},
                    "embedding": {
                        "type": "object",
                        "additionalProperties": False,
                        "properties": {
                            "baseUrl": {"type": "string", "urlSchemes": ["http", "https"]},
                            "model": {"type": "string"},
                            "apiKey": {"type": "string"},
                        },
                    },
                    "provider": {"type": "string", "enum": ["browser", "local-whisper"]},
                    "model": {"type": "string"},
                    "modelCache": {"type": "string"},
                    "port": {"type": "integer", "minimum": 1, "maximum": 65535},
                },
            },
            "im": {"type": "object"},
            "logging": {
                "type": "object",
                "additionalProperties": False,
                "properties": {
                    "level": {"type": "string", "enum": ["debug", "info", "warn", "error"]}
                },
            },
            "aiCredits": {
                "type": "object",
                "additionalProperties": False,
                "properties": {
                    "enabled": {"type": "boolean"},
                    "monthlyTokenLimit": {"type": "integer", "minimum": 1},
                    "inputRatePerMillion": {"type": "number", "minimum": 0},
                    "outputRatePerMillion": {"type": "number", "minimum": 0},
                },
            },
            "permissions": {
                "type": "object",
                "additionalProperties": False,
                "properties": {
                    "tools": {"type": "array", "items": {"type": "string"}},
                    "writeFile": {"type": "boolean"},
                    "executeCommand": {"type": "boolean"},
                    "toolEditorMutations": {"type": "boolean"},
                    "workspaceRoot": {"type": "string"},
                    "commandAllowlist": {"type": "array", "items": {"type": "string"}},
                },
            },
        },
    }


def validate_config(data, schema=None, path="$"):
    schema = config_schema() if schema is None else schema
    kind = schema.get("type")
    valid = {
        "object": isinstance(data, dict),
        "array": isinstance(data, list),
        "string": isinstance(data, str),
        "integer": type(data) is int,
        "boolean": type(data) is bool,
        "number": type(data) in (int, float),
    }
    if kind and not valid[kind]:
        raise ValueError(path + ": expected " + kind)
    if kind == "number":
        import math

        if not math.isfinite(data):
            raise ValueError(path + ": finite number required")
    if "minLength" in schema and len(data) < schema["minLength"]:
        raise ValueError(path + ": too short")
    if schema.get("urlSchemes") and data:
        from urllib.parse import urlsplit

        url = urlsplit(data)
        if (
            url.scheme not in schema["urlSchemes"]
            or not url.hostname
            or url.username
            or url.password
        ):
            raise ValueError(path + ": invalid URL")
    if "enum" in schema and data not in schema["enum"]:
        raise ValueError(path + ": invalid value")
    if "minimum" in schema and data < schema["minimum"]:
        raise ValueError(path + ": below minimum")
    if "maximum" in schema and data > schema["maximum"]:
        raise ValueError(path + ": above maximum")
    if kind == "object":
        props = schema.get("properties", {})
        for key, value in data.items():
            if key not in props:
                if schema.get("additionalProperties") is False:
                    raise ValueError(path + "." + key + ": unknown field")
            else:
                validate_config(value, props[key], path + "." + key)
    if kind == "array":
        for index, value in enumerate(data):
            validate_config(value, schema.get("items", {}), path + "." + str(index))
    return data


def load_runtime_config(home=None, strict=False):
    import copy
    import json

    home = Path(
        home
        or os.environ.get("DEVICE_AGENT_HOME")
        or os.environ.get("EDGE_CARE_STATE_DIR", ".device_agent")
    )
    home.mkdir(parents=True, exist_ok=True, mode=0o700 if os.name != "nt" else 0o777)
    from device_agent.private_files import protect

    protect(home, directory=True)
    path = home / "config.json"
    defaults = default_config()
    if not path.exists():
        with path.open("x", encoding="utf-8") as stream:
            json.dump(defaults, stream, indent=2)
        protect(path)
    issues = []
    try:
        supplied = validate_config(json.loads(path.read_text(encoding="utf-8")))
    except (ValueError, OSError) as exc:
        if strict:
            raise
        supplied = {}
        issues = [str(exc)]
    result = copy.deepcopy(defaults)
    for key, value in supplied.items():
        if isinstance(value, dict):
            result[key].update(value)
        else:
            result[key] = value
    if issues:
        result["permissions"]["tools"] = []
    return result, issues


def apply_runtime_config(config, apply_model=True):
    from urllib.parse import urlsplit

    broker = urlsplit(config["mqtt"]["brokerUrl"])
    if broker.scheme not in ("mqtt", "mqtts") or not broker.hostname:
        raise ValueError("$.mqtt.brokerUrl: expected mqtt:// or mqtts:// URL")
    os.environ.setdefault("MQTT_HOST", broker.hostname)
    os.environ.setdefault(
        "MQTT_PORT", str(broker.port or (8883 if broker.scheme == "mqtts" else 1883))
    )
    agent = config["models"].get("agent", {})
    for key, target in [("baseUrl", "BASE_URL"), ("model", "NAME"), ("apiKey", "API_KEY")]:
        if apply_model and agent.get(key):
            os.environ.setdefault("AGENT_MODEL_" + target, agent[key])


def public_config(config):
    import copy

    result = copy.deepcopy(config)
    for model in result["models"].values():
        model["hasApiKey"] = bool(model.pop("apiKey", None))
    # Other integration domains may contain tokens; expose only configured state.
    result["im"] = {"configured": bool(result["im"])}

    def redact(value):
        if isinstance(value, dict):
            return {
                key: ("***" if not key.startswith("has") and secret_field(key) else redact(item))
                for key, item in value.items()
            }
        if isinstance(value, list):
            return [redact(item) for item in value]
        return value

    return redact(result)


class RuntimeConfigStore:
    """Atomic versioned configuration; model credentials encrypted on disk."""

    def __init__(self, home=None):
        import threading

        self.lock = threading.RLock()
        self.home = Path(home) if home is not None else None
        self.config, self.issues = (
            load_runtime_config(self.home) if self.home else (default_config(), [])
        )
        self.revision = self._revision()
        if self.home:
            import json

            try:
                raw = (
                    json.loads((self.home / "config.json").read_text(encoding="utf-8"))
                    if not self.issues
                    else {}
                )
                for name, model in raw.get("models", {}).items():
                    if isinstance(model, dict) and model.get("apiKey", "").startswith("enc:"):
                        self.config["models"][name]["apiKey"] = self._decrypt(model["apiKey"], name)
                self.config = self._secrets(self.config, False)
            except Exception as exc:
                self.config = default_config()
                self.config["permissions"]["tools"] = []
                self.issues.append(
                    "Configuration secrets could not be read ("
                    + type(exc).__name__
                    + "); tools disabled until configuration is repaired"
                )
            self.revision = self._revision()
        self._stamp = (self.home / "config.json").stat().st_mtime_ns if self.home else None

    def _secrets(self, value, encrypt, path="$"):
        import base64

        if isinstance(value, dict):
            result = {}
            for key, item in value.items():
                location = path + "." + key
                sensitive = secret_field(key)
                if encrypt and sensitive and isinstance(item, str) and item:
                    nonce = os.urandom(12)
                    result[key] = (
                        "enc2:"
                        + base64.b64encode(
                            nonce + self._cipher().encrypt(nonce, item.encode(), location.encode())
                        ).decode()
                    )
                else:
                    result[key] = self._secrets(item, encrypt, location)
            return result
        if isinstance(value, list):
            return [
                self._secrets(item, encrypt, path + "." + str(index))
                for index, item in enumerate(value)
            ]
        if not encrypt and isinstance(value, str) and value.startswith("enc2:"):
            raw = base64.b64decode(value[5:], validate=True)
            return self._cipher(create=False).decrypt(raw[:12], raw[12:], path.encode()).decode()
        return value

    def _revision(self):
        import hashlib
        import json

        return int(
            hashlib.sha256(json.dumps(self.config, sort_keys=True).encode()).hexdigest()[:12], 16
        )

    def _cipher(self, create=True):

        from cryptography.hazmat.primitives.ciphers.aead import AESGCM

        path = self.home / ".config-key"
        if not path.exists():
            if not create:
                raise ValueError("Missing configuration encryption key")
            try:
                descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
                with os.fdopen(descriptor, "wb") as stream:
                    stream.write(os.urandom(32))
            except FileExistsError:
                pass
        return AESGCM(path.read_bytes())

    def _decrypt(self, value, name):
        import base64

        raw = base64.b64decode(value[4:], validate=True)
        return self._cipher(create=False).decrypt(raw[:12], raw[12:], name.encode()).decode()

    def snapshot(self):
        import copy

        with self.lock:
            if self.home and (self.home / "config.json").stat().st_mtime_ns != self._stamp:
                refreshed = RuntimeConfigStore(self.home)
                self.config, self.issues, self.revision, self._stamp = (
                    refreshed.config,
                    refreshed.issues,
                    refreshed.revision,
                    refreshed._stamp,
                )
            return copy.deepcopy(self.config)

    def read(self):
        self.snapshot()
        with self.lock:
            return {
                "config": public_config(self.config),
                "revision": self.revision,
                "issues": list(self.issues),
                "restartRequiredFor": ["mqtt", "voice", "im", "cloud", "logging"],
                "environmentOverrides": [
                    key
                    for key in (
                        "AGENT_MODEL_BASE_URL",
                        "AGENT_MODEL_NAME",
                        "AGENT_MODEL_API_KEY",
                        "MQTT_HOST",
                        "MQTT_PORT",
                    )
                    if key in os.environ
                ],
            }

    def update(self, patch, revision):
        import copy
        import json
        import tempfile

        from device_agent.device_service import ServiceError

        if not isinstance(patch, dict):
            raise ServiceError("INVALID_CONFIG", "Object required")
        with self.lock:
            self.snapshot()
            if type(revision) is not int or revision != self.revision:
                raise ServiceError("CONFIG_CONFLICT", "Reload the configuration before saving", 409)
            proposed = copy.deepcopy(self.config)

            def merge(target, updates, schema, path="$"):
                properties = schema.get("properties", {})
                for key, value in updates.items():
                    location = path + "." + key
                    if schema.get("additionalProperties") is False and key not in properties:
                        raise ServiceError("INVALID_CONFIG", location + ": unknown field")
                    if (secret_field(key) and value is None) or (
                        location == "$.permissions.tools" and value is None
                    ):
                        target.pop(key, None)
                        continue
                    if secret_field(key) and isinstance(value, str) and value in ("", "***"):
                        continue
                    if isinstance(value, dict) and isinstance(target.get(key, {}), dict):
                        nested = target.setdefault(key, {})
                        merge(nested, value, properties.get(key, {}), location)
                    else:
                        target[key] = copy.deepcopy(value)

            merge(proposed, patch, config_schema())
            try:
                validate_config(proposed)
            except ValueError as exc:
                raise ServiceError("INVALID_CONFIG", str(exc))
            if self.home:
                if self.issues:
                    import hashlib

                    original = (self.home / "config.json").read_bytes()
                    recovery = self.home / (
                        "config.recovery-" + hashlib.sha256(original).hexdigest()[:12] + ".json"
                    )
                    if not recovery.exists():
                        fd = os.open(recovery, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
                        with os.fdopen(fd, "wb") as stream:
                            stream.write(original)
                stored = self._secrets(proposed, True)
                descriptor, temporary = tempfile.mkstemp(dir=self.home, prefix=".config-")
                try:
                    with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
                        json.dump(stored, stream, indent=2)
                        stream.flush()
                        os.fsync(stream.fileno())
                    os.replace(temporary, self.home / "config.json")
                    self._stamp = (self.home / "config.json").stat().st_mtime_ns
                finally:
                    if os.path.exists(temporary):
                        os.unlink(temporary)
            self.config = proposed
            self.revision = self._revision()
            self.issues = []
            return self.read()
