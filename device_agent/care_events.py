"""Persist camera incident transitions before running device workflows."""

import json

from device_agent.device_service import ServiceError


class CareEvents:
    product = "edge-care"
    device = "home-monitor"

    def __init__(self, service, automation):
        self.service = service
        self.automation = automation
        with service.lock, service.db:
            service.db.execute("""CREATE TABLE IF NOT EXISTS care_inbox(
                id TEXT PRIMARY KEY, event TEXT NOT NULL, processed INTEGER DEFAULT 0)""")
        try:
            service.create_product(
                {
                    "id": self.product,
                    "deviceSpec": {
                        "name": "居家照护",
                        "description": "接收本地姿态推理事件",
                        "commands": {},
                        "properties": {},
                        "events": {},
                    },
                }
            )
        except ServiceError as exc:
            if exc.code != "ALREADY_EXISTS":
                raise
        service.register(self.product, {"id": self.device})
        if not any(rule["id"] == "care-incident-review" for rule in automation.rules()):
            automation.save(
                {
                    "id": "care-incident-review",
                    "name": "居家风险事件自动复核",
                    "enabled": True,
                    "productId": self.product,
                    "trigger": {
                        "kind": "device_event",
                        "eventName": "opened",
                        "deviceId": self.device,
                    },
                    "actions": [
                        {
                            "type": "agent_review",
                            "instruction": "先调用 search_knowledge 检索照护知识库规则，再结合事件证据与照护技能生成简短复核记录，注明数据来源、引用规则编号、可判断的风险和需要人工确认的事项。",
                        }
                    ],
                }
            )

    def receive(self, payload):
        data = json.loads(payload)
        if not isinstance(data, dict):
            return
        fields = ("event_id", "observation_id", "transition")
        if not all(isinstance(data.get(k), str) and data[k] for k in fields):
            return
        identity = json.dumps([data[k] for k in fields])
        event = {
            "id": identity,
            "productId": self.product,
            "deviceId": self.device,
            "kind": "device_event",
            "eventName": data["transition"],
            "payload": {
                "input_source": data.get("input_source"),
                "topic": (data.get("inference") or {}).get("topic")
                if isinstance(data.get("inference"), dict)
                else None,
            },
        }
        with self.service.lock, self.service.db:
            self.service.db.execute(
                "INSERT OR IGNORE INTO care_inbox(id,event) VALUES(?,?)",
                (identity, json.dumps(event)),
            )

    def process_one(self):
        with self.service.lock:
            row = self.service.db.execute(
                "SELECT id,event FROM care_inbox WHERE processed=0 ORDER BY rowid LIMIT 1"
            ).fetchone()
        if row is None:
            return False
        self.automation.ingest(json.loads(row["event"]))
        with self.service.lock, self.service.db:
            self.service.db.execute("UPDATE care_inbox SET processed=1 WHERE id=?", (row["id"],))
        return True
