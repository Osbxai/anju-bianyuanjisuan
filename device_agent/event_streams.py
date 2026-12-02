"""Transactional, bounded event journal for authenticated console SSE subscribers."""

import json
import threading

from device_agent.device_service import ServiceError


class EventStreams:
    channels = {"device", "agent", "timer"}

    def __init__(self, service):
        self.service = service
        self.closed = threading.Event()
        with service.lock, service.db:
            service.db.executescript("""
                CREATE TABLE IF NOT EXISTS broadcast_events(
                    id INTEGER PRIMARY KEY AUTOINCREMENT, channel TEXT NOT NULL,
                    product_id TEXT, device_id TEXT, body TEXT NOT NULL,
                    created REAL NOT NULL DEFAULT (unixepoch()));
                CREATE INDEX IF NOT EXISTS broadcast_channel ON broadcast_events(channel,id);
                CREATE TRIGGER IF NOT EXISTS broadcast_capacity AFTER INSERT ON broadcast_events BEGIN
                    DELETE FROM broadcast_events WHERE id<=NEW.id-10000;
                END;
                CREATE TRIGGER IF NOT EXISTS broadcast_device AFTER INSERT ON device_events BEGIN
                    INSERT INTO broadcast_events(channel,product_id,device_id,body)
                    VALUES('device',NEW.product_id,NEW.device_id,json_object(
                        'type','device_event','id',NEW.id,'productId',NEW.product_id,
                        'deviceId',NEW.device_id,'kind',NEW.kind,'occurredAt',NEW.occurred_at,
                        'payload',json(NEW.payload)));
                END;
                CREATE TRIGGER IF NOT EXISTS broadcast_agent AFTER INSERT ON chat_events BEGIN
                    INSERT INTO broadcast_events(channel,product_id,device_id,body)
                    SELECT 'agent',product_id,device_id,json_object(
                        'type','agent_reply','runId',NEW.run_id,'productId',product_id,
                        'deviceId',device_id,'event',json(NEW.body))
                    FROM chat_run_scopes WHERE run_id=NEW.run_id;
                END;
                CREATE TRIGGER IF NOT EXISTS broadcast_timer_start AFTER INSERT ON agent_timer_runs BEGIN
                    INSERT INTO broadcast_events(channel,product_id,device_id,body)
                    SELECT 'timer',json_extract(definition,'$.productId'),
                        json_extract(definition,'$.deviceId'),json_object(
                        'type','timer_run','runId',NEW.id,'timerId',NEW.timer_id,
                        'status',NEW.status,'due',NEW.due)
                    FROM agent_timers WHERE id=NEW.timer_id;
                END;
                CREATE TRIGGER IF NOT EXISTS broadcast_timer_update AFTER UPDATE OF status ON agent_timer_runs
                WHEN OLD.status != NEW.status BEGIN
                    INSERT INTO broadcast_events(channel,product_id,device_id,body)
                    SELECT 'timer',json_extract(definition,'$.productId'),
                        json_extract(definition,'$.deviceId'),json_object(
                        'type','timer_run','runId',NEW.id,'timerId',NEW.timer_id,
                        'status',NEW.status,'due',NEW.due,'result',json(NEW.result))
                    FROM agent_timers WHERE id=NEW.timer_id;
                END;
                CREATE TRIGGER IF NOT EXISTS broadcast_product_deleted AFTER DELETE ON products BEGIN
                    DELETE FROM broadcast_events WHERE product_id=OLD.id;
                    DELETE FROM chat_run_scopes WHERE product_id=OLD.id;
                END;
                CREATE TRIGGER IF NOT EXISTS broadcast_device_deleted AFTER DELETE ON devices BEGIN
                    DELETE FROM broadcast_events WHERE product_id=OLD.product_id AND device_id=OLD.id;
                    DELETE FROM chat_run_scopes WHERE product_id=OLD.product_id AND device_id=OLD.id;
                END;
            """)
        self.cleanup()

    def read(self, channel, after=0, product=None, device=None):
        if channel not in self.channels or type(after) is not int or after < 0:
            raise ServiceError("INVALID_CURSOR", "Expected a nonnegative event cursor")
        if device and not product:
            raise ServiceError("INVALID_DEVICE_SCOPE", "productId is required with deviceId")
        if product:
            self.service.product(product)
        if device:
            self.service.inspect(product, device)
        clauses, values = ["channel=?", "id>?", "created>=unixepoch()-86400"], [channel, after]
        for column, value in (("product_id", product), ("device_id", device)):
            if value:
                clauses.append(column + "=?")
                values.append(value)
        with self.service.lock:
            rows = self.service.db.execute(
                "SELECT id,body FROM broadcast_events WHERE "
                + " AND ".join(clauses)
                + " ORDER BY id LIMIT 100",
                values,
            ).fetchall()
        return [(row[0], json.loads(row[1])) for row in rows]

    def cleanup(self):
        """A replay window, not a replacement for the domain execution records."""
        with self.service.lock, self.service.db:
            self.service.db.execute("""DELETE FROM broadcast_events WHERE created<unixepoch()-86400
                OR id<=(SELECT COALESCE(MAX(id),0)-10000 FROM broadcast_events)""")
