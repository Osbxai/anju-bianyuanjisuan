"""Guide-shaped local REST gateway. Explicit local simulator, no hardware claim."""

import argparse
import base64
import hashlib
import json
import sqlite3
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit
from uuid import uuid4

from device_agent.device_contract import ContractError
from device_agent.device_service import DeviceService, ServiceError


def handler_for(service, directory=None, cloud=None):
    from device_agent.frames import FrameStore

    frames = FrameStore()
    from device_agent.agent_runtime import AgentRuntime

    def simulate(command):
        return {
            "requestId": command["requestId"],
            "code": 0,
            "state": command["input"],
            "virtual": True,
        }

    from device_agent.config import RuntimeConfigStore

    settings = RuntimeConfigStore(Path(service.path).parent if service.path != ":memory:" else None)
    agent = AgentRuntime(service, execute=simulate, configuration=settings.snapshot)
    from device_agent.agent_runtime import CompatibleModel
    from device_agent.visual_context import VisualContext

    agent.visual_context = VisualContext(
        frames, CompatibleModel(agent.usage, settings.snapshot, role="vision"), agent.metrics
    )
    agent.capabilities.visual_context = agent.visual_context
    from device_agent.streams import Streams

    streams = Streams(service, agent)
    from device_agent.automation import Automation

    automation = Automation(service, simulate, agent)
    from device_agent.schedules import Schedules

    def execute_timer(data, rid):
        policy = data.get("executionPolicy", {})
        return list(
            agent.turn(
                data["productId"],
                data["deviceId"],
                data["instruction"],
                session_id="cron:" + data["id"] + ":" + rid,
                idempotency_scope=rid,
                allowed_tools=set(policy.get("toolNames", [])),
                allowed_skills=set(policy.get("skillNames", [])),
            )
        )

    schedules = Schedules(service, execute_timer)
    from device_agent.event_streams import EventStreams

    broadcasts = EventStreams(service)
    agent.capabilities.automation = automation
    agent.capabilities.schedules = schedules
    with service.lock, service.db:
        service.db.executescript("""
            CREATE TABLE IF NOT EXISTS console_log(
                id INTEGER PRIMARY KEY, recorded_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                kind TEXT NOT NULL, reference TEXT NOT NULL, status TEXT NOT NULL);
            CREATE TRIGGER IF NOT EXISTS log_workflow_completion AFTER UPDATE OF status ON workflow_runs
            WHEN OLD.status != NEW.status BEGIN
                INSERT INTO console_log(kind,reference,status) VALUES('workflow',NEW.id,NEW.status);
            END;
            CREATE TRIGGER IF NOT EXISTS log_command_completion AFTER UPDATE OF status ON device_commands
            WHEN OLD.status != NEW.status BEGIN
                INSERT INTO console_log(kind,reference,status) VALUES('command',NEW.request_id,NEW.status);
            END;
        """)

    class Handler(BaseHTTPRequestHandler):
        def send(self, status, data, content_type="application/json; charset=utf-8"):
            body = (
                data
                if isinstance(data, bytes)
                else json.dumps(data, ensure_ascii=False, default=str).encode()
            )
            self.send_response(status)
            from device_agent.transport_security import request_identity

            self.send_header("X-Request-ID", request_identity(self))
            if status == 405:
                self.send_header("Allow", ", ".join(data.get("allowed", ["GET"])))
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def route(self, write=False):
            try:
                parts = urlsplit(self.path).path.strip("/").split("/")
                if parts == ["api", "vision", "frames"]:
                    agent.channels.received("vision")
                methods = None
                broadcast_routes = {
                    "/api/device-events/stream": "device",
                    "/api/agent-replies/events": "agent",
                    "/api/timers/events": "timer",
                }
                channel = broadcast_routes.get(urlsplit(self.path).path)
                if channel:
                    methods = {"GET"}
                elif parts in (["health"], ["livez"], ["readyz"], ["metrics"]):
                    methods = {"GET"}
                elif parts in (
                    ["api", "logs"],
                    ["api", "skills"],
                    ["api", "voice", "state"],
                    ["api", "a2a", "agents"],
                ) or parts[:2] == ["api", "workflow-runs"]:
                    methods = {"GET"}
                elif parts == ["api", "device-events"] or (
                    len(parts) == 4 and parts[:2] == ["api", "sessions"] and parts[3] == "interrupt"
                ):
                    methods = {"POST"}
                elif parts[:2] == ["api", "webhooks"]:
                    methods = (
                        {"GET", "POST"}
                        if len(parts) == 2
                        else {"DELETE"}
                        if len(parts) == 3
                        else None
                    )
                elif parts == ["api", "vision", "frames"]:
                    methods = {"GET", "POST", "DELETE"}
                elif parts[:2] in (["api", "tools"], ["api", "tool-catalog"]):
                    methods = {"GET"}
                elif parts == ["api", "providers"]:
                    methods = {"GET"}
                elif parts[:2] == ["api", "tool-approvals"]:
                    methods = {"GET"} if len(parts) == 2 else {"GET", "PATCH"}
                elif parts == ["api", "agent-config"]:
                    methods = {"GET", "PATCH"}
                elif parts == ["api", "dashboard", "quick-actions"]:
                    methods = {"GET"}
                elif parts == ["api", "prompt-tasks"]:
                    methods = {"POST"}
                elif parts == ["api", "chat"]:
                    methods = {"GET", "POST"}
                elif parts[:2] in (["api", "products"], ["api", "workflows"], ["api", "timers"]):
                    if len(parts) == 2:
                        methods = {"GET", "POST"}
                    elif len(parts) == 3:
                        methods = (
                            {"POST"}
                            if parts[2] in ("validate", "draft")
                            else (
                                {"GET", "PATCH", "PUT", "DELETE"}
                                if parts[1] == "workflows"
                                else {"GET", "PATCH", "DELETE"}
                            )
                        )
                    elif parts[1] == "products" and parts[3] == "devices":
                        if len(parts) == 4:
                            methods = {"GET", "POST"}
                        elif len(parts) == 5:
                            methods = {"GET", "PATCH", "DELETE"}
                        elif len(parts) == 6 and parts[5] in ("inspect", "events"):
                            methods = {"GET"}
                        elif len(parts) == 6 and parts[5] in ("commands", "decide"):
                            methods = {"POST"}
                        elif len(parts) == 6 and parts[5] == "tags":
                            methods = {"GET", "PUT", "PATCH", "POST", "DELETE"}
                        elif len(parts) == 7 and parts[5:] == ["state", "desired"]:
                            methods = {"PUT"}
                    elif len(parts) == 4 and parts[1] == "products":
                        if parts[3] in ("versions", "tags", "device-sdk"):
                            methods = {"GET"}
                        elif parts[3] == "publish":
                            methods = {"POST"}
                        elif parts[3] == "policy":
                            methods = {"GET", "PATCH"}
                    elif len(parts) == 4 and parts[1] == "workflows" and parts[3] == "enable":
                        methods = {"POST", "PATCH"}
                    elif parts[-1] == "runs":
                        methods = {"GET"}
                if methods is not None and self.command not in methods:
                    return self.send(
                        405, {"code": "METHOD_NOT_ALLOWED", "allowed": sorted(methods)}
                    )
                data = {}
                if channel:
                    query = parse_qs(urlsplit(self.path).query)
                    after = int(self.headers.get("Last-Event-ID", query.get("after", ["0"])[0]))
                    product = query.get("productId", [None])[0]
                    device = query.get("deviceId", [None])[0]
                    # Validate before sending headers so invalid cursors/scopes return JSON errors.
                    events = broadcasts.read(channel, after, product, device)
                    self.send_response(200)
                    self.send_header("Content-Type", "text/event-stream")
                    self.send_header("Cache-Control", "no-store")
                    self.send_header("X-Accel-Buffering", "no")
                    from device_agent.transport_security import request_identity

                    self.send_header("X-Request-ID", request_identity(self))
                    self.end_headers()
                    try:
                        heartbeat = time.monotonic()
                        while not broadcasts.closed.is_set():
                            for eid, event in events:
                                self.wfile.write(
                                    f"id: {eid}\nevent: {event['type']}\ndata: {json.dumps(event)}\n\n".encode()
                                )
                                after = eid
                            if query.get("once") == ["1"]:
                                self.wfile.flush()
                                break
                            if time.monotonic() - heartbeat >= 10:
                                self.wfile.write(b": keepalive\n\n")
                                heartbeat = time.monotonic()
                            self.wfile.flush()
                            if broadcasts.closed.wait(0.25):
                                break
                            events = broadcasts.read(channel, after, product, device)
                    except (BrokenPipeError, ConnectionResetError, TimeoutError, ServiceError):
                        pass
                    return
                if parts == ["api", "providers"] and self.command == "GET":
                    from device_agent.providers import manifests

                    return self.send(200, {"providers": manifests()})
                if parts == ["api", "agent-config"] and self.command == "GET":
                    return self.send(200, settings.read())
                if parts == ["api", "vision", "frames"]:
                    session = hashlib.sha256(self.headers.get("Cookie", "").encode()).hexdigest()
                    if self.command == "POST":
                        size = int(self.headers.get("Content-Length", "0"))
                        if size > frames.max_bytes:
                            raise ServiceError(
                                "FRAME_TOO_LARGE", "Maximum frame size is 6 MiB", 413
                            )
                        if size <= 0:
                            raise ServiceError("INVALID_IMAGE", "Empty frame")
                        mime = self.headers.get_content_type()
                        if mime not in ("image/jpeg", "image/png"):
                            raise ServiceError("INVALID_MIME", "Expected JPEG or PNG")
                        return self.send(201, frames.add(session, mime, self.rfile.read(size)))
                    if self.command == "GET":
                        query = parse_qs(urlsplit(self.path).query)
                        selected = frames.latest(session, int(query.get("count", ["1"])[0]))
                        return self.send(
                            200,
                            {
                                "frames": [
                                    {
                                        "id": fid,
                                        "mimeType": mime,
                                        "data": base64.b64encode(body).decode(),
                                    }
                                    for _, fid, mime, body in selected
                                ]
                            },
                        )
                    if self.command == "DELETE":
                        frames.clear(session)
                        return self.send(200, {"cleared": True})
                if write and self.command != "DELETE":
                    n = int(self.headers.get("Content-Length", "0"))
                    if not 0 < n <= 32768:
                        raise ServiceError("INVALID_BODY", "Body must be 1..32768 bytes")
                    data = json.loads(self.rfile.read(n))
                    if not isinstance(data, dict):
                        raise ServiceError("INVALID_BODY", "Object required")
                if parts == ["api", "tool-approvals"] and self.command == "GET":
                    return self.send(
                        200,
                        {
                            "approvals": agent.capabilities.workspace.pending()
                            + agent.capabilities.jobs.pending()
                        },
                    )
                if len(parts) == 3 and parts[:2] == ["api", "tool-approvals"]:
                    if self.command == "GET":
                        return self.send(
                            200,
                            (
                                agent.capabilities.jobs
                                if parts[2].startswith("job-")
                                else agent.capabilities.workspace
                            ).get(parts[2]),
                        )
                    if self.command == "PATCH":
                        return self.send(
                            200,
                            (
                                agent.capabilities.jobs
                                if parts[2].startswith("job-")
                                else agent.capabilities.workspace
                            ).decide(parts[2], data.get("approved")),
                        )
                if parts == ["api", "agent-config"] and self.command == "PATCH":
                    return self.send(200, settings.update(data.get("config"), data.get("revision")))
                if parts[:2] == ["api", "cloud"]:
                    if cloud is None:
                        raise ServiceError(
                            "CLOUD_NOT_CONFIGURED", "PostgreSQL cloud API is not configured", 503
                        )
                    if (
                        len(parts) == 4
                        and parts[:3] == ["api", "cloud", "scenes"]
                        and self.command == "POST"
                    ):
                        return self.send(
                            200,
                            cloud.scenes.save(
                                parts[3], data.get("definition"), data.get("revision")
                            ),
                        )
                    if (
                        len(parts) == 5
                        and parts[:3] == ["api", "cloud", "scenes"]
                        and parts[4] == "runs"
                        and self.command == "POST"
                    ):
                        return self.send(202, cloud.scenes.start(parts[3]))
                    if (
                        len(parts) == 4
                        and parts[:3] == ["api", "cloud", "scene-runs"]
                        and self.command == "GET"
                    ):
                        return self.send(200, cloud.scenes.get(parts[3]))
                    if parts == ["api", "cloud", "capabilities"]:
                        if self.command == "GET":
                            return self.send(200, cloud.admission.get())
                        if self.command == "PATCH":
                            return self.send(
                                200,
                                cloud.admission.update(data.get("manifest"), data.get("revision")),
                            )
                    if parts == ["api", "cloud", "runs"] and self.command == "POST":
                        return self.send(
                            202, cloud.submit(data, self.headers.get("Idempotency-Key"))
                        )
                    if (
                        len(parts) == 4
                        and parts[:3] == ["api", "cloud", "runs"]
                        and self.command == "GET"
                    ):
                        return self.send(200, cloud.store.get(parts[3]))
                    if parts == ["api", "cloud", "roles"] and self.command == "GET":
                        return self.send(200, {"roles": cloud.store.roles()})
                    raise ServiceError("NOT_FOUND", "Unknown cloud route", 404)
                if parts == ["api", "a2a", "agents"] and self.command == "GET":
                    if directory is None:
                        raise ServiceError("MQTT_UNAVAILABLE", "Use the MQTT gateway", 503)
                    return self.send(200, {"agents": directory.snapshot()})
                if (
                    len(parts) == 4
                    and parts[:2] == ["api", "products"]
                    and parts[3] == "publish"
                    and self.command == "POST"
                ):
                    if directory is None:
                        raise ServiceError("MQTT_UNAVAILABLE", "Use the MQTT gateway", 503)
                    product = service.publish_product(parts[2])
                    return self.send(200, {"product": product, "card": directory.publish(parts[2])})
                if parts == ["api", "monitoring", "ai-usage"] and self.command == "GET":
                    return self.send(200, {"usage": agent.usage.summary()})
                if parts == ["api", "logs"] and self.command == "GET":
                    query = parse_qs(urlsplit(self.path).query)
                    count = min(200, max(1, int(query.get("lines", ["50"])[0])))
                    before = int(query.get("beforeId", [str(2**63 - 1)])[0])
                    after = int(query.get("afterId", ["0"])[0])
                    with service.lock:
                        rows = [
                            dict(row)
                            for row in service.db.execute(
                                "SELECT * FROM console_log WHERE id<? AND id>? ORDER BY id DESC LIMIT ?",
                                (before, after, count),
                            )
                        ]
                    return self.send(200, {"logs": rows})
                if parts == ["api", "webhooks"]:
                    if self.command == "POST":
                        return self.send(201, automation.webhooks.create(data))
                    if self.command == "GET":
                        return self.send(200, {"endpoints": automation.webhooks.endpoints()})
                if (
                    len(parts) == 3
                    and parts[:2] == ["api", "webhooks"]
                    and self.command == "DELETE"
                ):
                    automation.webhooks.delete(parts[2], automation.rules)
                    return self.send(200, {"deleted": parts[2]})
                if len(parts) == 3 and parts[:2] == ["api", "products"]:
                    if self.command == "DELETE":
                        return self.send(200, service.delete_product(parts[2]))
                    if self.command == "PATCH":
                        return self.send(200, {"product": service.update_product(parts[2], data)})
                if len(parts) == 5 and parts[:2] == ["api", "products"] and parts[3] == "devices":
                    if self.command == "DELETE":
                        return self.send(200, service.delete_device(parts[2], parts[4]))
                    if self.command == "PATCH":
                        return self.send(
                            200, {"device": service.update_device(parts[2], parts[4], data)}
                        )
                if (
                    len(parts) == 6
                    and parts[:2] == ["api", "products"]
                    and parts[3] == "devices"
                    and parts[5] == "events"
                    and self.command == "GET"
                ):
                    query = parse_qs(urlsplit(self.path).query)
                    return self.send(
                        200,
                        {
                            "events": service.events(
                                parts[2],
                                parts[4],
                                int(query.get("limit", ["50"])[0]),
                                query.get("beforeId", [None])[0],
                            )
                        },
                    )
                if (
                    len(parts) == 4
                    and parts[:2] == ["api", "products"]
                    and parts[3] == "versions"
                    and self.command == "GET"
                ):
                    return self.send(200, {"versions": service.versions(parts[2])})
                if (
                    len(parts) == 4
                    and parts[:2] == ["api", "products"]
                    and parts[3] == "tags"
                    and self.command == "GET"
                ):
                    return self.send(200, {"tags": service.tags(parts[2])})
                if (
                    len(parts) == 6
                    and parts[:2] == ["api", "products"]
                    and parts[3] == "devices"
                    and parts[5] == "tags"
                ):
                    if self.command == "GET":
                        return self.send(200, {"tags": service.tags(parts[2], parts[4])})
                    if self.command in ("PATCH", "POST", "PUT"):
                        return self.send(
                            200, {"tags": service.set_tags(parts[2], parts[4], data.get("tags"))}
                        )
                    if self.command == "DELETE":
                        return self.send(200, {"tags": service.set_tags(parts[2], parts[4], [])})
                if (
                    len(parts) == 4
                    and parts[:2] == ["api", "products"]
                    and parts[3] == "devices"
                    and self.command == "GET"
                ):
                    query = parse_qs(urlsplit(self.path).query)
                    return self.send(
                        200,
                        service.device_page(
                            parts[2],
                            int(query.get("limit", ["50"])[0]),
                            query.get("afterId", [None])[0],
                            query.get("tag", [None])[0],
                        ),
                    )
                if (
                    len(parts) == 4
                    and parts[:2] == ["api", "products"]
                    and parts[3] == "device-sdk"
                    and self.command == "GET"
                ):
                    from device_agent.device_sdk import generate_sdk

                    return self.send(
                        200,
                        generate_sdk(
                            parts[2],
                            service.product(parts[2]),
                            parse_qs(urlsplit(self.path).query).get("language", ["python"])[0],
                        ),
                        "application/zip",
                    )
                if len(parts) == 4 and parts[:2] == ["api", "products"] and parts[3] == "policy":
                    if self.command == "GET":
                        return self.send(200, {"policy": service.product_policy(parts[2])})
                    if self.command == "PATCH":
                        return self.send(
                            200, {"policy": service.set_product_policy(parts[2], data)}
                        )
                    return self.send(
                        405, {"code": "METHOD_NOT_ALLOWED", "allowed": ["GET", "PATCH"]}
                    )
                if parts == ["api", "products", "draft"] and self.command == "POST":
                    description = data.get("description")
                    if not isinstance(description, str) or not 0 < len(description) <= 4000:
                        raise ServiceError(
                            "INVALID_DESCRIPTION", "Description must be 1..4000 characters"
                        )
                    tool = {
                        "type": "function",
                        "function": {
                            "name": "suggest_device_spec",
                            "description": "Return the proposed device model for human review; never executes commands.",
                            "parameters": {
                                "type": "object",
                                "properties": {"deviceSpec": {"type": "object"}},
                                "required": ["deviceSpec"],
                                "additionalProperties": False,
                            },
                        },
                    }
                    answer = agent.model(
                        [
                            {
                                "role": "system",
                                "content": "Generate a DeviceSpec only. Required fields: name,description,commands,properties,events. Each command has description and parameters. Each parameter has type,description,required (boolean). Types: string,int,float,bool,enum,json,array. Properties have type and description. Events have description,eventType (info,alert,error),outputData. Use suggest_device_spec exactly once. Do not execute actions.",
                            },
                            {"role": "user", "content": description},
                        ],
                        [tool],
                    )
                    try:
                        calls = answer["tool_calls"]
                        if len(calls) != 1 or calls[0]["function"]["name"] != "suggest_device_spec":
                            raise ValueError()
                        proposal = json.loads(calls[0]["function"]["arguments"])["deviceSpec"]
                        from device_agent.device_contract import validate_spec

                        return self.send(
                            200, {"deviceSpec": validate_spec(proposal), "saved": False}
                        )
                    except (KeyError, ValueError, TypeError):
                        raise ServiceError(
                            "MODEL_SPEC_INVALID", "Model did not return a valid DeviceSpec", 502
                        )
                if parts == ["api", "products", "validate"] and self.command == "POST":
                    from device_agent.device_contract import validate_spec

                    return self.send(
                        200, {"valid": True, "deviceSpec": validate_spec(data.get("deviceSpec"))}
                    )
                if (
                    len(parts) == 4
                    and parts[:2] == ["api", "workflows"]
                    and parts[3] == "enable"
                    and self.command in ("POST", "PATCH")
                ):
                    return self.send(
                        200, {"workflow": automation.enable(parts[2], data.get("enabled"))}
                    )
                if parts == ["api", "workflows", "validate"] and self.command == "POST":
                    automation.save(data, persist=False)
                    return self.send(200, {"valid": True})
                if (
                    len(parts) == 7
                    and parts[:2] == ["api", "products"]
                    and parts[3] == "devices"
                    and parts[5:] == ["state", "desired"]
                    and self.command == "PUT"
                ):
                    return self.send(
                        200,
                        {
                            "device": service.update_device(
                                parts[2], parts[4], {"desiredState": data.get("state")}
                            )
                        },
                    )
                if len(parts) == 3 and parts[:2] == ["api", "workflows"]:
                    if self.command == "PUT":
                        if data.get("id", parts[2]) != parts[2]:
                            raise ServiceError("INVALID_ID", "Body and route identifiers differ")
                        return self.send(
                            200, {"workflow": automation.save({**data, "id": parts[2]})}
                        )
                    if self.command == "GET":
                        return self.send(200, {"workflow": automation.get(parts[2])})
                    if self.command == "PATCH":
                        return self.send(
                            200, {"workflow": automation.enable(parts[2], data.get("enabled"))}
                        )
                    if self.command == "DELETE":
                        return self.send(200, automation.delete(parts[2]))
                if len(parts) == 3 and parts[:2] == ["api", "timers"]:
                    if self.command == "GET":
                        return self.send(200, {"timer": schedules.get(parts[2])})
                    if self.command == "DELETE":
                        return self.send(200, schedules.delete(parts[2]))
                if self.command == "DELETE":
                    raise ServiceError("NOT_FOUND", "Unknown endpoint", 404)
                if not write and parts == ["metrics"]:
                    body = agent.metrics.render() + agent.channels.render()
                    cache = getattr(agent, "voice_cache", None)
                    if cache:
                        body += cache.render()
                    self.send_response(200)
                    self.send_header("Content-Type", "text/plain; version=0.0.4; charset=utf-8")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                    return
                if not write and parts == ["livez"]:
                    return self.send(200, {"status": "ok"})
                if not write and parts == ["health"]:
                    ready = service.check_health()
                    transport = getattr(directory, "client", None)
                    return self.send(
                        200 if ready else 503,
                        {
                            "status": "ok" if ready else "not_ready",
                            "checks": {
                                "database": {"ready": ready},
                                "mqtt": {
                                    "connected": bool(transport and transport.is_connected()),
                                    "required": False,
                                },
                            },
                        },
                    )
                if not write and parts == ["readyz"]:
                    try:
                        ready = service.check_health()
                    except sqlite3.Error:
                        ready = False
                    return self.send(
                        200 if ready else 503, {"checks": {"database": {"ready": ready}}}
                    )
                if (
                    not write
                    and len(parts) == 4
                    and parts[:2] == ["api", "workflows"]
                    and parts[3] == "runs"
                ):
                    return self.send(200, {"runs": automation.runs(parts[2])})
                if parts == ["api", "skills"] and not write:
                    tools = {t["function"]["name"] for t in agent.capabilities.catalog()}
                    available = agent.capabilities.skills(tools)
                    return self.send(
                        200,
                        {
                            "skills": [
                                {k: v for k, v in s.items() if k != "content"} for s in available
                            ],
                            "issues": agent.capabilities.skill_issues,
                        },
                    )
                if parts == ["api", "timers"]:
                    return self.send(
                        201 if write else 200,
                        {"timer": schedules.create(data)}
                        if write
                        else {"timers": schedules.list()},
                    )
                if len(parts) == 3 and parts[:2] == ["api", "timers"] and self.command == "PATCH":
                    return self.send(200, schedules.update(parts[2], data))
                if (
                    len(parts) == 4
                    and parts[:2] == ["api", "timers"]
                    and parts[3] == "runs"
                    and not write
                ):
                    return self.send(200, {"runs": schedules.runs(parts[2])})
                if parts == ["api", "workflows"]:
                    return self.send(
                        201 if write else 200,
                        {"workflow": automation.save(data)}
                        if write
                        else {"workflows": automation.rules()},
                    )
                if parts == ["api", "device-events"] and write:
                    return self.send(200, {"runs": automation.ingest(data)})
                if parts == ["api", "workflow-runs"] and not write:
                    return self.send(200, {"runs": automation.runs()})
                if len(parts) == 3 and parts[:2] == ["api", "workflow-runs"] and not write:
                    return self.send(200, automation.run(parts[2]))
                if (
                    len(parts) == 4
                    and parts[:2] == ["api", "sessions"]
                    and parts[3] == "interrupt"
                    and write
                ):
                    return self.send(200, {"interrupted": streams.interrupt(parts[2])})
                if parts == ["api", "dashboard", "quick-actions"]:
                    from device_agent.prompt_tasks import QUICK_ACTIONS

                    return self.send(200, {"actions": QUICK_ACTIONS})
                if parts == ["api", "prompt-tasks"] or (
                    parts == ["api", "chat"] and write and "promptTask" in data
                ):
                    from device_agent.prompt_tasks import PromptTasks

                    return self.send(200, PromptTasks(agent.model).run(data))
                if parts == ["api", "chat"]:
                    if write:
                        from device_agent.streams import normalize_chat

                        data = normalize_chat(data)
                    event_format = (
                        data.get("eventFormat", "standard")
                        if write
                        else parse_qs(urlsplit(self.path).query).get("eventFormat", ["standard"])[0]
                    )
                    if event_format not in ("standard", "legacy", "guide"):
                        raise ServiceError(
                            "INVALID_EVENT_FORMAT", "Use standard, legacy or guide event format"
                        )

                    def wire_event(event):
                        if event_format == "legacy":
                            return event
                        if event_format == "guide":
                            kind = event["type"]
                            if kind == "status":
                                kind = "thinking" if event.get("status") == "thinking" else "start"
                            elif kind == "text_delta":
                                kind = "text_block"
                            return {**event, "type": kind}
                        return {
                            **event,
                            "type": {"status": "started", "text_delta": "delta"}.get(
                                event["type"], event["type"]
                            ),
                        }

                    if write:
                        visual = agent.visual_context.context(
                            hashlib.sha256(self.headers.get("Cookie", "").encode()).hexdigest(),
                            data.get("visionRefs"),
                        )
                        rid = streams.start(
                            data, self.headers.get("Idempotency-Key"), visual_context=visual
                        )
                        after = 0
                    else:
                        query = parse_qs(urlsplit(self.path).query)
                        rid = query.get("runId", [""])[0]
                        data = {
                            "resumeOnDisconnect": query.get("resumeOnDisconnect", ["0"])[0] == "1"
                        }
                        after = int(self.headers.get("Last-Event-ID", "0"))
                        streams.read(rid, after)
                    if write and data.get("stream") is False:
                        while True:
                            events, status = streams.read(rid, 0)
                            if status != "running":
                                break
                            time.sleep(0.05)
                        complete = next(
                            (
                                event
                                for _, event in reversed(events)
                                if event.get("type") == "complete"
                            ),
                            {},
                        )
                        error = next(
                            (
                                event
                                for _, event in reversed(events)
                                if event.get("type") == "error"
                            ),
                            None,
                        )
                        return self.send(
                            200,
                            {
                                "runId": rid,
                                "sessionId": data.get("sessionId", "default"),
                                "status": status,
                                "content": complete.get("content", ""),
                                "text": complete.get("content", ""),
                                "events": [wire_event(event) for _, event in events],
                                "error": error,
                            },
                        )
                    self.send_response(200)
                    self.send_header("Content-Type", "text/event-stream")
                    self.send_header("Cache-Control", "no-cache")
                    self.send_header("X-Run-ID", rid)
                    self.send_header("X-Event-Format", event_format)
                    from device_agent.transport_security import request_identity

                    self.send_header("X-Request-ID", request_identity(self))
                    self.end_headers()
                    heartbeat = time.monotonic()
                    try:
                        while True:
                            events, status = streams.read(rid, after)
                            for eid, event in events:
                                event = wire_event(event)
                                self.wfile.write(
                                    f"id: {eid}\nevent: {event['type']}\ndata: {json.dumps(event)}\n\n".encode()
                                )
                                after = eid
                            if time.monotonic() - heartbeat >= 0.4:
                                self.wfile.write(b": keepalive\n\n")
                                heartbeat = time.monotonic()
                            self.wfile.flush()
                            if status != "running":
                                break
                            time.sleep(0.1)
                    except (BrokenPipeError, ConnectionResetError):
                        if not data.get("resumeOnDisconnect", False):
                            streams.interrupt_run(rid)
                    return
                if parts == ["api", "products"]:
                    return self.send(
                        201 if write else 200,
                        {"product": service.create_product(data)}
                        if write
                        else {"products": service.products()},
                    )
                if len(parts) >= 3 and parts[:2] == ["api", "products"]:
                    pid = parts[2]
                    if len(parts) == 3 and not write:
                        return self.send(200, {"product": service.product_info(pid)})
                    if parts[3:] == ["devices"]:
                        return self.send(
                            201 if write else 200,
                            {"device": service.register(pid, data)}
                            if write
                            else {"devices": service.devices(pid)},
                        )
                    if len(parts) >= 5 and parts[3] == "devices":
                        did = parts[4]
                        if not write and (len(parts) == 5 or parts[5:] == ["inspect"]):
                            return self.send(200, {"device": service.inspect(pid, did)})
                        if parts[5:] == ["decide"] and self.command == "POST":
                            from device_agent.command_planner import CommandPlanner

                            permitted = set(service.product(pid)["commands"])
                            for names in (
                                settings.snapshot().get("permissions", {}).get("tools"),
                                service.product_policy(pid).get("toolNames"),
                            ):
                                if names is not None and "use_command" not in names:
                                    permitted.intersection_update(names)
                            try:
                                return self.send(
                                    200,
                                    CommandPlanner(
                                        service,
                                        agent.decision_model,
                                        agent.execute,
                                        allowed_commands=permitted,
                                    ).run(pid, did, data.get("instruction")),
                                )
                            except ServiceError as exc:
                                return self.send(
                                    exc.status,
                                    {
                                        "code": exc.code,
                                        "error": str(exc),
                                        "steps": getattr(exc, "steps", []),
                                    },
                                )
                        if parts[5:] == ["commands"] and write:
                            return self.send(
                                200,
                                service.command(
                                    pid,
                                    did,
                                    data,
                                    self.headers.get("Idempotency-Key", uuid4().hex),
                                    agent.execute,
                                ),
                            )
                if (
                    parts == ["api", "tool-catalog"]
                    or (parts[:2] == ["api", "tools"] and len(parts) <= 3)
                ) and not write:
                    tools = [
                        {
                            "name": t["function"]["name"],
                            "description": t["function"]["description"],
                            "schema": t["function"]["parameters"],
                        }
                        for t in agent.capabilities.catalog()
                    ]
                    tools += [
                        {"productId": p["id"], **t}
                        for p in service.products()
                        for t in service.tools(p["id"])
                    ]
                    for tool in tools:
                        name = tool["name"]
                        tool["group"] = (
                            "vision"
                            if name == "inspect_visual_context"
                            else "memory"
                            if name
                            in ("remember", "search_memory", "list_memories", "forget_memory")
                            else "skill"
                            if name in ("use_skill", "read_file")
                            else "workflow"
                            if name
                            in (
                                "save_workflow",
                                "list_workflows",
                                "set_workflow_enabled",
                                "delete_workflow",
                            )
                            else "timer"
                            if name
                            in (
                                "schedule_task",
                                "list_scheduled_tasks",
                                "update_scheduled_task",
                                "cancel_scheduled_task",
                            )
                            else "a2a"
                            if name == "use_a2a"
                            else "workspace"
                            if name
                            in (
                                "write_file",
                                "execute_command",
                                "list_directory",
                                "get_tool_approval",
                            )
                            else "extension"
                            if name in agent.capabilities.extensions
                            else "device"
                        )
                        tool.setdefault(
                            "approval",
                            "required"
                            if name in ("write_file", "execute_command", "use_device_job")
                            else "none",
                        )
                        tool.setdefault(
                            "execution",
                            "effect"
                            if name
                            in {
                                "use_command",
                                "use_device_job",
                                "log_event",
                                "remember",
                                "forget_memory",
                                "update_device_state",
                                "save_workflow",
                                "set_workflow_enabled",
                                "delete_workflow",
                                "schedule_task",
                                "update_scheduled_task",
                                "cancel_scheduled_task",
                                "write_file",
                                "execute_command",
                                "use_a2a",
                            }
                            else "read",
                        )
                        tool["sequential"] = name in (
                            "use_command",
                            "write_file",
                            "execute_command",
                        )
                    product = parse_qs(urlsplit(self.path).query).get("productId", [None])[0]
                    if product:
                        service.product(product)
                        tools = [tool for tool in tools if tool.get("productId") in (None, product)]
                    if len(parts) == 3:
                        matches = [tool for tool in tools if tool["name"] == parts[2]]
                        if not matches:
                            raise ServiceError("NOT_FOUND", "Tool not found", 404)
                        if len(matches) > 1:
                            raise ServiceError("SCOPE_REQUIRED", "Select productId for this tool")
                        return self.send(200, matches[0])
                    return self.send(200, {"tools": tools})
                raise ServiceError("NOT_FOUND", "Route not implemented", 404)
            except ContractError as exc:
                self.send(400, {"code": exc.code, "path": exc.path, "error": str(exc)})
            except ServiceError as exc:
                if parts == ["api", "vision", "frames"]:
                    agent.channels.failure("vision")
                self.send(exc.status, {"code": exc.code, "error": str(exc)})
            except (ValueError, TypeError, RecursionError):
                self.send(400, {"code": "INVALID_BODY", "error": "Invalid input"})

        def do_GET(self):
            self.route()

        def do_POST(self):
            # CLI needs no Origin; browsers from another origin cannot mutate local state.
            origin = self.headers.get("Origin")
            from device_agent.transport_security import origins

            if origin and origin not in origins(self.server):
                return self.send(403, {"code": "ORIGIN_DENIED"})
            self.route(True)

        do_PUT = do_POST
        do_PATCH = do_POST
        do_DELETE = do_POST

        def log_request(self, code="-", size="-"):
            agent.channels.received("http")
            if str(code).isdigit() and int(code) >= 400:
                agent.channels.failure("http")

        def log_message(self, *args):
            pass

    Handler.streams = streams
    Handler.settings = settings
    Handler.agent = agent
    Handler.automation = automation
    Handler.frames = frames
    Handler.schedules = schedules
    Handler.broadcasts = broadcasts
    return Handler


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--port", type=int, default=3000)
    parser.add_argument("--db", type=Path, default=Path(".device_agent/device-agent.sqlite"))
    args = parser.parse_args()
    args.db.parent.mkdir(parents=True, exist_ok=True)
    service = DeviceService(args.db)
    from device_agent.auth import protect

    handler = protect(handler_for(service), service)
    stop = threading.Event()

    def scheduler():
        while not stop.wait(1):
            handler.frames.expire()
            handler.schedules.tick()

    worker = threading.Thread(target=scheduler, daemon=True)
    worker.start()
    server = ThreadingHTTPServer(("127.0.0.1", args.port), handler)
    print(f"Device REST: http://127.0.0.1:{args.port} (local simulator)", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        stop.set()
        handler.broadcasts.closed.set()
        handler.streams.shutdown()
        worker.join(timeout=35)
        server.server_close()
        if not worker.is_alive():
            service.db.close()
