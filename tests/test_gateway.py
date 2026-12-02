import json
import tempfile
import threading
import unittest
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest.mock import Mock

from device_agent.device_service import DeviceService
from gateway import combined_handler
from mqtt_dashboard import Monitor


class GatewayTests(unittest.TestCase):
    def test_same_port_serves_ui_health_products_and_skills(self):
        with tempfile.TemporaryDirectory() as tmp:
            service = DeviceService(Path(tmp) / "db")
            client = Mock()
            client.is_connected.return_value = False
            monitor = Monitor(client)
            server = ThreadingHTTPServer(("127.0.0.1", 0), combined_handler(service, monitor))
            thread = threading.Thread(target=server.serve_forever)
            thread.start()
            try:
                base = "http://127.0.0.1:" + str(server.server_port)
                for path in [
                    "/",
                    "/health",
                    "/api/products",
                    "/api/skills",
                    "/api/workflows",
                    "/api/timers",
                    "/api/status",
                ]:
                    with urllib.request.urlopen(base + path, timeout=5) as response:
                        self.assertEqual(response.status, 200, path)
            finally:
                server.shutdown()
                thread.join()
                server.server_close()
                service.db.close()

    def test_nonstream_chat_returns_complete_json(self):
        service = DeviceService(":memory:")
        service.create_product(
            {
                "id": "p",
                "deviceSpec": {
                    "name": "Lamp",
                    "description": "",
                    "commands": {},
                    "properties": {},
                    "events": {},
                },
            }
        )
        service.register("p", {"id": "d"})
        client = Mock()
        client.is_connected.return_value = False
        handler = combined_handler(service, Monitor(client))
        handler.agent._model = lambda messages, tools: {
            "role": "assistant",
            "content": "Device checked",
        }
        server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
        thread = threading.Thread(target=server.serve_forever)
        thread.start()
        try:
            request = urllib.request.Request(
                "http://127.0.0.1:" + str(server.server_port) + "/api/chat",
                data=json.dumps(
                    {"productId": "p", "deviceId": "d", "message": "inspect", "stream": False}
                ).encode(),
                headers={"Content-Type": "application/json"},
            )
            with urllib.request.urlopen(request, timeout=5) as response:
                self.assertIn("application/json", response.headers["Content-Type"])
                result = json.load(response)
            self.assertEqual(result["status"], "completed")
            self.assertEqual(result["content"], "Device checked")
            self.assertIsNone(result["error"])
        finally:
            server.shutdown()
            thread.join()
            server.server_close()
            service.db.close()

    def test_probes_separate_liveness_database_readiness_and_optional_mqtt(self):
        import http.client

        service = DeviceService(":memory:")
        client = Mock()
        client.is_connected.return_value = False
        server = ThreadingHTTPServer(("127.0.0.1", 0), combined_handler(service, Monitor(client)))
        thread = threading.Thread(target=server.serve_forever)
        thread.start()

        def get(path):
            connection = http.client.HTTPConnection("127.0.0.1", server.server_port, timeout=2)
            try:
                connection.request("GET", path)
                response = connection.getresponse()
                return response.status, json.loads(response.read())
            finally:
                connection.close()

        try:
            status, health = get("/health")
            self.assertEqual(status, 200)
            self.assertFalse(health["checks"]["mqtt"]["connected"])
            service.db.close()
            self.assertEqual(get("/livez")[0], 200)
            self.assertEqual(get("/readyz")[0], 503)
            self.assertEqual(get("/health")[0], 503)
        finally:
            server.shutdown()
            thread.join()
            server.server_close()
