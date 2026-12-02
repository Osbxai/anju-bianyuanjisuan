"""Accept bounded, recent visual summaries without storing frames or keypoints."""

import json
import math
import time



class CareTelemetry:
    def __init__(self, service):
        self.service = service
        with service.lock, service.db:
            service.db.execute("""CREATE TABLE IF NOT EXISTS device_events(
                id TEXT PRIMARY KEY,product_id TEXT,device_id TEXT,kind TEXT,
                occurred_at REAL,payload TEXT)""")

    def receive(self, raw):
        if len(raw) > 32768:
            return False
        data = json.loads(raw)
        if not isinstance(data, dict):
            return False
        vision = data.get("vision")
        stamp = data.get("observed_at")
        identity = data.get("event_id")
        if (
            data.get("input_source") != "local pose inference"
            or not isinstance(vision, dict)
            or not isinstance(identity, str)
            or not 0 < len(identity) <= 128
            or type(stamp) not in (int, float)
            or not math.isfinite(stamp)
            or not -2 <= time.time() - stamp <= 5
        ):
            return False
        posture = vision.get("posture")
        people = vision.get("person_count")
        if (
            posture not in ("upright", "horizontal", "unknown")
            or type(people) is not int
            or not 0 <= people <= 100
        ):
            return False
        summary = {
            "posture": posture,
            "personCount": people,
            "observedAt": stamp,
            "inputSource": "local pose inference",
            "quality": data.get("quality")
            if data.get("quality") in ("valid", "unknown")
            else "unknown",
        }
        with self.service.lock, self.service.db:
            current = self.service.inspect("edge-care", "home-monitor")["state"]
            if stamp <= current.get("observedAt", 0):
                return False
            inserted = self.service.db.execute(
                """INSERT OR IGNORE INTO device_events VALUES(
                ?,'edge-care','home-monitor','telemetry',?,?)""",
                (identity, stamp, json.dumps(summary)),
            ).rowcount
            if not inserted:
                return False
            current.update(summary)
            self.service.db.execute(
                """UPDATE devices SET state=? WHERE product_id='edge-care' AND id='home-monitor'""",
                (json.dumps(current),),
            )
        return True
