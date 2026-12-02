import datetime
import http.client
import ipaddress
import json
import secrets
import ssl
import tempfile
import threading
import unittest
from contextlib import ExitStack
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest.mock import Mock
from urllib.parse import urlencode

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import NameOID

from device_agent.auth import protect
from device_agent.device_service import DeviceService
from device_agent.transport_security import tls_context
from gateway import combined_handler
from mqtt_dashboard import Monitor


class TransportSecurityTests(unittest.TestCase):
    def test_tls_modes_reject_missing_or_partial_certificate_without_fallback(self):
        self.assertIsNone(tls_context("HTTP", {})[0])
        self.assertIsNone(tls_context("HTTP", {"HTTP_TLS_ENABLED": "false"})[0])
        for env in [
            {"HTTP_TLS_ENABLED": "true"},
            {"HTTP_TLS_CERT_FILE": "missing"},
            {"HTTP_TLS_ENABLED": "wrong"},
        ]:
            with self.assertRaises(ValueError):
                tls_context("HTTP", env)
        self.assertIsNone(tls_context("VOICE", {"HTTP_TLS_ENABLED": "true"})[0])

    def test_https_authenticated_mutation_secure_cookie_and_independent_voice_tls(self):
        with tempfile.TemporaryDirectory() as temp, ExitStack() as database_cleanup:
            root = Path(temp)
            key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
            subject = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "localhost")])
            now = datetime.datetime.now(datetime.timezone.utc)
            cert = (
                x509.CertificateBuilder()
                .subject_name(subject)
                .issuer_name(subject)
                .public_key(key.public_key())
                .serial_number(x509.random_serial_number())
                .not_valid_before(now - datetime.timedelta(minutes=1))
                .not_valid_after(now + datetime.timedelta(days=1))
                .add_extension(
                    x509.SubjectAlternativeName(
                        [
                            x509.DNSName("localhost"),
                            x509.IPAddress(ipaddress.ip_address("127.0.0.1")),
                        ]
                    ),
                    False,
                )
                .sign(key, hashes.SHA256())
            )
            (root / "cert.pem").write_bytes(cert.public_bytes(serialization.Encoding.PEM))
            (root / "key.pem").write_bytes(
                key.private_bytes(
                    serialization.Encoding.PEM,
                    serialization.PrivateFormat.PKCS8,
                    serialization.NoEncryption(),
                )
            )
            (root / "key.pem").chmod(0o600)
            env = {
                "HTTP_TLS_ENABLED": "true",
                "HTTP_TLS_CERT_FILE": str(root / "cert.pem"),
                "HTTP_TLS_KEY_FILE": str(root / "key.pem"),
            }
            context, _ = tls_context("HTTP", env)
            client_context = ssl.create_default_context(cafile=str(root / "cert.pem"))
            service = DeviceService(root / "db")
            database_cleanup.callback(service.db.close)
            handler = protect(combined_handler(service, Monitor(Mock())), service)
            handler.agent._model = lambda *_: {"content": "Secure virtual fixture"}
            server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
            server.socket = context.wrap_socket(
                server.socket, server_side=True, do_handshake_on_connect=False
            )
            handler.timeout = 3
            worker = threading.Thread(target=server.serve_forever)
            worker.start()
            try:
                connection = http.client.HTTPSConnection(
                    "127.0.0.1", server.server_port, context=client_context, timeout=5
                )
                origin = f"https://127.0.0.1:{server.server_port}"
                connection.request(
                    "POST",
                    "/api/auth/setup",
                    urlencode({"username": "tls-test", "password": secrets.token_urlsafe(24)}),
                    {"Origin": origin},
                )
                response = connection.getresponse()
                response.read()
                cookie = response.getheader("Set-Cookie")
                self.assertEqual(response.status, 303)
                self.assertIn("; Secure", cookie)
                self.assertIn("Max-Age=43200", cookie)
                cookie = cookie.split(";")[0]
                connection.close()
                connection = http.client.HTTPSConnection(
                    "127.0.0.1", server.server_port, context=client_context, timeout=5
                )
                connection.request(
                    "POST",
                    "/api/products",
                    json.dumps(
                        {
                            "id": "p",
                            "deviceSpec": {
                                "name": "Fixture",
                                "description": "",
                                "commands": {},
                                "properties": {},
                                "events": {},
                            },
                        }
                    ),
                    {"Cookie": cookie, "Origin": origin},
                )
                response = connection.getresponse()
                response.read()
                self.assertEqual(response.status, 201)
                connection.close()
                service.register("p", {"id": "d"})
                from websockets.sync.client import connect

                from device_agent.voice_channel import VoiceChannel, serve

                voice_context, _ = tls_context(
                    "VOICE", {key.replace("HTTP_", "VOICE_"): value for key, value in env.items()}
                )
                voice = serve(
                    VoiceChannel(service, handler.agent, {origin}), 0, ssl_context=voice_context
                )
                voice_worker = threading.Thread(target=voice.serve_forever)
                voice_worker.start()
                try:
                    with connect(
                        f"wss://127.0.0.1:{voice.socket.getsockname()[1]}/voice",
                        ssl=client_context,
                        proxy=None,
                        origin=origin,
                        additional_headers={"Cookie": cookie},
                    ) as socket:
                        socket.send(
                            json.dumps(
                                {
                                    "type": "transcript",
                                    "productId": "p",
                                    "deviceId": "d",
                                    "text": "inspect",
                                }
                            )
                        )
                        while True:
                            event = json.loads(socket.recv(timeout=5))
                            if event["type"] == "complete":
                                self.assertEqual(event["content"], "Secure virtual fixture")
                                break
                            self.assertNotEqual(event["type"], "error")
                finally:
                    voice.shutdown()
                    voice_worker.join(5)
            finally:
                handler.streams.shutdown()
                server.shutdown()
                worker.join()
                server.server_close()
