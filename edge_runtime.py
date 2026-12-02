"""Durable event lifecycle and MQTT outbox. No network/vision dependencies."""

import json
import sqlite3
import time
from uuid import uuid4


class EdgeRuntime:
    def __init__(self, path, confirm_seconds=1.0, clear_seconds=2.0, max_gap_seconds=3.0):
        self.db = sqlite3.connect(path)
        self.confirm_seconds, self.clear_seconds = confirm_seconds, clear_seconds
        self.max_gap_seconds = max_gap_seconds
        self.db.executescript("""
        CREATE TABLE IF NOT EXISTS events(room TEXT PRIMARY KEY, id TEXT, state TEXT,
          since REAL, clear_since REAL, last_seen REAL);
        CREATE TABLE IF NOT EXISTS outbox(id TEXT PRIMARY KEY, topic TEXT, payload TEXT);
        CREATE TABLE IF NOT EXISTS seen(id TEXT PRIMARY KEY);
        CREATE TABLE IF NOT EXISTS receipts(id TEXT PRIMARY KEY, payload TEXT);
        """)

    def emit(self, topic, payload):
        message_id = uuid4().hex
        payload = {**payload, "message_id": message_id, "created_at": time.time()}
        self.db.execute(
            "INSERT INTO outbox VALUES(?,?,?)",
            (message_id, topic, json.dumps(payload, ensure_ascii=False)),
        )
        return message_id

    def observe(self, observation, inference, now=None):
        now = time.time() if now is None else now
        room = observation.get("room", "unconfigured")
        source_id = observation["event_id"]
        with self.db:
            if self.db.execute("SELECT 1 FROM seen WHERE id=?", (source_id,)).fetchone():
                return None
            self.db.execute("INSERT INTO seen VALUES(?)", (source_id,))
            row = self.db.execute(
                "SELECT id,state,since,clear_since,last_seen FROM events WHERE room=?", (room,)
            ).fetchone()
            incident, state, since, clear_since, last_seen = row or (
                uuid4().hex,
                "normal",
                now,
                None,
                now,
            )
            # Confirmation/clearance requires consecutive timely evidence.
            if now - last_seen > self.max_gap_seconds or now < last_seen:
                clear_since = None
                if state == "candidate":
                    since = now
            topic = inference["topic"]
            abnormal = topic in ("fall", "smoke", "inactivity")
            transition = None
            if topic == "observation_fault":
                # Keep the incident identity and whether an active incident preceded the fault.
                if state not in ("fault", "active_fault"):
                    transition = "observation_fault"
                state = "active_fault" if state in ("active", "active_fault") else "fault"
                clear_since = None
            elif abnormal:
                clear_since = None
                if state == "active_fault":
                    state, transition = "active", "observation_restored"
                elif state not in ("candidate", "active"):
                    incident, since, state = uuid4().hex, now, "candidate"
                if state == "candidate" and (
                    topic == "smoke" or now - since >= self.confirm_seconds
                ):
                    state, transition = "active", "opened"
            elif topic == "normal":
                if state in ("active", "active_fault", "fault"):
                    clear_since = now if clear_since is None else clear_since
                    if now - clear_since >= self.clear_seconds:
                        state, transition = "normal", "resolved"
                else:
                    state, clear_since = "normal", None
            self.db.execute(
                "INSERT OR REPLACE INTO events VALUES(?,?,?,?,?,?)",
                (room, incident, state, since, clear_since, now),
            )
            if transition:
                result = {
                    "event_id": incident,
                    "room": room,
                    "transition": transition,
                    "inference": inference,
                    "input_source": observation.get("input_source"),
                    "observation_id": source_id,
                }
                self.emit("care/events", result)
                return result
        return None

    def pending(self):
        return self.db.execute("SELECT id,topic,payload FROM outbox ORDER BY rowid").fetchall()

    def acknowledge(self, message_id):
        with self.db:
            self.db.execute("DELETE FROM outbox WHERE id=?", (message_id,))

    def close(self):
        self.db.close()
