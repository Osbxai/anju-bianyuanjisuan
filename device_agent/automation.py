"""Persistent linear workflows with exact trigger matching and step audit."""

import json
import math
import time
from uuid import uuid4

from device_agent import flow
from device_agent.device_service import ServiceError


def read_path(data, path):
    for part in path.split("."):
        if not isinstance(data, dict):
            return None
        data = data.get(part)
    return data


def condition(event, c):
    v = read_path(event, c["path"])
    expected = c.get("value")
    op = c["op"]
    if op == "exists":
        return v is not None
    if op == "eq":
        return type(v) == type(expected) and v == expected
    if op == "neq":
        return type(v) == type(expected) and v != expected
    if op == "contains":
        if isinstance(v, str) and isinstance(expected, str):
            return expected in v
        if isinstance(v, list):
            return any(type(item) is type(expected) and item == expected for item in v)
        return False
    if type(v) not in (int, float) or type(expected) not in (int, float):
        return False
    return {"gt": v > expected, "gte": v >= expected, "lt": v < expected, "lte": v <= expected}.get(
        op, False
    )


class Automation:
    def __init__(self, service, execute, agent=None):
        from device_agent.webhooks import Webhooks

        self.webhooks = Webhooks(service)
        self.agent = agent
        self.s, self.execute = service, execute
        with service.lock, service.db:
            service.db.executescript("""CREATE TABLE IF NOT EXISTS workflows(id TEXT PRIMARY KEY,definition TEXT);
            CREATE TABLE IF NOT EXISTS workflow_runs(id TEXT PRIMARY KEY,workflow_id TEXT,event_id TEXT,status TEXT,definition TEXT,UNIQUE(workflow_id,event_id));
            CREATE TABLE IF NOT EXISTS workflow_trigger_limits(workflow_id TEXT,product_id TEXT,device_id TEXT,last_trigger REAL,PRIMARY KEY(workflow_id,product_id,device_id));
            CREATE TABLE IF NOT EXISTS workflow_run_steps(run_id TEXT,step INTEGER,status TEXT,result TEXT,PRIMARY KEY(run_id,step));""")
            service.db.execute("UPDATE workflow_runs SET status='failed' WHERE status='running'")

    def save(self, data, persist=True):
        if not isinstance(data, dict):
            raise ServiceError("INVALID_WORKFLOW", "Workflow object required")
        self.s.identifier(data.get("id"))
        if not isinstance(data.get("name"), str) or type(data.get("enabled")) is not bool:
            raise ServiceError("INVALID_WORKFLOW", "Name/enabled required")
        interval = data.get("minTriggerIntervalSeconds", 10)
        if type(interval) not in (int, float) or not math.isfinite(interval) or interval < 0:
            raise ServiceError("INVALID_WORKFLOW", "minTriggerIntervalSeconds must be finite and nonnegative")
        trigger = data.get("trigger", {})
        if not isinstance(trigger, dict):
            raise ServiceError("INVALID_TRIGGER", "Trigger object required")
        if trigger.get("kind") not in (
            "telemetry",
            "device_event",
            "status",
            "command_response",
            "validation_error",
        ):
            raise ServiceError("INVALID_TRIGGER", "Unknown trigger kind")
        if trigger["kind"] != "device_event" and any(
            k in trigger for k in ("eventName", "eventType")
        ):
            raise ServiceError("INVALID_TRIGGER", "Event fields require device_event")
        if "flow" in data:
            if data.get("actions"):
                raise ServiceError("INVALID_FLOW", "Choose flow or linear actions")
            actions = flow.validate(data["flow"])
        else:
            actions = data.get("actions")
            if not isinstance(actions, list) or not 1 <= len(actions) <= 50:
                raise ServiceError("INVALID_ACTIONS", "1..50 actions required")
        for action in actions:
            if not isinstance(action, dict):
                raise ServiceError("INVALID_ACTION", "Action object required")
            if action.get("type") not in (
                "use_command",
                "use_device_job",
                "log_event",
                "agent_review",
                "webhook",
                "send_im_message",
                "mqtt_publish",
                "update_device_state",
            ):
                raise ServiceError("UNSUPPORTED_ACTION", "Unsupported action type")
            if action["type"] == "mqtt_publish" and (
                not isinstance(action.get("topic"), str)
                or any(value in action["topic"] for value in ("+", "#", "\0"))
                or not action["topic"]
            ):
                raise ServiceError("INVALID_ACTION", "Concrete MQTT topic required")
            if action["type"] == "update_device_state" and not isinstance(
                action.get("state"), dict
            ):
                raise ServiceError("INVALID_ACTION", "State object required")
            if action["type"] == "send_im_message" and (
                action.get("channel") != "dingtalk" or not isinstance(action.get("message"), str)
            ):
                raise ServiceError("INVALID_ACTION", "DingTalk message required")
            if action["type"] == "agent_review" and set(action) - {"type", "instruction"}:
                raise ServiceError(
                    "INVALID_ACTION", "Use a graph agent node to configure permissions"
                )
            if action["type"] == "agent_review" and not isinstance(action.get("instruction"), str):
                raise ServiceError("INVALID_ACTION", "Review instruction required")
            if action["type"] == "use_device_job" and (
                not isinstance(action.get("jobId"), str)
                or set(action) - {"type", "jobId", "input", "productId", "deviceId"}
                or action.get("input", {}) != {}
            ):
                raise ServiceError("INVALID_ACTION", "Declared jobId and empty input required")
            if action["type"] == "use_command" and not isinstance(action.get("id"), str):
                raise ServiceError("INVALID_ACTION", "Command id required")
        if not isinstance(data.get("conditions", []), list):
            raise ServiceError("INVALID_CONDITION", "Conditions array required")
        for c in data.get("conditions", []):
            if not isinstance(c, dict):
                raise ServiceError("INVALID_CONDITION", "Condition object required")
            if c.get("op") not in (
                "exists",
                "eq",
                "neq",
                "gt",
                "gte",
                "lt",
                "lte",
                "contains",
            ) or not isinstance(c.get("path"), str):
                raise ServiceError("INVALID_CONDITION", "Invalid condition")
        with self.s.lock, self.s.db:
            for action in actions:
                if (
                    action["type"] == "webhook"
                    and action.get("endpointId") not in self.webhooks.endpoints()
                ):
                    raise ServiceError("UNKNOWN_ENDPOINT", "Webhook endpoint must exist")
            if persist:
                self.s.db.execute(
                    "INSERT OR REPLACE INTO workflows VALUES(?,?)", (data["id"], json.dumps(data))
                )
        return data

    def rules(self):
        with self.s.lock:
            return [json.loads(r[0]) for r in self.s.db.execute("SELECT definition FROM workflows")]

    def ingest(self, event):
        if not isinstance(event.get("id"), str):
            raise ServiceError("INVALID_EVENT", "Unique event id required")
        # Actions never recursively feed their own output back into this method.
        if event.get("source") == "workflow":
            return []
        result = []
        for rule in self.rules():
            if not rule["enabled"]:
                continue
            trigger = rule["trigger"]
            if any(event.get(k) != v for k, v in trigger.items()):
                continue
            if rule.get("productId") and rule["productId"] != event.get("productId"):
                continue
            if not all(condition(event, c) for c in rule.get("conditions", [])):
                continue
            rid = uuid4().hex
            with self.s.lock, self.s.db:
                old = self.s.db.execute(
                    "SELECT id FROM workflow_runs WHERE workflow_id=? AND event_id=?",
                    (rule["id"], event["id"]),
                ).fetchone()
                if old:
                    result.append(self.run(old[0]))
                    continue
                scope = (rule["id"], event.get("productId") or "", event.get("deviceId") or "")
                now = time.time()
                last = self.s.db.execute(
                    "SELECT last_trigger FROM workflow_trigger_limits WHERE workflow_id=? AND product_id=? AND device_id=?",
                    scope,
                ).fetchone()
                if last and now - last[0] < rule.get("minTriggerIntervalSeconds", 10):
                    continue
                self.s.db.execute(
                    "INSERT OR REPLACE INTO workflow_trigger_limits VALUES(?,?,?,?)",
                    (*scope, now),
                )
                self.s.db.execute(
                    "INSERT INTO workflow_runs VALUES(?,?,?,?,?)",
                    (rid, rule["id"], event["id"], "running", json.dumps(rule)),
                )
            failed = False
            if "flow" in rule:
                actions = flow.steps(
                    rule["flow"],
                    event,
                    condition,
                    getattr(self.agent, "decision_model", getattr(self.agent, "model", None)),
                )
            else:
                actions = ((action, {}) for action in rule["actions"])
            for index, (action, evidence) in enumerate(actions):
                started = time.monotonic()
                try:
                    if action["type"] == "log_event":
                        receipt = {
                            "message": flow.render_template(action.get("message", ""), event),
                            "source": "workflow",
                        }
                    elif action["type"] == "use_device_job":
                        if self.agent is None:
                            raise ServiceError(
                                "PROVIDER_NOT_CONFIGURED", "Device job service unavailable", 503
                            )
                        receipt = self.agent.capabilities.jobs.request(
                            action.get("productId", event.get("productId")),
                            action.get("deviceId", event.get("deviceId")),
                            {"jobId": action["jobId"], "input": action.get("input", {})},
                            f"{rid}:{index}",
                        )
                        receipt["meaning"] = "Approval requested; no device command has run"
                    elif action["type"] == "update_device_state":
                        receipt = self.s.update_device(
                            action.get("productId", event.get("productId")),
                            action.get("deviceId", event.get("deviceId")),
                            {"desiredState": action["state"]},
                        )
                    elif action["type"] == "mqtt_publish":
                        transport = getattr(self, "mqtt_client", None)
                        if transport is None or not transport.is_connected():
                            raise ServiceError(
                                "MQTT_UNAVAILABLE", "MQTT transport not connected", 503
                            )
                        publication = transport.publish(
                            flow.render_template(action["topic"], event),
                            json.dumps(action.get("payload", {})),
                            qos=1,
                            retain=False,
                        )
                        publication.wait_for_publish(timeout=5)
                        if not publication.is_published():
                            raise ServiceError("MQTT_TIMEOUT", "Publish not acknowledged", 504)
                        receipt = {"published": True, "topic": action["topic"]}
                    elif action["type"] == "send_im_message":
                        from device_agent.dingtalk import notify

                        receipt = notify(flow.render_template(action["message"], event))
                    elif action["type"] == "webhook":
                        receipt = self.webhooks.deliver(
                            action["endpointId"], action.get("body", event), f"{rid}:{index}"
                        )
                    elif action["type"] == "agent_review":
                        if self.agent is None:
                            raise ServiceError("MODEL_NOT_CONFIGURED", "Review agent unavailable")
                        prompt = (
                            flow.render_template(action["instruction"], event)
                            + "\n事件数据\n"
                            + json.dumps(event, ensure_ascii=False)
                        )
                        tools = set(
                            action.get("allowedTools", ["inspect_device", "search_knowledge"])
                        )
                        skills = set(action.get("allowedSkills", ["care-review"]))
                        if skills:
                            tools.add("use_skill")
                        trace = list(
                            self.agent.turn(
                                event["productId"],
                                event["deviceId"],
                                prompt,
                                session_id=f"workflow:{rid}:{index}",
                                allowed_tools=tools,
                                allowed_skills=skills,
                            )
                        )
                        receipt = {
                            "runId": trace[-1]["runId"],
                            "review": trace[-1]["content"],
                            "receipts": [
                                item["result"] for item in trace if item["type"] == "tool_result"
                            ],
                            "tools": [
                                item["name"] for item in trace if item["type"] == "tool_result"
                            ],
                        }
                    else:
                        receipt = self.s.command(
                            action.get("productId", event.get("productId")),
                            action.get("deviceId", event.get("deviceId")),
                            {"action": action["id"], "input": action.get("input", {})},
                            f"{rid}:{index}",
                            self.execute,
                        )
                        if receipt["status"] != "succeeded":
                            raise ServiceError("COMMAND_FAILED", "Device command failed")
                    status = "completed"
                except Exception as exc:
                    status = "failed"
                    receipt = {"code": getattr(exc, "code", "STEP_FAILED")}
                    failed = True
                receipt.update(evidence)
                receipt.update(
                    ok=status == "completed", durationMs=round((time.monotonic() - started) * 1000)
                )
                with self.s.lock, self.s.db:
                    self.s.db.execute(
                        "INSERT INTO workflow_run_steps VALUES(?,?,?,?)",
                        (rid, index, status, json.dumps(receipt)),
                    )
                if failed:
                    break
            with self.s.lock, self.s.db:
                self.s.db.execute(
                    "UPDATE workflow_runs SET status=? WHERE id=?",
                    ("partial_failed" if failed else "completed", rid),
                )
            result.append(self.run(rid))
        return result

    def run(self, rid):
        with self.s.lock:
            row = self.s.db.execute("SELECT * FROM workflow_runs WHERE id=?", (rid,)).fetchone()
            if not row:
                raise ServiceError("NOT_FOUND", "Run not found", 404)
            return {
                "id": rid,
                "workflowId": row["workflow_id"],
                "eventId": row["event_id"],
                "status": row["status"],
                "steps": [
                    {"step": r["step"], "status": r["status"], "result": json.loads(r["result"])}
                    for r in self.s.db.execute(
                        "SELECT * FROM workflow_run_steps WHERE run_id=? ORDER BY step", (rid,)
                    )
                ],
            }

    def runs(self, workflow_id=None):
        query = "SELECT id FROM workflow_runs"
        params = ()
        if workflow_id is not None:
            query += " WHERE workflow_id=?"
            params = (workflow_id,)
        with self.s.lock:
            ids = [
                r[0] for r in self.s.db.execute(query + " ORDER BY rowid DESC LIMIT 100", params)
            ]
        return [self.run(rid) for rid in ids]

    def get(self, identity):
        with self.s.lock:
            row = self.s.db.execute(
                "SELECT definition FROM workflows WHERE id=?", (identity,)
            ).fetchone()
        if row is None:
            raise ServiceError("NOT_FOUND", "Workflow not found", 404)
        return json.loads(row[0])

    def enable(self, identity, enabled):
        if type(enabled) is not bool:
            raise ServiceError("INVALID_WORKFLOW", "enabled must be boolean")
        definition = self.get(identity)
        definition["enabled"] = enabled
        return self.save(definition)

    def delete(self, identity):
        with self.s.lock, self.s.db:
            self.get(identity)
            if self.s.db.execute(
                "SELECT 1 FROM workflow_runs WHERE workflow_id=? AND status='running'", (identity,)
            ).fetchone():
                raise ServiceError("WORKFLOW_BUSY", "Wait for the active run", 409)
            self.s.db.execute("DELETE FROM workflows WHERE id=?", (identity,))
            self.s.db.execute("DELETE FROM workflow_trigger_limits WHERE workflow_id=?", (identity,))
        return {"deleted": identity, "historyRetained": True}
