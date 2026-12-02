import base64
import hashlib
import hmac
import os
import threading
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from unittest.mock import patch

from device_agent.automation import Automation
from device_agent.device_service import DeviceService, ServiceError


class WebhookTests(unittest.TestCase):
    def test_signed_delivery_and_reference_integrity(self):
        seen = []

        class Receiver(BaseHTTPRequestHandler):
            def do_POST(self):
                body = self.rfile.read(int(self.headers["Content-Length"]))
                signed = b".".join(
                    [
                        self.headers["X-Timestamp"].encode(),
                        self.headers["X-Delivery-Id"].encode(),
                        body,
                    ]
                )
                expected = hmac.new(b"classroom-secret", signed, hashlib.sha256).hexdigest()
                seen.append(self.headers["X-Signature"] == "sha256=" + expected)
                self.send_response(204 if seen[-1] else 403)
                self.end_headers()

            def log_message(self, *args):
                pass

        db = DeviceService(":memory:")
        self.addCleanup(db.db.close)
        engine = Automation(db, None)
        with (
            HTTPServer(("127.0.0.1", 0), Receiver) as server,
            patch.dict(
                os.environ, {"DEVICE_AGENT_VAULT_KEY": base64.b64encode(os.urandom(32)).decode()}
            ),
        ):
            thread = threading.Thread(target=server.serve_forever)
            thread.start()
            try:
                engine.webhooks.create(
                    {
                        "id": "care",
                        "url": f"http://127.0.0.1:{server.server_port}/",
                        "secret": "classroom-secret",
                    }
                )
                ciphertext, iv = db.db.execute(
                    "SELECT ciphertext,iv FROM webhook_credentials"
                ).fetchone()
                self.assertNotIn(b"classroom-secret", ciphertext)
                self.assertEqual(len(iv), 12)
                engine.save(
                    {
                        "id": "notify",
                        "name": "Notify",
                        "enabled": True,
                        "trigger": {"kind": "device_event"},
                        "actions": [
                            {"type": "webhook", "endpointId": "care", "body": {"risk": "test"}}
                        ],
                    }
                )
                with self.assertRaises(ServiceError) as caught:
                    engine.webhooks.delete("care", engine.rules)
                self.assertEqual(caught.exception.code, "ENDPOINT_IN_USE")
                event = {"id": "one", "kind": "device_event"}
                (run,) = engine.ingest(event)
                self.assertEqual(run["steps"][0]["result"]["httpStatus"], 204)
                self.assertEqual(engine.ingest(event), [run])
                self.assertEqual(seen, [True])
            finally:
                server.shutdown()
                thread.join()
