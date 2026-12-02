"""Signed workflow deliveries. Credentials are bound to the endpoint ID by AES-GCM."""

import base64
import hashlib
import hmac
import http.client
import json
import os
import sqlite3
import time
from urllib.parse import urlsplit

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from device_agent.device_service import ServiceError


def vault():
    from device_agent.config import load_local_env

    load_local_env()
    try:
        key = base64.b64decode(os.environ.get("DEVICE_AGENT_VAULT_KEY", ""), validate=True)
        if len(key) != 32:
            raise ValueError()
        return AESGCM(key)
    except ValueError:
        raise ServiceError(
            "VAULT_KEY_REQUIRED", "A base64-encoded 32-byte vault key is required", 503
        )


class Webhooks:
    def __init__(self, service):
        self.service = service
        with service.lock, service.db:
            service.db.execute("""CREATE TABLE IF NOT EXISTS webhook_credentials(
                id TEXT PRIMARY KEY, url TEXT NOT NULL, iv BLOB NOT NULL, ciphertext BLOB NOT NULL)""")

    def create(self, data):
        endpoint = self.service.identifier(data.get("id"))
        url = data.get("url")
        if not isinstance(url, str) or len(url) > 2048:
            raise ServiceError("INVALID_ENDPOINT", "Invalid URL")
        parts = urlsplit(url)
        local = parts.hostname in ("localhost", "127.0.0.1", "::1")
        if (
            not parts.hostname
            or parts.username is not None
            or parts.password is not None
            or parts.fragment
            or not (parts.scheme == "https" or local and parts.scheme == "http")
        ):
            raise ServiceError("INVALID_ENDPOINT", "Use HTTPS, or HTTP for a loopback receiver")
        secret = data.get("secret")
        if not isinstance(secret, str) or not 1 <= len(secret) <= 4096:
            raise ServiceError("INVALID_SECRET", "Signing secret required")
        iv = os.urandom(12)
        ciphertext = vault().encrypt(iv, secret.encode(), endpoint.encode())
        with self.service.lock, self.service.db:
            try:
                self.service.db.execute(
                    "INSERT INTO webhook_credentials VALUES(?,?,?,?)",
                    (endpoint, url, iv, ciphertext),
                )
            except sqlite3.IntegrityError:
                raise ServiceError("ALREADY_EXISTS", "Webhook already exists", 409)
        return {"id": endpoint}

    def endpoints(self):
        with self.service.lock:
            return [
                r[0]
                for r in self.service.db.execute("SELECT id FROM webhook_credentials ORDER BY id")
            ]

    def delete(self, endpoint, rules):
        with self.service.lock, self.service.db:
            for rule in rules():
                actions = list(rule.get("actions", []))
                actions.extend(
                    n["action"]
                    for n in rule.get("flow", {}).get("steps", [])
                    if n["type"] == "action"
                )
                if any(
                    a.get("type") == "webhook" and a.get("endpointId") == endpoint for a in actions
                ):
                    raise ServiceError("ENDPOINT_IN_USE", "Workflow references this endpoint", 409)
            if not self.service.db.execute(
                "DELETE FROM webhook_credentials WHERE id=?", (endpoint,)
            ).rowcount:
                raise ServiceError("NOT_FOUND", "Unknown webhook", 404)

    def deliver(self, endpoint, body, delivery):
        with self.service.lock:
            row = self.service.db.execute(
                "SELECT * FROM webhook_credentials WHERE id=?", (endpoint,)
            ).fetchone()
        if row is None:
            raise ServiceError("NOT_FOUND", "Unknown webhook", 404)
        try:
            key = vault().decrypt(row["iv"], row["ciphertext"], endpoint.encode())
        except InvalidTag:
            raise ServiceError("VAULT_DECRYPT_FAILED", "Unable to open signing credential", 503)
        payload = json.dumps(
            body, ensure_ascii=False, separators=(",", ":"), allow_nan=False
        ).encode()
        timestamp = str(int(time.time()))
        signed = timestamp.encode() + b"." + delivery.encode() + b"." + payload
        signature = hmac.new(key, signed, hashlib.sha256).hexdigest()
        target = urlsplit(row["url"])
        connection_type = (
            http.client.HTTPSConnection if target.scheme == "https" else http.client.HTTPConnection
        )
        connection = connection_type(target.hostname, target.port, timeout=5)
        try:
            connection.request(
                "POST",
                (target.path or "/") + ("?" + target.query if target.query else ""),
                payload,
                {
                    "Content-Type": "application/json",
                    "X-Delivery-Id": delivery,
                    "X-Timestamp": timestamp,
                    "X-Signature": "sha256=" + signature,
                },
            )
            status = connection.getresponse().status
        finally:
            connection.close()
        if not 200 <= status < 300:
            raise ServiceError("WEBHOOK_REJECTED", f"Receiver returned HTTP {status}", 502)
        return {"endpointId": endpoint, "deliveryId": delivery, "httpStatus": status}
