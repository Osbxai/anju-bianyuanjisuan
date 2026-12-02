"""DeviceSpec-backed product/device store and auditable command lifecycle."""

import hashlib
import json
import re
import sqlite3
import threading
import time
from collections import defaultdict
from contextlib import contextmanager
from copy import deepcopy
from pathlib import Path
from uuid import uuid4

from device_agent.device_contract import matches, tool_schemas, validate_spec


class ServiceError(ValueError):
    def __init__(self, code, message, status=400):
        self.code, self.status = code, status
        super().__init__(message)


class DeviceService:
    def __init__(self, path):
        self.path = str(path)
        self.lock = threading.RLock()
        self.pinned = threading.local()
        self.command_locks = defaultdict(threading.RLock)
        self.db = sqlite3.connect(path, check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        self.db.executescript("""PRAGMA journal_mode=WAL; PRAGMA foreign_keys=ON; PRAGMA busy_timeout=5000; PRAGMA synchronous=NORMAL;
        CREATE TABLE IF NOT EXISTS products(id TEXT PRIMARY KEY, spec TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS product_versions(product_id TEXT REFERENCES products(id),version INTEGER,spec TEXT,created REAL,PRIMARY KEY(product_id,version));
        CREATE TABLE IF NOT EXISTS device_tags(product_id TEXT REFERENCES products(id),device_id TEXT,tag TEXT,PRIMARY KEY(product_id,device_id,tag));
        CREATE TABLE IF NOT EXISTS product_policies(product_id TEXT PRIMARY KEY REFERENCES products(id),policy TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS devices(product_id TEXT REFERENCES products(id), id TEXT,
          state TEXT NOT NULL, PRIMARY KEY(product_id,id));
        CREATE TABLE IF NOT EXISTS device_connections(product_id TEXT,device_id TEXT,last_seen REAL,
          status TEXT CHECK(status IN ('online','offline','error')),PRIMARY KEY(product_id,device_id));
        CREATE TABLE IF NOT EXISTS device_commands(request_id TEXT PRIMARY KEY, product_id TEXT,
          device_id TEXT, action TEXT, input TEXT, status TEXT, result TEXT, created REAL,
          idem TEXT, digest TEXT, UNIQUE(product_id,device_id,idem));
        """)
        with self.db:
            self.db.execute(
                "CREATE TABLE IF NOT EXISTS device_command_states(request_id TEXT,state TEXT,at REAL,PRIMARY KEY(request_id,state))"
            )
            self.db.execute(
                "CREATE TABLE IF NOT EXISTS __device_agent_schema(version INTEGER PRIMARY KEY,applied_at REAL NOT NULL)"
            )
            self.db.execute(
                "INSERT OR IGNORE INTO __device_agent_schema VALUES(1,?)", (time.time(),)
            )
            self.db.execute("""CREATE TABLE IF NOT EXISTS device_events(
                id TEXT PRIMARY KEY,product_id TEXT,device_id TEXT,kind TEXT,
                occurred_at REAL,payload TEXT)""")
            self.db.execute(
                "CREATE INDEX IF NOT EXISTS device_events_scope ON device_events(product_id,device_id,occurred_at,id)"
            )
            self.db.execute(
                "CREATE INDEX IF NOT EXISTS device_events_retention ON device_events(occurred_at)"
            )
            self.db.execute(
                "INSERT OR IGNORE INTO device_command_states SELECT request_id,'failed',? FROM device_commands WHERE status IN ('pending','queued','published')",
                (time.time(),),
            )
            self.db.execute(
                "INSERT OR IGNORE INTO __device_agent_schema VALUES(2,?)", (time.time(),)
            )
            self.db.execute(
                "INSERT OR IGNORE INTO __device_agent_schema VALUES(3,?)", (time.time(),)
            )
            self.db.execute(
                "UPDATE device_commands SET status='failed', result=? WHERE status IN ('pending','queued','published')",
                (json.dumps({"code": "PROCESS_RESTARTED"}),),
            )

    def identifier(self, value):
        if not isinstance(value, str) or not re.fullmatch("[A-Za-z0-9_-]{1,128}", value):
            raise ServiceError("INVALID_ID", "Invalid identifier")
        return value

    def create_product(self, data):
        pid = self.identifier(data.get("id"))
        spec = validate_spec(data.get("deviceSpec"))
        with self.lock, self.db:
            try:
                self.db.execute("INSERT INTO products VALUES(?,?)", (pid, json.dumps(spec)))
            except sqlite3.IntegrityError:
                raise ServiceError("ALREADY_EXISTS", "Product already exists", 409)
        return {"id": pid, "deviceSpec": spec}

    def products(self):
        with self.lock:
            return [
                {"id": r["id"], "deviceSpec": json.loads(r["spec"])}
                for r in self.db.execute("SELECT * FROM products")
            ]

    @contextmanager
    def pinned_product(self, pid, spec):
        previous = getattr(self.pinned, "products", {})
        self.pinned.products = {**previous, pid: deepcopy(spec)}
        try:
            yield
        finally:
            self.pinned.products = previous

    def product(self, pid):
        snapshots = getattr(self.pinned, "products", {})
        if pid in snapshots:
            return deepcopy(snapshots[pid])
        with self.lock:
            r = self.db.execute("SELECT spec FROM products WHERE id=?", (pid,)).fetchone()
        if not r:
            raise ServiceError("NOT_FOUND", "Product not found", 404)
        return json.loads(r["spec"])

    def register(self, pid, data):
        self.product(pid)
        did = self.identifier(data.get("deviceId", data.get("id")))
        with self.lock, self.db:
            old = self.db.execute(
                "SELECT product_id FROM devices WHERE id=? AND product_id!=?", (did, pid)
            ).fetchone()
            if old:
                raise ServiceError(
                    "DEVICE_PRODUCT_CONFLICT", "Device is bound to another product", 409
                )
            self.db.execute("INSERT OR IGNORE INTO devices VALUES(?,?,?)", (pid, did, "{}"))
        return self.inspect(pid, did)

    def devices(self, pid):
        self.product(pid)
        with self.lock:
            return [
                {"id": r["id"], "productId": pid, "state": json.loads(r["state"])}
                for r in self.db.execute("SELECT * FROM devices WHERE product_id=?", (pid,))
            ]

    def inspect(self, pid, did):
        with self.lock:
            r = self.db.execute(
                "SELECT state FROM devices WHERE product_id=? AND id=?", (pid, did)
            ).fetchone()
        if not r:
            raise ServiceError("NOT_FOUND", "Device not found", 404)
        with self.lock:
            connection = self.db.execute(
                "SELECT * FROM device_connections WHERE product_id=? AND device_id=?", (pid, did)
            ).fetchone()
        status = connection["status"] if connection else "offline"
        if connection and time.time() - connection["last_seen"] > 60 and status == "online":
            status = "offline"
        import math

        state = json.loads(r["state"])
        observed = state.get("observedAt")
        age = (
            time.time() - observed
            if type(observed) in (int, float) and math.isfinite(observed)
            else None
        )
        return {
            "id": did,
            "productId": pid,
            "state": state,
            "provider": "mqtt" if connection else "local-simulator",
            "virtual": None if connection else True,
            "status": status,
            "lastSeenAt": connection["last_seen"] if connection else None,
            "observationFresh": age is not None and 0 <= age <= 5,
            "observationAgeSeconds": round(age, 2) if age is not None and age >= 0 else None,
        }

    def command(self, pid, did, data, key, execute):
        with self.lock:
            queue = self.command_locks[pid, did]
        with queue:
            return self._command(pid, did, data, key, execute)

    def _command(self, pid, did, data, key, execute):
        spec = self.product(pid)
        self.inspect(pid, did)
        action = data.get("action", data.get("id"))
        inputs = data.get("input", {})
        definition = spec["commands"].get(action) if isinstance(action, str) else None
        if definition is None:
            raise ServiceError("UNKNOWN_COMMAND", "Command not declared")
        fields = definition["parameters"]
        if not isinstance(inputs, dict) or set(inputs) - set(fields):
            raise ServiceError("INVALID_INPUT", "Unknown parameters")
        for name, f in fields.items():
            if name not in inputs:
                if f["required"]:
                    raise ServiceError("INVALID_INPUT", "Missing parameter " + name)
                continue
            if not matches(f["type"], inputs[name]) or (
                "enum" in f and inputs[name] not in f["enum"]
            ):
                raise ServiceError("INVALID_INPUT", "Invalid parameter " + name)
        if not isinstance(key, str) or not 1 <= len(key) <= 128:
            raise ServiceError("IDEMPOTENCY_REQUIRED", "Idempotency-Key required")
        timeout = data.get("timeoutMs", 10000)
        if type(timeout) is not int or not 1 <= timeout <= 60000:
            raise ServiceError("INVALID_TIMEOUT", "timeoutMs must be 1..60000")
        digest = hashlib.sha256(
            json.dumps([action, inputs], sort_keys=True, allow_nan=False).encode()
        ).hexdigest()
        with self.lock, self.db:
            old = self.db.execute(
                "SELECT * FROM device_commands WHERE product_id=? AND device_id=? AND idem=?",
                (pid, did, key),
            ).fetchone()
            if old:
                if old["digest"] != digest:
                    raise ServiceError(
                        "IDEMPOTENCY_CONFLICT", "Key reused with different input", 409
                    )
                return self.receipt(old["request_id"])
            rid = uuid4().hex
            self.db.execute(
                "INSERT INTO device_commands VALUES(?,?,?,?,?,?,?,?,?,?)",
                (
                    rid,
                    pid,
                    did,
                    action,
                    json.dumps(inputs),
                    "queued",
                    None,
                    time.time(),
                    key,
                    digest,
                ),
            )
            self.db.execute(
                "INSERT INTO device_command_states VALUES(?,?,?)", (rid, "queued", time.time())
            )
        # Transport is outside the transaction. Only correlated results settle commands.
        try:
            result = execute(
                {
                    "requestId": rid,
                    "productId": pid,
                    "deviceId": did,
                    "action": action,
                    "input": inputs,
                    "timeoutMs": timeout,
                }
            )
            if not isinstance(result, dict) or result.get("requestId") != rid:
                raise ServiceError("RESPONSE_MISMATCH", "Incorrect requestId")
            self.mark_published(rid)
            status = (
                "succeeded" if type(result.get("code")) is int and result["code"] == 0 else "failed"
            )
        except TimeoutError:
            status, result = "expired", {"code": "COMMAND_TIMEOUT"}
        except Exception as exc:
            status, result = (
                (
                    "timeout_before_publish"
                    if getattr(exc, "code", None) == "TIMEOUT_BEFORE_PUBLISH"
                    else "failed"
                ),
                {"code": getattr(exc, "code", "EXECUTION_FAILED")},
            )
        with self.lock, self.db:
            self.db.execute(
                "UPDATE device_commands SET status=?,result=? WHERE request_id=?",
                (status, json.dumps(result), rid),
            )
            self.db.execute(
                "INSERT OR IGNORE INTO device_command_states VALUES(?,?,?)",
                (rid, status, time.time()),
            )
            if status == "succeeded" and isinstance(result.get("state"), dict):
                state = self.inspect(pid, did)["state"]
                state.update(result["state"])
                self.db.execute(
                    "UPDATE devices SET state=? WHERE product_id=? AND id=?",
                    (json.dumps(state), pid, did),
                )
        return self.receipt(rid)

    def mark_published(self, rid):
        with self.lock, self.db:
            changed = self.db.execute(
                "UPDATE device_commands SET status='published' WHERE request_id=? AND status='queued'",
                (rid,),
            ).rowcount
            if changed:
                self.db.execute(
                    "INSERT OR IGNORE INTO device_command_states VALUES(?,?,?)",
                    (rid, "published", time.time()),
                )

    def receipt(self, rid):
        with self.lock:
            r = self.db.execute(
                "SELECT * FROM device_commands WHERE request_id=?", (rid,)
            ).fetchone()
        with self.lock:
            # Preserve transition order even when the platform clock ties or moves backwards.
            states = [
                dict(row)
                for row in self.db.execute(
                    "SELECT state,at FROM device_command_states WHERE request_id=? ORDER BY rowid",
                    (rid,),
                )
            ]
        return {
            "requestId": rid,
            "states": states,
            "status": r["status"],
            "action": r["action"],
            "result": json.loads(r["result"]) if r["result"] else None,
        }

    def tools(self, pid):
        return tool_schemas(self.product(pid))

    def check_health(self):
        if self.path != ":memory:" and not Path(self.path).is_file():
            return False
        try:
            with self.lock:
                self.db.execute("SELECT 1").fetchone()
            return True
        except sqlite3.Error:
            return False

    def update_product(self, pid, data):
        if set(data) != {"deviceSpec"}:
            raise ServiceError("INVALID_PRODUCT", "deviceSpec required; product ID is immutable")
        spec = validate_spec(data["deviceSpec"])
        with self.lock, self.db:
            self.product(pid)
            self.db.execute("UPDATE products SET spec=? WHERE id=?", (json.dumps(spec), pid))
        return {"id": pid, "deviceSpec": spec}

    def update_device(self, pid, did, data):
        if set(data) - {"desiredState", "metadata"}:
            raise ServiceError("INVALID_DEVICE", "Only desiredState and metadata may be changed")
        if any(not isinstance(value, dict) for value in data.values()):
            raise ServiceError("INVALID_DEVICE", "Object required")
        with self.lock, self.db:
            state = self.inspect(pid, did)["state"]
            state.update(data)
            self.db.execute(
                "UPDATE devices SET state=? WHERE product_id=? AND id=?",
                (json.dumps(state), pid, did),
            )
        return self.inspect(pid, did)

    def events(self, pid, did, limit=50, before=None):
        self.inspect(pid, did)
        if type(limit) is not int or not 1 <= limit <= 200:
            raise ServiceError("INVALID_LIMIT", "limit must be 1..200")
        # rowid is monotonic for this append-only table while it contains data.
        cursor = 2**63 - 1 if before is None else int(before)
        with self.lock:
            rows = self.db.execute(
                "SELECT rowid AS cursor,* FROM device_events WHERE product_id=? AND device_id=? AND rowid<? ORDER BY rowid DESC LIMIT ?",
                (pid, did, cursor, limit),
            ).fetchall()
        return [{**dict(row), "payload": json.loads(row["payload"])} for row in rows]

    def cleanup_events(self, retention_days=1, batch_size=5000, max_batches=4, now=None):
        if type(batch_size) is not int or not 1 <= batch_size <= 5000:
            raise ServiceError("INVALID_BATCH", "batch_size must be 1..5000")
        if type(max_batches) is not int or not 1 <= max_batches <= 20:
            raise ServiceError("INVALID_BATCH", "max_batches must be 1..20")
        if type(retention_days) not in (int, float) or retention_days < 0:
            raise ServiceError("INVALID_RETENTION", "Nonnegative retention required")
        cutoff = (time.time() if now is None else now) - retention_days * 86400
        total = 0
        for _ in range(max_batches):
            with self.lock, self.db:
                count = self.db.execute(
                    "DELETE FROM device_events WHERE rowid IN (SELECT rowid FROM device_events WHERE occurred_at<? LIMIT ?)",
                    (cutoff, batch_size),
                ).rowcount
            total += count
            if count < batch_size:
                break
        return total

    def _delete_scope(self, pid, did=None):
        tables = {
            row[0] for row in self.db.execute("SELECT name FROM sqlite_master WHERE type='table'")
        }
        if (
            "device_jobs" in tables
            and self.db.execute(
                "SELECT 1 FROM device_jobs WHERE product_id=?"
                + (" AND device_id=?" if did else "")
                + " AND status='running'",
                (pid, did) if did else (pid,),
            ).fetchone()
        ):
            raise ServiceError("DEVICE_JOB_BUSY", "Wait for the running device job", 409)
        # Do not remove global accounts, credentials, other products or their runs.
        self.db.execute(
            "DELETE FROM device_command_states WHERE request_id IN (SELECT request_id FROM device_commands WHERE product_id=?"
            + (" AND device_id=?" if did else "")
            + ")",
            (pid, did) if did else (pid,),
        )
        for table in (
            "device_events",
            "device_commands",
            "device_connections",
            "device_tags",
            "memories",
            "tool_approvals",
            "device_jobs",
            "workflow_trigger_limits",
        ):
            if table in tables:
                where = "product_id=?" + (" AND device_id=?" if did else "")
                self.db.execute(
                    f"DELETE FROM {table} WHERE " + where, (pid, did) if did else (pid,)
                )
        for table, run_table, foreign, steps in (
            ("workflows", "workflow_runs", "workflow_id", "workflow_run_steps"),
            ("agent_timers", "agent_timer_runs", "timer_id", None),
        ):
            if table not in tables:
                continue
            definitions = self.db.execute(f"SELECT id,definition FROM {table}").fetchall()
            for row in definitions:
                definition = json.loads(row["definition"])
                if definition.get("productId") != pid or did and definition.get("deviceId") != did:
                    continue
                if steps:
                    self.db.execute(
                        f"DELETE FROM {steps} WHERE run_id IN (SELECT id FROM {run_table} WHERE {foreign}=?)",
                        (row["id"],),
                    )
                self.db.execute(f"DELETE FROM {run_table} WHERE {foreign}=?", (row["id"],))
                self.db.execute(f"DELETE FROM {table} WHERE id=?", (row["id"],))
        for table in ("agent_messages", "agent_tool_signatures"):
            if table in tables:
                for row in self.db.execute(f"SELECT DISTINCT scope FROM {table}").fetchall():
                    scope = json.loads(row[0])
                    if scope[0] == pid and (did is None or scope[1] == did):
                        from device_agent.session_files import SessionFiles

                        SessionFiles(self.path).clear(row[0])
                        self.db.execute(f"DELETE FROM {table} WHERE scope=?", (row[0],))
        if did is None and "published_agents" in tables:
            self.db.execute("DELETE FROM published_agents WHERE product_id=?", (pid,))
        self.db.execute(
            "DELETE FROM devices WHERE product_id=?" + (" AND id=?" if did else ""),
            (pid, did) if did else (pid,),
        )

    def delete_device(self, pid, did):
        with self.lock, self.db:
            self.inspect(pid, did)
            if self.db.execute(
                "SELECT 1 FROM device_commands WHERE product_id=? AND device_id=? AND status IN ('pending','queued','published')",
                (pid, did),
            ).fetchone():
                raise ServiceError("DEVICE_BUSY", "Wait for pending commands", 409)
            self._delete_scope(pid, did)
        return {"deleted": did}

    def delete_product(self, pid):
        with self.lock, self.db:
            self.product(pid)
            if self.db.execute(
                "SELECT 1 FROM device_commands WHERE product_id=? AND status IN ('pending','queued','published')",
                (pid,),
            ).fetchone():
                raise ServiceError("PRODUCT_BUSY", "Wait for pending commands", 409)
            self._delete_scope(pid)
            self.db.execute("DELETE FROM product_policies WHERE product_id=?", (pid,))
            self.db.execute("DELETE FROM product_versions WHERE product_id=?", (pid,))
            self.db.execute("DELETE FROM products WHERE id=?", (pid,))
        return {"deleted": pid}

    @contextmanager
    def pinned_policy(self, pid, policy):
        previous = getattr(self.pinned, "policies", {})
        self.pinned.policies = {**previous, pid: deepcopy(policy)}
        try:
            yield
        finally:
            self.pinned.policies = previous

    def product_policy(self, pid):
        policies = getattr(self.pinned, "policies", {})
        if pid in policies:
            return deepcopy(policies[pid])
        with self.lock:
            self.product(pid)
            row = self.db.execute(
                "SELECT policy FROM product_policies WHERE product_id=?", (pid,)
            ).fetchone()
        return json.loads(row[0]) if row else {}

    def set_product_policy(self, pid, policy):
        if not isinstance(policy, dict) or set(policy) - {"toolNames", "skillNames"}:
            raise ServiceError("INVALID_POLICY", "Only toolNames/skillNames are allowed")
        for names in policy.values():
            if (
                not isinstance(names, list)
                or any(not isinstance(name, str) or not name for name in names)
                or len(names) != len(set(names))
            ):
                raise ServiceError("INVALID_POLICY", "Unique nonempty names required")
        with self.lock, self.db:
            self.product(pid)
            self.db.execute(
                "INSERT OR REPLACE INTO product_policies VALUES(?,?)", (pid, json.dumps(policy))
            )
        return policy

    def versions(self, pid):
        with self.lock:
            self.product(pid)
            rows = self.db.execute(
                "SELECT version,spec,created FROM product_versions WHERE product_id=? ORDER BY version DESC",
                (pid,),
            ).fetchall()
        return [
            {
                "version": row["version"],
                "deviceSpec": json.loads(row["spec"]),
                "createdAt": row["created"],
            }
            for row in rows
        ]

    def publish_product(self, pid):
        with self.lock, self.db:
            spec = self.product(pid)
            version = self.db.execute(
                "SELECT COALESCE(MAX(version),0)+1 FROM product_versions WHERE product_id=?", (pid,)
            ).fetchone()[0]
            self.db.execute(
                "INSERT INTO product_versions VALUES(?,?,?,?)",
                (pid, version, json.dumps(spec), time.time()),
            )
        return {"id": pid, "version": version, "deviceSpec": spec, "lifecycleStatus": "published"}

    def product_info(self, pid):
        spec = self.product(pid)
        versions = self.versions(pid)
        return {
            "id": pid,
            "deviceSpec": spec,
            "version": versions[0]["version"] if versions else 0,
            "lifecycleStatus": "published"
            if versions and versions[0]["deviceSpec"] == spec
            else "developing",
        }

    def tags(self, pid, did=None):
        self.inspect(pid, did) if did is not None else self.product(pid)
        with self.lock:
            rows = self.db.execute(
                "SELECT DISTINCT tag FROM device_tags WHERE product_id=?"
                + (" AND device_id=?" if did is not None else "")
                + " ORDER BY tag",
                (pid, did) if did is not None else (pid,),
            ).fetchall()
        return [row[0] for row in rows]

    def set_tags(self, pid, did, tags):
        if (
            not isinstance(tags, list)
            or len(tags) > 50
            or any(
                not isinstance(tag, str)
                or not 1 <= len(tag.strip()) <= 64
                or any(ord(char) < 32 for char in tag)
                for tag in tags
            )
        ):
            raise ServiceError("INVALID_TAGS", "At most 50 nonempty tags of 1..64 characters")
        with self.lock, self.db:
            self.inspect(pid, did)
            self.db.execute(
                "DELETE FROM device_tags WHERE product_id=? AND device_id=?", (pid, did)
            )
            for tag in sorted(set(tag.strip() for tag in tags)):
                self.db.execute("INSERT INTO device_tags VALUES(?,?,?)", (pid, did, tag))
        return self.tags(pid, did)

    def device_page(self, pid, limit=50, after=None, tag=None):
        self.product(pid)
        if type(limit) is not int or not 1 <= limit <= 200:
            raise ServiceError("INVALID_LIMIT", "limit must be 1..200")
        with self.lock:
            rows = self.db.execute(
                "SELECT id FROM devices WHERE product_id=? AND id>? AND (? IS NULL OR EXISTS(SELECT 1 FROM device_tags WHERE product_id=devices.product_id AND device_id=devices.id AND tag=?)) ORDER BY id LIMIT ?",
                (pid, after or "", tag, tag, limit),
            ).fetchall()
            devices = [
                {**self.inspect(pid, row["id"]), "tags": self.tags(pid, row["id"])} for row in rows
            ]
        return {"devices": devices, "nextCursor": rows[-1]["id"] if len(rows) == limit else None}
