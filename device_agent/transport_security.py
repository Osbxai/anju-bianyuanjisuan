"""Independent HTTP/voice TLS: auto, explicit true, or explicit false."""

import os
import ssl
from pathlib import Path


def tls_context(prefix, environment=None):
    env = os.environ if environment is None else environment
    mode = env.get(prefix + "_TLS_ENABLED", "auto").lower()
    if mode not in ("auto", "true", "false"):
        raise ValueError(prefix + "_TLS_ENABLED must be auto, true or false")
    cert = env.get(prefix + "_TLS_CERT_FILE")
    key = env.get(prefix + "_TLS_KEY_FILE")
    if mode == "false":
        return None, {"enabled": False, "mode": mode, "certificateSource": "none"}
    if bool(cert) != bool(key) or (mode == "true" and not (cert and key)):
        raise ValueError(prefix + " TLS requires certificate and key; refusing plaintext fallback")
    if not cert:
        return None, {"enabled": False, "mode": mode, "certificateSource": "none"}
    if not Path(cert).is_file() or not Path(key).is_file():
        raise ValueError(prefix + " TLS certificate/key file not found")
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    # Short-lived local connections don't need TLS session tickets. In particular,
    # post-handshake TLS 1.3 tickets can hide buffered application data from the
    # socket-readiness poll used by synchronous WebSocket clients on Windows.
    context.num_tickets = 0
    context.load_cert_chain(cert, key)
    return context, {
        "enabled": True,
        "mode": mode,
        "certificateSource": "configured local certificate files",
    }


def scheme(server):
    return "https" if isinstance(server.socket, ssl.SSLSocket) else "http"


def origins(server):
    return {
        f"{scheme(server)}://127.0.0.1:{server.server_port}",
        f"{scheme(server)}://localhost:{server.server_port}",
    }


def request_identity(handler):
    """Reuse only bounded printable caller IDs; never echo arbitrary header text."""
    import re
    from uuid import uuid4

    if not hasattr(handler, "request_id"):
        headers = getattr(handler, "headers", None) or {}
        value = headers.get("X-Request-ID", "")
        handler.request_id = (
            value if re.fullmatch(r"[A-Za-z0-9._:-]{1,128}", value) else uuid4().hex
        )
    return handler.request_id
