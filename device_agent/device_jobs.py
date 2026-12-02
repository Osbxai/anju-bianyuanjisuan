"""Approved durable jobs composed only of model-declared device commands."""

import hashlib
import json
import threading
import time
from uuid import uuid4

from device_agent.device_service import ServiceError


class DeviceJobs:
    def __init__(self, service, executor, configuration=None):
        self.s, self.executor = service, executor
        self.configuration = configuration or (lambda: {})
        self.stopping = threading.Event()
        with service.lock, service.db:
            service.db.execute("""CREATE TABLE IF NOT EXISTS device_jobs(
                id TEXT PRIMARY KEY,product_id TEXT,device_id TEXT,idem TEXT,job_name TEXT,
                snapshot TEXT,status TEXT,result TEXT,created REAL,
                UNIQUE(product_id,device_id,idem))""")
            service.db.execute(
                "UPDATE device_jobs SET status='failed',result=? WHERE status='running'",
                (json.dumps({"code": "PROCESS_RESTARTED", "automaticReplay": False}),),
            )

    def definition(self, pid, did, name):
        self.s.inspect(pid, did)
        spec = self.s.product(pid)
        definition = spec.get("jobs", {}).get(name)
        if definition is None:
            raise ServiceError("UNKNOWN_DEVICE_JOB", "Job must be declared in this product model")
        policy = self.s.product_policy(pid)
        permission = self.configuration().get("permissions", {}).get("tools")
        required = {"use_device_job", "use_command"}
        if (permission is not None and not required <= set(permission)) or (
            "toolNames" in policy and not required <= set(policy["toolNames"])
        ):
            raise ServiceError("TOOL_NOT_ALLOWED", "Job and command permissions are required", 403)
        return {
            "definition": definition,
            "specSha256": hashlib.sha256(json.dumps(spec, sort_keys=True).encode()).hexdigest(),
            "policy": policy,
        }

    def request(self, pid, did, args, idem):
        if (
            not isinstance(args, dict)
            or set(args) - {"jobId", "input"}
            or not isinstance(args.get("jobId"), str)
            or args.get("input", {}) != {}
        ):
            raise ServiceError("INVALID_DEVICE_JOB", "Declared jobId and empty input required")
        if not isinstance(idem, str) or not 1 <= len(idem) <= 128:
            raise ServiceError("IDEMPOTENCY_REQUIRED", "Job idempotency key required")
        snapshot = json.dumps(self.definition(pid, did, args["jobId"]), sort_keys=True)
        with self.s.lock, self.s.db:
            row = self.s.db.execute(
                "SELECT id,snapshot,job_name FROM device_jobs WHERE product_id=? AND device_id=? AND idem=?",
                (pid, did, idem),
            ).fetchone()
            if row:
                if row["snapshot"] != snapshot or row["job_name"] != args["jobId"]:
                    raise ServiceError("IDEMPOTENCY_CONFLICT", "Job approval key reused", 409)
                return self.get(row["id"], pid, did)
            if (
                self.stopping.is_set()
                or self.s.db.execute(
                    "SELECT count(*) FROM device_jobs WHERE status='pending'"
                ).fetchone()[0]
                >= 100
            ):
                raise ServiceError("JOB_CAPACITY", "Job approvals stopping or at capacity", 429)
            identity = "job-" + uuid4().hex
            self.s.db.execute(
                "INSERT INTO device_jobs VALUES(?,?,?,?,?,?,?,?,?)",
                (identity, pid, did, idem, args["jobId"], snapshot, "pending", None, time.time()),
            )
        return self.get(identity, pid, did)

    def get(self, identity, pid=None, did=None):
        with self.s.lock:
            row = self.s.db.execute("SELECT * FROM device_jobs WHERE id=?", (identity,)).fetchone()
        if row is None:
            raise ServiceError("NOT_FOUND", "Device job not found", 404)
        if pid is not None and (row["product_id"], row["device_id"]) != (pid, did):
            raise ServiceError("SCOPE_DENIED", "Job outside device scope", 403)
        return {
            "approvalId": row["id"],
            "jobRunId": row["id"],
            "productId": row["product_id"],
            "deviceId": row["device_id"],
            "tool": "use_device_job",
            "arguments": {
                "jobId": row["job_name"],
                "steps": json.loads(row["snapshot"])["definition"]["steps"],
            },
            "status": row["status"],
            "result": json.loads(row["result"]) if row["result"] else None,
        }

    def pending(self):
        with self.s.lock:
            ids = [
                row[0]
                for row in self.s.db.execute(
                    "SELECT id FROM device_jobs WHERE status='pending' ORDER BY created LIMIT 100"
                )
            ]
        return [self.get(identity) for identity in ids]

    def decide(self, identity, approved):
        if type(approved) is not bool:
            raise ServiceError("INVALID_APPROVAL", "Boolean decision required")
        with self.s.lock, self.s.db:
            job = self.get(identity)
            if job["status"] != "pending":
                raise ServiceError("APPROVAL_SETTLED", "Job approval already settled", 409)
            if approved and (
                self.stopping.is_set()
                or self.s.db.execute(
                    "SELECT count(*) FROM device_jobs WHERE status='running'"
                ).fetchone()[0]
                >= 8
            ):
                raise ServiceError(
                    "JOB_CAPACITY", "Device job service stopping or at capacity", 429
                )
            self.s.db.execute(
                "UPDATE device_jobs SET status=?,result=? WHERE id=?",
                (
                    "running" if approved else "denied",
                    None if approved else json.dumps({"code": "APPROVAL_DENIED"}),
                    identity,
                ),
            )
        if not approved:
            return self.get(identity)
        started = time.monotonic()
        receipts = []
        status = "completed"
        try:
            pid, did = job["productId"], job["deviceId"]
            current = json.dumps(
                self.definition(pid, did, job["arguments"]["jobId"]), sort_keys=True
            )
            with self.s.lock:
                saved = self.s.db.execute(
                    "SELECT snapshot FROM device_jobs WHERE id=?", (identity,)
                ).fetchone()[0]
                queue = self.s.command_locks[pid, did]
            if current != saved:
                raise ServiceError("APPROVAL_SCOPE_CHANGED", "Device model or policy changed", 409)
            with queue:
                for index, step in enumerate(job["arguments"]["steps"]):
                    if self.stopping.is_set() or time.monotonic() - started > 120:
                        raise ServiceError(
                            "JOB_INTERRUPTED", "Job stopped before next command", 409
                        )
                    if (
                        json.dumps(
                            self.definition(pid, did, job["arguments"]["jobId"]), sort_keys=True
                        )
                        != saved
                    ):
                        raise ServiceError(
                            "APPROVAL_SCOPE_CHANGED",
                            "Device model or policy changed during job",
                            409,
                        )
                    receipt = self.s.command(
                        pid,
                        did,
                        {"action": step["id"], "input": step["input"]},
                        identity + ":" + str(index),
                        self.executor(),
                    )
                    receipts.append(receipt)
                    self._save(
                        identity, "running", {"steps": receipts, "completedSteps": len(receipts)}
                    )
                    if receipt["status"] != "succeeded":
                        raise ServiceError("JOB_COMMAND_FAILED", "Job command did not succeed")
            result = {
                "steps": receipts,
                "completedSteps": len(receipts),
                "durationMs": round((time.monotonic() - started) * 1000),
            }
        except Exception as exc:
            status = "failed"
            result = {
                "code": getattr(exc, "code", "DEVICE_JOB_FAILED"),
                "steps": receipts,
                "completedSteps": len(receipts),
                "automaticReplay": False,
            }
        self._save(identity, status, result)
        return self.get(identity)

    def _save(self, identity, status, result):
        with self.s.lock, self.s.db:
            self.s.db.execute(
                "UPDATE device_jobs SET status=?,result=? WHERE id=?",
                (status, json.dumps(result), identity),
            )
