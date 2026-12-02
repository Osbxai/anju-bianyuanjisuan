"""Retained MQTT discovery cards for published device products."""

import json
import threading
from uuid import uuid4

from device_agent.device_service import ServiceError


class AgentDirectory:
    prefix = "a2a/cards/"

    def __init__(self, service, client):
        self.service = service
        self.client = client
        self.lock = threading.Lock()
        self.cards = {}
        with service.lock, service.db:
            service.db.execute("""CREATE TABLE IF NOT EXISTS published_agents(
                product_id TEXT PRIMARY KEY REFERENCES products(id), agent_id TEXT UNIQUE NOT NULL)""")

    def publish(self, pid):
        spec = self.service.product(pid)
        with self.service.lock, self.service.db:
            self.service.db.execute(
                "INSERT OR IGNORE INTO published_agents VALUES(?,?)", (pid, uuid4().hex)
            )
            agent_id = self.service.db.execute(
                "SELECT agent_id FROM published_agents WHERE product_id=?", (pid,)
            ).fetchone()[0]
        card = {
            "agentId": agent_id,
            "productId": pid,
            "name": spec["name"],
            "commands": sorted(spec["commands"]),
        }
        payload = json.dumps(card, ensure_ascii=False).encode()
        if len(payload) > 16384:
            raise ServiceError("CARD_TOO_LARGE", "Card exceeds 16 KiB", 422)
        info = self.client.publish(self.prefix + agent_id, payload, qos=1, retain=True)
        if info.rc:
            raise ServiceError("MQTT_UNAVAILABLE", "Card queued for reconnect", 503)
        return card

    def reconnect(self):
        self.client.subscribe(self.prefix + "+", qos=1)
        with self.service.lock:
            products = [
                r[0] for r in self.service.db.execute("SELECT product_id FROM published_agents")
            ]
        for pid in products:
            try:
                self.publish(pid)
            except ServiceError:
                continue

    def receive(self, topic, payload):
        agent_id = self.service.identifier(topic[len(self.prefix) :])
        if len(payload) > 16384:
            raise ValueError("Card too large")
        with self.lock:
            if not payload:
                self.cards.pop(agent_id, None)
                return
            data = json.loads(payload)
            if not isinstance(data, dict) or data.get("agentId") != agent_id:
                raise ValueError("Invalid card")
            self.service.identifier(data.get("productId"))
            if not isinstance(data.get("name"), str) or not isinstance(data.get("commands"), list):
                raise ValueError("Invalid card fields")
            if not all(isinstance(name, str) for name in data["commands"]):
                raise ValueError("Invalid command name")
            if agent_id not in self.cards and len(self.cards) >= 1024:
                return
            self.cards[agent_id] = {
                key: data[key] for key in ("agentId", "productId", "name", "commands")
            }

    def snapshot(self):
        with self.lock:
            return [self.cards[key] for key in sorted(self.cards)]
