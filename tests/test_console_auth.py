import http.client
import threading
import unittest
from http.server import ThreadingHTTPServer
from unittest.mock import Mock
from urllib.parse import urlencode

from device_agent.auth import protect
from device_agent.device_service import DeviceService
from gateway import combined_handler
from mqtt_dashboard import Monitor


class ConsoleAuthTests(unittest.TestCase):
    def test_enrollment_session_and_revocation_across_routes(self):
        service = DeviceService(":memory:")
        self.addCleanup(service.db.close)
        server = ThreadingHTTPServer(
            ("127.0.0.1", 0), protect(combined_handler(service, Monitor(Mock())), service)
        )
        worker = threading.Thread(target=server.serve_forever)
        worker.start()
        self.addCleanup(server.server_close)
        self.addCleanup(worker.join)
        self.addCleanup(server.shutdown)

        def request(method, path, body="", headers=None):
            connection = http.client.HTTPConnection("127.0.0.1", server.server_port, timeout=5)
            try:
                connection.request(method, path, body, headers or {})
                reply = connection.getresponse()
                return reply.status, dict(reply.getheaders()), reply.read()
            finally:
                connection.close()

        for method, path in [
            ("GET", "/api/products"),
            ("POST", "/api/camera-frame"),
            ("DELETE", "/api/webhooks/one"),
            ("PATCH", "/api/timers/one"),
        ]:
            self.assertEqual(request(method, path)[0], 401)
        self.assertEqual(request("GET", "/manage")[1]["Location"], "/login")
        user = urlencode(dict(username="tester", password="temporary-test-password"))
        self.assertEqual(
            request("POST", "/api/auth/setup", user, {"Origin": "http://other.invalid"})[0], 403
        )
        status, headers, _ = request("POST", "/api/auth/setup", user)
        self.assertEqual(status, 303)
        self.assertIn("HttpOnly", headers["Set-Cookie"])
        cookie = {"Cookie": headers["Set-Cookie"].split(";")[0]}
        self.assertEqual(request("GET", "/api/products", headers=cookie)[0], 200)
        self.assertEqual(request("POST", "/api/auth/setup", user)[0], 401)
        self.assertEqual(request("POST", "/api/auth/logout", headers=cookie)[0], 303)
        self.assertEqual(request("GET", "/api/products", headers=cookie)[0], 401)
        self.assertEqual(request("POST", "/api/auth/login", user)[0], 303)
