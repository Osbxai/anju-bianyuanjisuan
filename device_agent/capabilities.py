"""Scoped baseline tools, durable memory, validated local skills."""

import json
import re
import time
from copy import deepcopy
from pathlib import Path

from device_agent.device_service import ServiceError


def descriptor(name, description, properties, required, execution="read"):
    return {
        "type": "function",
        "function": {
            "name": name,
            "description": description,
            "parameters": {
                "type": "object",
                "properties": deepcopy(properties),
                "required": required,
                "additionalProperties": False,
            },
        },
    }


class Capabilities:
    def __init__(self, service, skills_path=None, extensions_path=None):
        self.extensions = {}
        self.workspace = None
        self.jobs = None
        self.visual_context = None
        self.s = service
        self.collaboration = None
        self.automation = None
        self.schedules = None
        self.root = skills_path or Path(__file__).resolve().parents[1] / ".agents/skills"
        self.knowledge_root = Path(__file__).resolve().parents[1] / "knowledge"
        from device_agent.tool_extensions import load_extensions

        reserved = {tool["function"]["name"] for tool in self.catalog()} | {
            "inspect_visual_context",
            "use_device_job",
            "query_device_job",
            "list_directory",
            "get_tool_approval",
            "write_file",
            "execute_command",
            "use_a2a",
            "save_workflow",
            "list_workflows",
            "set_workflow_enabled",
            "delete_workflow",
            "schedule_task",
            "list_scheduled_tasks",
            "update_scheduled_task",
            "cancel_scheduled_task",
        }
        commands = {
            tool["name"] for product in service.products() for tool in service.tools(product["id"])
        }
        if reserved & commands:
            raise ServiceError(
                "TOOL_NAME_CONFLICT",
                "Commands conflict with tools: " + ", ".join(sorted(reserved & commands)),
            )
        self.extensions = load_extensions(
            extensions_path or self.root.parent / "tools", reserved | commands
        )
        self.skills({tool["function"]["name"] for tool in self.catalog()})
        with service.lock, service.db:
            service.db.execute(
                "CREATE TABLE IF NOT EXISTS memories(product_id TEXT,device_id TEXT,key TEXT,value TEXT,PRIMARY KEY(product_id,device_id,key))"
            )

    def catalog(self):
        string = {"type": "string"}
        tools = [
            descriptor("inspect_device", "Read current scoped device state.", {}, []),
            descriptor("list_product_devices", "List devices in the current product only.", {}, []),
            descriptor(
                "use_command",
                "Execute a declared command on current device; inspect result before claiming success.",
                {"id": string, "input": {"type": "object"}},
                ["id", "input"],
            ),
            descriptor(
                "log_event",
                "Record a note in the current execution trace.",
                {"message": string},
                ["message"],
            ),
            descriptor(
                "remember",
                "Store a user-authorized fact in current product/device scope.",
                {"key": string, "value": string},
                ["key", "value"],
            ),
            descriptor(
                "search_memory", "Search facts in current scope.", {"query": string}, ["query"]
            ),
            descriptor(
                "search_knowledge",
                "Search the home-care RAG knowledge base for protocols, escalation rules, and failure fallbacks.",
                {"query": string, "topK": {"type": "integer"}},
                ["query"],
            ),
            descriptor(
                "use_skill", "Read a validated available skill.", {"name": string}, ["name"]
            ),
        ]
        tools.extend(
            [
                descriptor(
                    "aggregate_device_history",
                    "Summarize at most 200 recent scoped numeric telemetry samples; reports whether the result is truncated.",
                    {"field": string, "windowSeconds": {"type": "integer"}},
                    ["field"],
                ),
                descriptor(
                    "read_file",
                    "Read a UTF-8 resource only within an available skill directory; never reads the workspace.",
                    {"base": string, "path": string},
                    ["base", "path"],
                ),
                descriptor(
                    "query_event_page",
                    "Read scoped device events, newest first; use before cursor for older pages.",
                    {"limit": {"type": "integer"}, "before": {"type": "integer"}},
                    [],
                ),
                descriptor(
                    "query_metric_page",
                    "Read scoped telemetry summaries, at most 200 events.",
                    {"limit": {"type": "integer"}},
                    [],
                ),
                descriptor(
                    "update_device_state",
                    "Store desired state only; does not actuate hardware.",
                    {"state": {"type": "object"}},
                    ["state"],
                ),
                descriptor(
                    "list_memories", "List up to 100 memories in the current device scope.", {}, []
                ),
                descriptor(
                    "forget_memory",
                    "Delete a user-selected memory from the current device scope.",
                    {"key": string},
                    ["key"],
                ),
                descriptor(
                    "query_service_logs", "Read the latest scoped command delivery records.", {}, []
                ),
            ]
        )
        if self.automation is not None:
            tools.extend(
                [
                    descriptor(
                        "save_workflow",
                        "Validate and save a workflow limited to the current product/device.",
                        {"workflow": {"type": "object"}},
                        ["workflow"],
                    ),
                    descriptor(
                        "list_workflows", "List workflows in the current device scope.", {}, []
                    ),
                    descriptor(
                        "set_workflow_enabled",
                        "Enable or pause a workflow in the current device scope.",
                        {"id": string, "enabled": {"type": "boolean"}},
                        ["id", "enabled"],
                    ),
                    descriptor(
                        "delete_workflow",
                        "Delete a scoped workflow; retain its audit history.",
                        {"id": string},
                        ["id"],
                    ),
                ]
            )
        if self.schedules is not None:
            tools.extend(
                [
                    descriptor(
                        "schedule_task",
                        "Create a scoped scheduled task with a snapshot of currently allowed tools.",
                        {
                            "instruction": string,
                            "scheduleKind": string,
                            "scheduleExpr": string,
                            "timezone": string,
                        },
                        ["instruction", "scheduleKind", "scheduleExpr"],
                    ),
                    descriptor(
                        "list_scheduled_tasks",
                        "List scheduled tasks for the current device.",
                        {},
                        [],
                    ),
                    descriptor(
                        "update_scheduled_task",
                        "Update a scoped timer without expanding its permissions.",
                        {"id": string, "changes": {"type": "object"}},
                        ["id", "changes"],
                    ),
                    descriptor(
                        "cancel_scheduled_task",
                        "Cancel a scoped timer while retaining execution history.",
                        {"id": string},
                        ["id"],
                    ),
                ]
            )
        if self.collaboration is not None:
            tools.append(
                descriptor(
                    "use_a2a",
                    "Ask an explicitly authorized peer agent.",
                    {"agentId": string, "message": string},
                    ["agentId", "message"],
                )
            )
        if self.workspace is not None:
            tools.extend(
                [
                    descriptor(
                        "list_directory",
                        "List up to 200 entries in the confined workspace.",
                        {"path": string},
                        [],
                    ),
                    descriptor(
                        "get_tool_approval",
                        "Read the current device approval status; pending is not success.",
                        {"id": string},
                        ["id"],
                    ),
                ]
            )
            if self.workspace.permissions().get("writeFile"):
                tools.append(
                    descriptor(
                        "write_file",
                        "Request explicit human approval to write a workspace file; never claims success while pending.",
                        {"path": string, "content": string},
                        ["path", "content"],
                    )
                )
            if self.workspace.permissions().get("executeCommand"):
                tools.append(
                    descriptor(
                        "execute_command",
                        "Request explicit human approval for an allowlisted local executable, with a 10 second limit and no shell.",
                        {"argv": {"type": "array", "items": {"type": "string"}}},
                        ["argv"],
                    )
                )
        if self.jobs is not None:
            tools.extend(
                [
                    descriptor(
                        "use_device_job",
                        "Request human approval for a product-declared multi-command device job. Pending is not execution success. Requires command permission too.",
                        {
                            "jobId": string,
                            "input": {
                                "type": "object",
                                "properties": {},
                                "additionalProperties": False,
                            },
                        },
                        ["jobId"],
                    ),
                    descriptor(
                        "query_device_job",
                        "Read progress and receipts for a job in the current device scope.",
                        {"id": string},
                        ["id"],
                    ),
                ]
            )
        if self.visual_context is not None:
            tools.append(
                descriptor(
                    "inspect_visual_context",
                    "Analyze only current authenticated visual frames; no commands or diagnosis.",
                    {
                        "question": {"type": "string"},
                        "count": {"type": "integer", "minimum": 1, "maximum": 3},
                    },
                    [],
                )
            )
        tools.extend(extension["definition"] for extension in self.extensions.values())
        return tools

    def skills(self, tools):
        import hashlib

        result = []
        seen = set()
        self.skill_issues = []
        for path in sorted(self.root.glob("*/SKILL.md")):

            def invalid(message):
                raise ServiceError("INVALID_SKILL", str(path) + ": " + message)

            try:
                if path.is_symlink() or not path.resolve().is_relative_to(self.root.resolve()):
                    invalid("Skill outside trusted directory")
                raw = path.read_bytes()
                if len(raw) > 65536:
                    invalid("Skill exceeds 64 KiB")
                text = raw.decode("utf-8")
                parts = text.split("---", 2)
                if len(parts) != 3 or parts[0].strip():
                    invalid("Frontmatter required")
                header = {}
                for line in parts[1].splitlines():
                    if not line.strip():
                        continue
                    if ":" not in line:
                        invalid("Invalid frontmatter line")
                    key, value = line.split(":", 1)
                    key = key.strip()
                    if key in header:
                        invalid("Duplicate field " + key)
                    header[key] = value.strip()
                name = header.get("name", "")
                description = header.get("description", "")
                if name in seen:
                    invalid("Duplicate skill name " + name)
                seen.add(name)
                if (
                    name != path.parent.name
                    or not re.fullmatch("[a-z0-9][a-z0-9._:-]*", name)
                    or not description
                ):
                    invalid("Name must match directory and description is required")
                metadata = json.loads(header.get("metadata", "{}"))
                if not isinstance(metadata, dict):
                    invalid("Metadata object required")
                for key, entries in metadata.items():
                    if key.startswith("requires.") and (
                        not isinstance(entries, list)
                        or any(not isinstance(x, str) or not x for x in entries)
                        or len(entries) != len(set(entries))
                    ):
                        invalid("Invalid " + key)
                missing = set(metadata.get("requires.tools", [])) - set(tools)
                unsupported = [
                    key
                    for key, value in metadata.items()
                    if key.startswith("requires.") and key != "requires.tools" and value
                ]
                if missing or unsupported:
                    self.skill_issues.append(
                        {
                            "file": str(path),
                            "name": name,
                            "disabled": True,
                            "missingTools": sorted(missing),
                            "unsupportedRequirements": unsupported,
                        }
                    )
                    continue
                result.append(
                    {
                        "name": name,
                        "description": description,
                        "content": parts[2].strip(),
                        "baseHint": "skill:" + name,
                        "skillMdSha256": hashlib.sha256(raw).hexdigest(),
                    }
                )
            except ServiceError:
                raise
            except (ValueError, OSError, TypeError) as exc:
                invalid("Cannot parse skill: " + type(exc).__name__)
        return result

    def execute(self, name, args, pid, did, idem, provider, active_tools=None, active_skills=None):
        if name in ("use_device_job", "query_device_job") and self.jobs is not None:
            from device_agent.tool_extensions import validate_input

            schema = next(
                tool["function"]["parameters"]
                for tool in self.catalog()
                if tool["function"]["name"] == name
            )
            validate_input(args, schema)
            if name == "query_device_job":
                return self.jobs.get(args["id"], pid, did)
            if active_tools is not None and "use_command" not in active_tools:
                raise ServiceError("TOOL_NOT_ALLOWED", "Command permission required for jobs", 403)
            return self.jobs.request(pid, did, args, idem)
        if (
            name in ("write_file", "execute_command", "get_tool_approval", "list_directory")
            and self.workspace is not None
        ):
            from device_agent.tool_extensions import validate_input

            schema = next(
                (
                    tool["function"]["parameters"]
                    for tool in self.catalog()
                    if tool["function"]["name"] == name
                ),
                None,
            )
            if schema is None:
                raise ServiceError("TOOL_NOT_ALLOWED", "Workspace tool disabled", 403)
            validate_input(args, schema)
            self.s.inspect(pid, did)
            if name == "get_tool_approval":
                if self.jobs is not None and args.get("id", "").startswith("job-"):
                    return self.jobs.get(args["id"], pid, did)
                return self.workspace.get(args.get("id"), pid, did)
            if name == "list_directory":
                return self.workspace.list(args.get("path", ""))
            return self.workspace.request(name, args, pid, did, idem)
        if (
            name == "read_file"
            and isinstance(args, dict)
            and args.get("base") == "workspace"
            and self.workspace is not None
        ):
            if set(args) != {"base", "path"}:
                raise ServiceError("INVALID_TOOL_ARGUMENTS", "Base and path required")
            self.s.inspect(pid, did)
            return self.workspace.read(args.get("path"))
        if name in self.extensions:
            from device_agent.tool_extensions import validate_input

            extension = self.extensions[name]
            validate_input(args, extension["definition"]["function"]["parameters"])
            self.s.inspect(pid, did)
            try:
                result = extension["execute"](
                    {"productId": pid, "deviceId": did, "idempotencyKey": idem}, args
                )
            except ServiceError:
                raise
            except Exception as exc:
                raise ServiceError("EXTENSION_FAILED", "Tool extension failed") from exc
            if len(json.dumps(result, allow_nan=False).encode()) > 32768:
                raise ServiceError("TOOL_OUTPUT_TOO_LARGE", "Extension output exceeds 32 KiB")
            return result
        schemas = {t["function"]["name"]: t["function"]["parameters"] for t in self.catalog()}
        schema = schemas.get(name)
        if schema is None:
            raise ServiceError("TOOL_NOT_ALLOWED", "Unknown baseline tool")
        if (
            not isinstance(args, dict)
            or set(args) - set(schema["properties"])
            or not set(schema["required"]) <= set(args)
        ):
            raise ServiceError("INVALID_TOOL_ARGUMENTS", "Invalid arguments")
        for k, v in args.items():
            kind = schema["properties"][k]["type"]
            if kind == "boolean" and type(v) is not bool:
                raise ServiceError("INVALID_TOOL_ARGUMENTS", "Boolean required")
            if kind == "integer" and (type(v) is not int or not 1 <= v <= 2**63 - 1):
                raise ServiceError("INVALID_TOOL_ARGUMENTS", "Positive integer required")
            if (kind == "string" and (not isinstance(v, str) or len(v) > 8000)) or (
                kind == "object" and not isinstance(v, dict)
            ):
                raise ServiceError("INVALID_TOOL_ARGUMENTS", "Invalid type")
        self.s.inspect(pid, did)
        if name in ("save_workflow", "list_workflows", "set_workflow_enabled", "delete_workflow"):

            def check(rule):
                if rule.get("productId") != pid or rule.get("trigger", {}).get("deviceId") != did:
                    raise ServiceError("SCOPE_DENIED", "Workflow outside current scope", 403)

            if name == "list_workflows":
                return {
                    "workflows": [
                        rule
                        for rule in self.automation.rules()
                        if rule.get("productId") == pid
                        and rule.get("trigger", {}).get("deviceId") == did
                    ]
                }
            if name == "save_workflow":
                import copy

                rule = copy.deepcopy(args["workflow"])
                try:
                    check(self.automation.get(rule.get("id")))
                except ServiceError as exc:
                    if exc.code != "NOT_FOUND":
                        raise
                if rule.get("productId", pid) != pid:
                    raise ServiceError("SCOPE_DENIED", "Product override denied", 403)
                rule["productId"] = pid
                if not isinstance(rule.get("trigger"), dict):
                    raise ServiceError("INVALID_WORKFLOW", "Trigger required")
                if rule["trigger"].get("deviceId", did) != did:
                    raise ServiceError("SCOPE_DENIED", "Device override denied", 403)
                rule["trigger"]["deviceId"] = did
                from device_agent.flow import validate

                actions = validate(rule["flow"]) if "flow" in rule else rule.get("actions", [])
                for action in actions:
                    if not isinstance(action, dict):
                        raise ServiceError("INVALID_ACTION", "Action object required")
                    if active_tools is not None:
                        if action.get("type") == "use_device_job" and not {
                            "use_device_job",
                            "use_command",
                        } <= set(active_tools):
                            raise ServiceError(
                                "TOOL_NOT_ALLOWED", "Job and command permissions required", 403
                            )
                        needed = (
                            action.get("id")
                            if action.get("type") == "use_command"
                            else action.get("type")
                        )
                        if needed not in active_tools and not (
                            action.get("type") == "use_command" and "use_command" in active_tools
                        ):
                            raise ServiceError(
                                "TOOL_NOT_ALLOWED",
                                "Workflow action exceeds current permissions",
                                403,
                            )
                    if action.get("productId", pid) != pid or action.get("deviceId", did) != did:
                        raise ServiceError("SCOPE_DENIED", "Action outside current scope", 403)
                for node in rule.get("flow", {}).get("steps", []):
                    if node.get("type") == "agent" and active_tools is not None:
                        config = node["agent"]
                        if (
                            not set(config.get("allowedTools", [])) <= set(active_tools)
                            or not set(config.get("allowedActions", [])) <= set(active_tools)
                            or not set(config.get("allowedSkills", [])) <= set(active_skills or [])
                        ):
                            raise ServiceError(
                                "TOOL_NOT_ALLOWED",
                                "Workflow agent exceeds current permissions",
                                403,
                            )
                return self.automation.save(rule)
            check(self.automation.get(args["id"]))
            return (
                self.automation.enable(args["id"], args["enabled"])
                if name == "set_workflow_enabled"
                else self.automation.delete(args["id"])
            )
        if name in (
            "schedule_task",
            "list_scheduled_tasks",
            "update_scheduled_task",
            "cancel_scheduled_task",
        ):
            if name == "list_scheduled_tasks":
                return {
                    "timers": [
                        timer
                        for timer in self.schedules.list()
                        if timer.get("productId") == pid
                        and timer.get("deviceId") == did
                        and timer["status"] != "deleted"
                    ]
                }
            if name == "schedule_task":
                safe = {
                    "inspect_device",
                    "list_product_devices",
                    "query_metric_page",
                    "query_event_page",
                    "aggregate_device_history",
                    "use_command",
                    "log_event",
                    "search_memory",
                    "use_skill",
                } | {tool["name"] for tool in self.s.tools(pid)}
                return self.schedules.create(
                    {
                        **args,
                        "productId": pid,
                        "deviceId": did,
                        "executionPolicy": {
                            "toolNames": sorted(set(active_tools or []) & safe),
                            "skillNames": sorted(active_skills or []),
                        },
                    }
                )
            timer = self.schedules.get(args["id"])
            if (timer.get("productId"), timer.get("deviceId")) != (pid, did):
                raise ServiceError("SCOPE_DENIED", "Timer outside current scope", 403)
            return (
                self.schedules.update(args["id"], args["changes"])
                if name == "update_scheduled_task"
                else self.schedules.delete(args["id"])
            )
        if name == "aggregate_device_history":

            field = args["field"]
            window = args.get("windowSeconds", 3600)
            if window > 86400:
                raise ServiceError("INVALID_WINDOW", "History window is at most 86400 seconds")
            definition = self.s.product(pid)["properties"].get(field)
            if not definition or definition["type"] not in ("int", "float"):
                raise ServiceError("INVALID_METRIC", "Declared numeric property required")
            events = self.s.events(pid, did, 200)
            values = [
                event["payload"][field]
                for event in events
                if event["kind"] == "telemetry"
                and event["occurred_at"] >= time.time() - window
                and field in event["payload"]
                and type(event["payload"][field]) in (int, float)
            ]
            return {
                "field": field,
                "count": len(values),
                "minimum": min(values) if values else None,
                "maximum": max(values) if values else None,
                "mean": sum(value / len(values) for value in values) if values else None,
                "complete": len(events) < 200,
                "sampleLimit": 200,
            }
        if name == "read_file":
            if not args["base"].startswith("skill:"):
                raise ServiceError("PATH_DENIED", "Only skill resources are allowed", 403)
            skill_name = args["base"][6:]
            available = {
                skill["name"]
                for skill in self.skills(
                    set(schemas) | {tool["name"] for tool in self.s.tools(pid)}
                )
            }
            if active_skills is not None:
                available &= set(active_skills)
            if skill_name not in available:
                raise ServiceError("SKILL_UNAVAILABLE", "Skill unavailable", 403)
            root = (self.root / skill_name).resolve()
            target = (root / args["path"]).resolve()
            if not target.is_relative_to(root) or not target.is_file():
                raise ServiceError("PATH_DENIED", "Resource outside skill directory", 403)
            if target.stat().st_size > 65536:
                raise ServiceError("RESOURCE_TOO_LARGE", "Skill resource exceeds 64 KiB", 413)
            return {
                "base": args["base"],
                "path": args["path"],
                "content": target.read_text(encoding="utf-8"),
            }
        if name == "use_a2a":
            return self.collaboration.call(args["agentId"], args["message"])
        if name == "log_event":
            from uuid import uuid4

            identity = uuid4().hex
            with self.s.lock, self.s.db:
                self.s.db.execute(
                    "INSERT INTO device_events VALUES(?,?,?,?,?,?)",
                    (
                        identity,
                        pid,
                        did,
                        "device_event",
                        time.time(),
                        json.dumps({"message": args["message"], "source": "agent"}),
                    ),
                )
            return {"id": identity, "message": args["message"], "source": "agent"}
        if name == "query_event_page":
            return {"events": self.s.events(pid, did, args.get("limit", 50), args.get("before"))}
        if name == "query_metric_page":
            return {
                "events": [
                    event
                    for event in self.s.events(pid, did, args.get("limit", 50))
                    if event["kind"] == "telemetry"
                ]
            }
        if name == "update_device_state":
            return self.s.update_device(pid, did, {"desiredState": args["state"]})
        if name == "list_memories":
            with self.s.lock:
                return {
                    "memories": [
                        dict(row)
                        for row in self.s.db.execute(
                            "SELECT key,value FROM memories WHERE product_id=? AND device_id=? ORDER BY key LIMIT 100",
                            (pid, did),
                        )
                    ]
                }
        if name == "forget_memory":
            with self.s.lock, self.s.db:
                deleted = self.s.db.execute(
                    "DELETE FROM memories WHERE product_id=? AND device_id=? AND key=?",
                    (pid, did, args["key"]),
                ).rowcount
            return {"deleted": bool(deleted)}
        if name == "query_service_logs":
            with self.s.lock:
                return {
                    "commands": [
                        dict(row)
                        for row in self.s.db.execute(
                            "SELECT request_id,action,status,created FROM device_commands WHERE product_id=? AND device_id=? ORDER BY created DESC LIMIT 50",
                            (pid, did),
                        )
                    ]
                }
        if name == "inspect_device":
            return self.s.inspect(pid, did)
        if name == "list_product_devices":
            return {"devices": self.s.devices(pid)}
        if name == "use_command":
            return self.s.command(
                pid, did, {"action": args["id"], "input": args["input"]}, idem, provider
            )
        if name == "remember":
            with self.s.lock, self.s.db:
                self.s.db.execute(
                    "INSERT OR REPLACE INTO memories VALUES(?,?,?,?)",
                    (pid, did, args["key"], args["value"]),
                )
            return {"status": "stored"}
        if name == "search_memory":
            with self.s.lock:
                rows = self.s.db.execute(
                    "SELECT key,value FROM memories WHERE product_id=? AND device_id=?", (pid, did)
                ).fetchall()
            return {
                "memories": [
                    dict(r)
                    for r in rows
                    if args["query"].lower() in (r["key"] + " " + r["value"]).lower()
                ][:20]
            }
        if name == "search_knowledge":
            from device_agent.knowledge_rag import KnowledgeRAG

            return KnowledgeRAG(self.knowledge_root).search(
                args["query"], top_k=args.get("topK", 3)
            )
        tools = set(schemas) | {t["name"] for t in self.s.tools(pid)}
        skill = next((s for s in self.skills(tools) if s["name"] == args["name"]), None)
        if active_skills is not None and args["name"] not in active_skills:
            skill = None
        if not skill:
            raise ServiceError(
                "SKILL_UNAVAILABLE",
                "Skill unavailable; available: "
                + ", ".join(
                    s["name"]
                    for s in self.skills(tools)
                    if active_skills is None or s["name"] in active_skills
                ),
            )
        return skill
