"""Durable MQTT workflow, feedback deadlines and one-level device recovery."""

import json
import time
from uuid import uuid4

from workflow_engine import make_plan, recovery_plan


class MqttWorkflow:
    def __init__(self, store, knowledge_path, response_timeout=20, command_timeout=10):
        self.store = store
        self.knowledge_path = knowledge_path
        self.response_timeout = response_timeout
        self.command_timeout = command_timeout
        store.db.executescript("""
        CREATE TABLE IF NOT EXISTS workflows(id TEXT PRIMARY KEY, room TEXT,
          observation TEXT, inference TEXT, deadline REAL, status TEXT);
        CREATE TABLE IF NOT EXISTS commands(id TEXT PRIMARY KEY, event_id TEXT,
          tool TEXT, deadline REAL, status TEXT, recovery INTEGER);
        """)

    def knowledge(self):
        return json.loads(self.knowledge_path.read_text(encoding="utf-8"))

    def dispatch(self, event, plan, nodes, now, recovery=False):
        db = self.store.db
        self.store.emit(
            "care/plans",
            {
                "event_id": event["event_id"],
                "branch": plan["branch"],
                "knowledge_id": plan.get("knowledge_id"),
                "knowledge_version": plan.get("version"),
                "explanation": plan.get("explanation", {}),
                "actions": plan["actions"],
                "planner": "local constrained policy engine",
                "recovery": recovery,
                "available_nodes": [
                    name
                    for name, node in nodes.items()
                    if node.get("online") and 0 <= now - node.get("seen_at", 0) < 15
                ],
            },
        )
        for action in plan["actions"]:
            candidates = [
                name
                for name, node in nodes.items()
                if node.get("online")
                and 0 <= now - node.get("seen_at", 0) < 15
                and action["tool"] in node.get("tools", [])
            ]
            if not candidates:
                self.store.emit(
                    "care/events",
                    {
                        "event_id": event["event_id"],
                        "transition": "device_unavailable",
                        "tool": action["tool"],
                    },
                )
                if not recovery:
                    self.recover(event["event_id"], action["tool"], nodes, now)
                continue
            command_id = uuid4().hex
            deadline = now + self.command_timeout
            db.execute(
                "INSERT INTO commands VALUES(?,?,?,?,?,?)",
                (command_id, event["event_id"], action["tool"], deadline, "pending", int(recovery)),
            )
            self.store.emit(
                f"care/commands/{sorted(candidates)[0]}",
                {
                    **action,
                    "command_id": command_id,
                    "expires_at": deadline,
                    "branch": plan["branch"],
                    "recovery": recovery,
                },
            )

    def recover(self, event_id, tool, nodes, now):
        kb = self.knowledge()
        if tool in kb["failure_policies"]:
            plan = recovery_plan({"status": "failed", "event_id": event_id, "tool": tool}, kb)
            self.dispatch({"event_id": event_id}, plan, nodes, now, recovery=True)

    def update(self, observation, inference, event, nodes, now=None):
        now = time.time() if now is None else now
        with self.store.db:
            # Keep the newest evidence for feedback-based reassessment.
            self.store.db.execute(
                "UPDATE workflows SET observation=?,inference=? WHERE room=? AND status=?",
                (
                    json.dumps(observation),
                    json.dumps(inference),
                    observation.get("room", "unconfigured"),
                    "waiting",
                ),
            )
            if event and event["transition"] == "resolved":
                self.store.db.execute(
                    "UPDATE workflows SET status=? WHERE id=?", ("resolved", event["event_id"])
                )
            if not event or event["transition"] not in (
                "opened",
                "observation_fault",
                "observation_restored",
            ):
                return
            kb = self.knowledge()
            plan = make_plan(event, inference, kb, "pending")
            if plan["branch"] == "await_response":
                self.store.db.execute(
                    "INSERT OR REPLACE INTO workflows VALUES(?,?,?,?,?,?)",
                    (
                        event["event_id"],
                        event["room"],
                        json.dumps(observation),
                        json.dumps(inference),
                        now + self.response_timeout,
                        "waiting",
                    ),
                )
                self.store.emit(
                    "care/events",
                    {
                        **event,
                        "transition": "await_response",
                        "deadline": now + self.response_timeout,
                        "feedback_topic": "care/feedback",
                    },
                )
            self.dispatch(event, plan, nodes, now)

    def feedback(self, data, nodes, now=None):
        now = time.time() if now is None else now
        if data.get("response") not in ("safe", "help"):
            raise ValueError("response must be safe or help")
        with self.store.db:
            row = self.store.db.execute(
                "SELECT observation,inference,deadline,status FROM workflows WHERE id=?",
                (data["event_id"],),
            ).fetchone()
            if not row or row[3] != "waiting" or now >= row[2]:
                raise ValueError("unknown, closed or expired incident")
            self.finish(data["event_id"], row, data["response"], nodes, now)

    def request_help(self, data, nodes, now=None):
        from device_agent.voice_help import is_explicit_help

        now = time.time() if now is None else now
        identity, timestamp = data.get("event_id"), data.get("observed_at")
        if (
            not isinstance(identity, str)
            or not 0 < len(identity) <= 256
            or type(timestamp) not in (int, float)
            or not -2 <= now - timestamp <= 5
            or not is_explicit_help(data.get("transcript"))
        ):
            raise ValueError("Invalid or expired explicit-help request")
        event = {
            "event_id": identity,
            "room": "voice-monitor",
            "input_source": "voice help listener",
            "transition": "opened",
        }
        inference = {"topic": "explicit_help", "level": "high", "transcript": data["transcript"]}
        with self.store.db:
            if self.store.db.execute("SELECT 1 FROM workflows WHERE id=?", (identity,)).fetchone():
                return False
            self.store.db.execute(
                "INSERT INTO workflows VALUES(?,?,?,?,?,?)",
                (
                    identity,
                    event["room"],
                    json.dumps(event),
                    json.dumps(inference),
                    now + self.response_timeout,
                    "waiting",
                ),
            )
            self.store.emit("care/events", {**event, "inference": inference})
            self.store.emit(
                "care/events",
                {
                    **event,
                    "transition": "await_response",
                    "deadline": now + self.response_timeout,
                    "feedback_topic": "care/feedback",
                },
            )
            self.dispatch(
                event,
                {
                    "branch": "voice_help_alert",
                    "actions": [
                        {"event_id": identity, "tool": tool}
                        for tool in ("start_alarm", "notify_caregiver")
                    ],
                },
                nodes,
                now,
            )
        return True

    def finish(self, event_id, row, response, nodes, now):
        observation, inference = json.loads(row[0]), json.loads(row[1])
        observation["event_id"] = event_id
        kb = self.knowledge()
        if inference["topic"] == "explicit_help":
            branch = (
                "acknowledged_followup"
                if response == "safe"
                else "explicit_help"
                if response == "help"
                else "escalate"
            )
            policy = "escalate" if response != "safe" else "acknowledged_followup"
            plan = {
                "branch": branch,
                "actions": [
                    {"event_id": event_id, "tool": tool} for tool in kb["action_policies"][policy]
                ],
            }
        elif response == "help":
            plan = {
                "branch": "explicit_help",
                "actions": [
                    {"event_id": event_id, "tool": tool}
                    for tool in kb["action_policies"]["escalate"]
                ],
            }
        else:
            # If current evidence is unavailable, use the fault protocol rather than guessing.
            plan = make_plan(observation, inference, kb, response)
        self.dispatch(observation, plan, nodes, now)
        self.store.db.execute(
            "UPDATE workflows SET status=? WHERE id=?", (plan["branch"], event_id)
        )
        self.store.emit(
            "care/events",
            {
                "event_id": event_id,
                "transition": plan["branch"],
                "response": response,
                "knowledge_version": kb["version"],
            },
        )

    def receipt(self, data, nodes, now=None):
        now = time.time() if now is None else now
        with self.store.db:
            row = self.store.db.execute(
                "SELECT event_id,tool,status,recovery FROM commands WHERE id=?",
                (data["command_id"],),
            ).fetchone()
            if not row or row[2] != "pending":
                return
            if data.get("event_id") != row[0] or data.get("tool") != row[1]:
                raise ValueError("receipt does not match command")
            self.store.db.execute(
                "UPDATE commands SET status=? WHERE id=?", (data["status"], data["command_id"])
            )
            if data["status"] != "ok" and not row[3]:
                self.recover(row[0], row[1], nodes, now)

    def tick(self, nodes, now=None):
        now = time.time() if now is None else now
        with self.store.db:
            for event_id, observation, inference, deadline, status in self.store.db.execute(
                "SELECT id,observation,inference,deadline,status FROM workflows WHERE status=? AND deadline<=?",
                ("waiting", now),
            ).fetchall():
                self.finish(
                    event_id, (observation, inference, deadline, status), "none", nodes, now
                )
            for command_id, event_id, tool, recovery in self.store.db.execute(
                "SELECT id,event_id,tool,recovery FROM commands WHERE status=? AND deadline<=?",
                ("pending", now),
            ).fetchall():
                self.store.db.execute(
                    "UPDATE commands SET status=? WHERE id=?", ("timeout", command_id)
                )
                self.store.emit(
                    "care/events",
                    {"event_id": event_id, "transition": "command_timeout", "tool": tool},
                )
                if not recovery:
                    self.recover(event_id, tool, nodes, now)
