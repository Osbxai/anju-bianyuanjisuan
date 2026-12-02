"""Offline source HTTP conformance using an explicitly fake model and virtual devices."""

import http.client
import io
import json
import secrets
import sys
import tempfile
import threading
import zipfile
from http.server import ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock
from urllib.parse import urlencode

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from device_agent.auth import protect
from device_agent.device_service import DeviceService
from gateway import combined_handler
from mqtt_dashboard import Monitor


def main():
    with tempfile.TemporaryDirectory() as temp:
        service = DeviceService(Path(temp) / "devices.sqlite")
        client = Mock()
        client.is_connected.return_value = False
        client.publish.return_value = SimpleNamespace(rc=0)
        handler = protect(combined_handler(service, Monitor(client)), service)
        handler.agent._model = lambda messages, tools: {
            "content": "Explicit fake-model HTTP test reply"
        }
        server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
        worker = threading.Thread(target=server.serve_forever)
        worker.start()
        cookie = ""
        count = 0

        def request(method, path, data=None, expected=200, extra=None):
            nonlocal count
            connection = http.client.HTTPConnection("127.0.0.1", server.server_port, timeout=5)
            try:
                connection.request(
                    method,
                    path,
                    json.dumps(data) if isinstance(data, dict) else data,
                    {"Cookie": cookie, **(extra or {})},
                )
                reply = connection.getresponse()
                body = reply.read()
                count += 1
                assert reply.status == expected, (method, path, reply.status, body[:180])
                return reply, json.loads(body) if body and reply.getheader(
                    "Content-Type", ""
                ).startswith("application/json") else body
            finally:
                connection.close()

        try:
            for route in ("/health", "/livez", "/readyz"):
                request("GET", route)
            request("GET", "/api/products", expected=401)
            response, _ = request(
                "POST",
                "/api/auth/setup",
                urlencode({"username": "source-test", "password": secrets.token_urlsafe(24)}),
                303,
            )
            cookie = response.getheader("Set-Cookie").split(";")[0]
            _, actions = request("GET", "/api/dashboard/quick-actions")
            assert {action["id"] for action in actions["actions"]} == {"inspect", "review"}
            request(
                "POST",
                "/api/chat",
                {"promptTask": "device.modeling", "tools": "all", "message": "fixture"},
                400,
            )
            original_model = handler.agent._model
            handler.agent._model = lambda messages, tools: {
                "content": json.dumps(
                    {
                        "name": "draft",
                        "description": "",
                        "commands": {},
                        "properties": {},
                        "events": {},
                    }
                )
            }
            try:
                for task in (
                    "device.modeling",
                    "device.simulator.behavior",
                    "device.icon.select",
                    "device.event.payload.generate",
                    "sdk.bundle.enhance",
                ):
                    _, draft = request(
                        "POST",
                        "/api/chat",
                        {"promptTask": task, "tools": "none", "message": "fixture"},
                    )
                    assert draft["draft"] and draft["tools"] == "none"
                request(
                    "POST",
                    "/api/prompt-tasks",
                    {"promptTask": "missing", "tools": "none", "message": "fixture"},
                    400,
                )
            finally:
                handler.agent._model = original_model
            spec = json.loads(
                (
                    Path(__file__).resolve().parents[1] / "examples/care-lamp.device-spec.json"
                ).read_text(encoding="utf-8")
            )
            request("POST", "/api/products", {"id": "p", "deviceSpec": spec}, 201)
            request("POST", "/api/products/validate", {"deviceSpec": spec})
            request("GET", "/api/products")
            request("GET", "/api/products/p")
            request("POST", "/api/products/p/devices", {"deviceId": "d"}, 201)
            request("GET", "/api/products/p/devices?limit=1")
            request("GET", "/api/products/p/devices/d/inspect")
            request("PUT", "/api/products/p/devices/d/tags", {"tags": ["卧室"]})
            request("GET", "/api/products/p/devices/d/tags")
            request("GET", "/api/products/p/tags")
            request("PUT", "/api/products/p/devices/d/state/desired", {"state": {"on": True}})
            request("PATCH", "/api/products/p/devices/d", {"metadata": {"fixture": True}})
            request(
                "POST",
                "/api/products/p/devices/d/commands",
                {"id": "set_light", "input": {"on": True}},
                extra={"Idempotency-Key": "once"},
            )
            request(
                "POST",
                "/api/products/p/devices/d/commands",
                {"id": "set_light", "input": {"on": False}},
                409,
                {"Idempotency-Key": "once"},
            )
            request("GET", "/api/products/p/devices/d/commands", expected=405)
            request("GET", "/api/products/p/devices/d/events")
            approval = handler.agent.capabilities.jobs.request(
                "p", "d", {"jobId": "signal_test"}, "job-approval-fixture"
            )
            _, pending = request("GET", "/api/tool-approvals")
            assert any(
                item["approvalId"] == approval["approvalId"] for item in pending["approvals"]
            )
            _, job = request(
                "PATCH", "/api/tool-approvals/" + approval["approvalId"], {"approved": True}
            )
            assert job["status"] == "completed" and job["result"]["completedSteps"] == 2
            request(
                "PATCH", "/api/tool-approvals/" + approval["approvalId"], {"approved": True}, 409
            )
            _, job = request("GET", "/api/tool-approvals/" + approval["approvalId"])
            assert job["status"] == "completed"

            request("POST", "/api/products/p/publish", {})
            _, versions = request("GET", "/api/products/p/versions")
            assert versions["versions"][0]["version"] == 1
            _, sdk = request("GET", "/api/products/p/device-sdk")
            with zipfile.ZipFile(io.BytesIO(sdk)) as archive:
                assert "device.py" in archive.namelist()
            definition = {
                "id": "rule",
                "name": "Rule",
                "enabled": True,
                "productId": "p",
                "trigger": {"kind": "telemetry"},
                "actions": [{"type": "log_event", "message": "observed {{deviceId}}"}],
            }
            request("POST", "/api/workflows/validate", definition)
            request("POST", "/api/workflows", definition, 201)
            request("GET", "/api/workflows/rule")
            request("PUT", "/api/workflows/rule", definition)
            request("POST", "/api/workflows/rule/enable", {"enabled": False})
            request("PATCH", "/api/workflows/rule", {"enabled": True})
            request(
                "POST",
                "/api/device-events",
                {
                    "id": "event",
                    "kind": "telemetry",
                    "productId": "p",
                    "deviceId": "d",
                    "payload": {},
                },
            )
            request("GET", "/api/workflows/rule/runs")
            request("GET", "/api/workflow-runs")
            _, created = request(
                "POST",
                "/api/timers",
                {
                    "productId": "p",
                    "deviceId": "d",
                    "instruction": "inspect",
                    "scheduleKind": "interval",
                    "scheduleExpr": "3600s",
                },
                201,
            )
            identity = created["timer"]["id"]
            request("GET", "/api/timers/" + identity)
            request("PATCH", "/api/timers/" + identity, {"instruction": "inspect updated"})
            request("PATCH", "/api/timers/" + identity, {"enabled": False})
            request("GET", "/api/timers/" + identity + "/runs")
            request("GET", "/api/timers")
            _, chat = request(
                "POST",
                "/api/chat",
                {"productId": "p", "deviceId": "d", "message": "test", "stream": False},
            )
            assert chat["status"] == "completed" and "fake-model" in chat["content"]
            original_turn = handler.agent.turn

            def explicit_stream_fixture(*args, **kwargs):
                yield {"type": "status", "runId": "fixture-stream"}
                yield {"type": "status", "runId": "fixture-stream", "status": "thinking"}
                yield {"type": "text_delta", "runId": "fixture-stream", "text": "fixture"}
                yield {"type": "complete", "runId": "fixture-stream", "content": "fixture"}

            handler.agent.turn = explicit_stream_fixture
            try:
                response, stream = request(
                    "POST",
                    "/api/chat",
                    {
                        "productId": "p",
                        "deviceId": "d",
                        "message": "stream standard",
                        "sessionId": "standard-wire",
                    },
                )
                assert response.getheader("X-Event-Format") == "standard"
                assert (
                    b"event: started" in stream
                    and b"event: delta" in stream
                    and b"event: complete" in stream
                )
                response, stream = request(
                    "POST",
                    "/api/chat",
                    {
                        "productId": "p",
                        "deviceId": "d",
                        "message": "stream legacy",
                        "sessionId": "legacy-wire",
                        "eventFormat": "legacy",
                    },
                )
                assert b"event: status" in stream and b"event: text_delta" in stream
                response, stream = request("POST", "/api/chat", {
                    "productId": "p", "deviceId": "d", "message": "guide stream",
                    "sessionId": "guide-wire", "eventFormat": "guide"})
                positions = [stream.index(b"event: " + kind) for kind in
                             (b"start", b"thinking", b"text_block", b"complete")]
                assert positions == sorted(positions)
                request("POST", "/api/chat", {"eventFormat": "invalid"}, 400)
            finally:
                handler.agent.turn = original_turn
            for route in (
                "/api/logs",
                "/api/skills",
                "/api/tool-catalog",
                "/api/tools",
                "/api/tools/use_command",
                "/api/providers",
                "/api/agent-config",
                "/api/a2a/agents",
                "/metrics",
            ):
                request("GET", route)
            for route in (
                "/workspace/create",
                "/workspace/workflows",
                "/workspace/schedules",
                "/workspace/settings",
                "/workspace/about",
            ):
                request("GET", route)
            for method, route in [
                ("POST", "/api/tools"),
                ("POST", "/api/tool-catalog"),
                ("POST", "/api/skills"),
                ("POST", "/api/logs"),
                ("POST", "/api/providers"),
                ("GET", "/api/workflows/rule/enable"),
                ("GET", "/api/device-events"),
            ]:
                response, error = request(method, route, expected=405)
                assert response.getheader("Allow") and error["code"] == "METHOD_NOT_ALLOWED"
            _, tool = request("GET", "/api/tools/use_command")
            assert tool["execution"] == "effect" and tool["approval"] == "none"
            request("DELETE", "/api/timers/" + identity)
            request("DELETE", "/api/workflows/rule")
            request("DELETE", "/api/products/p/devices/d")
            request("DELETE", "/api/products/p")
            request("GET", "/api/products/p", expected=404)
            request("POST", "/api/auth/logout", expected=303)
            request("GET", "/api/agent-config", expected=401)
            print(
                json.dumps(
                    {
                        "sourceHttpRequests": count,
                        "fakeModel": True,
                        "virtualDevice": True,
                        "operatorStateModified": False,
                        "status": "passed",
                    }
                )
            )
        finally:
            handler.streams.shutdown()
            server.shutdown()
            worker.join()
            server.server_close()
            service.db.close()


if __name__ == "__main__":
    main()
