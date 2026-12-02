"""Authenticated HTTP configuration and lifecycle behavior, using disposable state."""

import http.client
import json
import tempfile
import threading
import unittest
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest.mock import Mock
from urllib.parse import urlencode

from device_agent.auth import protect
from device_agent.device_service import DeviceService
from gateway import combined_handler
from mqtt_dashboard import Monitor


class ConfigurationApiTests(unittest.TestCase):
    def test_configuration_auth_redaction_conflicts_validation_and_methods(self):
        with tempfile.TemporaryDirectory() as temp:
            service = DeviceService(Path(temp) / "devices.sqlite")
            handler = protect(combined_handler(service, Monitor(Mock())), service)
            server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
            worker = threading.Thread(target=server.serve_forever)
            worker.start()
            cookie = ""

            def request(method, path, data=None, extra=None):
                conn = http.client.HTTPConnection("127.0.0.1", server.server_port, timeout=10)
                try:
                    body = json.dumps(data) if isinstance(data, dict) else data
                    conn.request(method, path, body, {"Cookie": cookie, **(extra or {})})
                    response = conn.getresponse()
                    raw = response.read()
                    return (
                        response.status,
                        dict(response.getheaders()),
                        json.loads(raw)
                        if raw
                        and response.getheader("Content-Type", "").startswith("application/json")
                        else raw,
                    )
                finally:
                    conn.close()

            try:
                self.assertEqual(request("GET", "/api/agent-config")[0], 401)
                status, headers, _ = request(
                    "POST",
                    "/api/auth/setup",
                    urlencode({"username": "student", "password": "temporary-password"}),
                )
                self.assertEqual(status, 303)
                cookie = headers["Set-Cookie"].split(";")[0]
                import gzip
                import re

                _, page_headers, page = request("GET", "/workspace/settings")
                self.assertIn(b'data-view="settings"', page)
                self.assertEqual(page_headers["Cache-Control"], "no-store")
                self.assertTrue(page_headers["X-Request-ID"])
                asset = re.search(rb"/assets/mqtt-[0-9a-f]{12}\.css", page)[0].decode()
                _, asset_headers, compressed = request(
                    "GET", asset, extra={"Accept-Encoding": "gzip;q=0.8"}
                )
                self.assertIn("immutable", asset_headers["Cache-Control"])
                self.assertEqual(
                    gzip.decompress(compressed), Path("demo_frontend/mqtt.css").read_bytes()
                )
                self.assertEqual(request("GET", "/assets/../../.env")[0], 404)
                _, _, settings = request("GET", "/api/agent-config")
                status, _, reply = request(
                    "PATCH",
                    "/api/agent-config",
                    {
                        "revision": settings["revision"],
                        "config": {
                            "models": {
                                "agent": {"apiKey": "private-test-value", "model": "configured"}
                            }
                        },
                    },
                )
                self.assertEqual(status, 200)
                self.assertNotIn("private-test-value", json.dumps(reply))
                self.assertTrue(reply["config"]["models"]["agent"]["hasApiKey"])
                self.assertEqual(
                    request(
                        "PATCH",
                        "/api/agent-config",
                        {"revision": settings["revision"], "config": {}},
                    )[0],
                    409,
                )
                status, headers, _ = request("POST", "/api/agent-config", {})
                self.assertEqual(status, 405)
                self.assertEqual(set(headers["Allow"].split(", ")), {"GET", "PATCH"})
                definition = {
                    "id": "test",
                    "name": "Test",
                    "enabled": True,
                    "trigger": {"kind": "telemetry"},
                    "actions": [{"type": "log_event", "message": "checked"}],
                }
                self.assertEqual(request("POST", "/api/workflows/validate", definition)[0], 200)
                self.assertEqual(
                    service.db.execute("SELECT count(*) FROM workflows").fetchone()[0], 0
                )
                self.assertEqual(request("POST", "/api/workflows", definition)[0], 201)
                self.assertEqual(
                    request("PATCH", "/api/workflows/test", {"enabled": False})[0], 200
                )
                self.assertEqual(
                    request("GET", "/api/workflows/test")[2]["workflow"]["enabled"], False
                )
                self.assertEqual(request("DELETE", "/api/workflows/test")[0], 200)
                self.assertEqual(request("GET", "/api/workflows/test")[0], 404)
            finally:
                server.shutdown()
                worker.join()
                server.server_close()
                service.db.close()
