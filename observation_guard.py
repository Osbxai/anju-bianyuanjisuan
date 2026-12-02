"""Persistent freshness gate and missing-input watchdog for MQTT observations.
Wall-clock timestamps require synchronized clocks; thresholds are demo parameters.
"""

import math
import time
from uuid import uuid4


class ObservationGuard:
    def __init__(self, store, max_age=5, silence_timeout=5, future_tolerance=2):
        self.store = store
        self.max_age = max_age
        self.silence_timeout = silence_timeout
        self.future_tolerance = future_tolerance
        store.db.execute("""CREATE TABLE IF NOT EXISTS streams(
            room TEXT PRIMARY KEY, last_observed REAL, last_received REAL,
            observation_id TEXT, faulted INTEGER NOT NULL DEFAULT 0)""")
        store.db.commit()

    def accept(self, observation, now=None):
        now = time.time() if now is None else now
        room, event_id = observation.get("room"), observation.get("event_id")
        if not isinstance(room, str) or not room.strip() or len(room) > 128:
            raise ValueError("observation room is required (1..128 characters)")
        if not isinstance(event_id, str) or not event_id or len(event_id) > 256:
            raise ValueError("observation event_id is required (1..256 characters)")
        timestamp = observation.get("observed_at")
        reason = None
        if (
            isinstance(timestamp, bool)
            or not isinstance(timestamp, (float, int))
            or not math.isfinite(timestamp)
        ):
            reason = "missing_or_invalid_timestamp"
        elif now - timestamp > self.max_age:
            reason = "stale_observation"
        elif timestamp - now > self.future_tolerance:
            reason = "future_timestamp"
        with self.store.db:
            row = self.store.db.execute(
                "SELECT last_observed,observation_id FROM streams WHERE room=?", (room,)
            ).fetchone()
            if not reason and row and (event_id == row[1] or timestamp <= row[0]):
                reason = "duplicate_or_out_of_order"
            if reason:
                # Metadata only: archive can never trigger a current incident/action.
                self.store.emit(
                    "care/history",
                    {
                        "observation_id": event_id,
                        "room": room,
                        "observed_at": timestamp
                        if isinstance(timestamp, (int, float)) and math.isfinite(timestamp)
                        else None,
                        "reason": reason,
                        "current_action_allowed": False,
                    },
                )
                return False
            self.store.db.execute(
                "INSERT OR REPLACE INTO streams VALUES(?,?,?,?,0)", (room, timestamp, now, event_id)
            )
        return True

    def expired(self, now=None):
        now = time.time() if now is None else now
        faults = []
        with self.store.db:
            for (room,) in self.store.db.execute(
                "SELECT room FROM streams WHERE faulted=0 AND last_received<=?",
                (now - self.silence_timeout,),
            ).fetchall():
                self.store.db.execute("UPDATE streams SET faulted=1 WHERE room=?", (room,))
                faults.append(
                    {
                        "event_id": f"watchdog-{uuid4().hex}",
                        "room": room,
                        "observed_at": now,
                        "quality": "input_silence",
                        "input_source": "edge watchdog",
                    }
                )
        return faults
