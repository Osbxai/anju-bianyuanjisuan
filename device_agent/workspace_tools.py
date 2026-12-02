"""Confined workspace reads and durable, explicit approvals for local effects."""

import hashlib
import json
import os
import subprocess
import tempfile
import time
from pathlib import Path
from uuid import uuid4

from device_agent.device_service import ServiceError


class WorkspaceTools:
    def __init__(self, service, configuration=None):
        self.s = service
        self.configuration = configuration or (lambda: {})
        with service.lock, service.db:
            service.db.execute(
                """CREATE TABLE IF NOT EXISTS tool_approvals(id TEXT PRIMARY KEY,product_id TEXT,device_id TEXT,idem TEXT,tool TEXT,args TEXT,status TEXT,result TEXT,created REAL,workspace_root TEXT,UNIQUE(product_id,device_id,idem))"""
            )
            if "workspace_root" not in {
                row[1] for row in service.db.execute("PRAGMA table_info(tool_approvals)")
            }:
                service.db.execute("ALTER TABLE tool_approvals ADD COLUMN workspace_root TEXT")
            service.db.execute(
                "CREATE INDEX IF NOT EXISTS tool_approvals_pending ON tool_approvals(status,created)"
            )
            service.db.execute(
                "INSERT OR IGNORE INTO __device_agent_schema VALUES(4,?)", (time.time(),)
            )
            service.db.execute(
                "UPDATE tool_approvals SET status='failed',result=? WHERE status='running'",
                (json.dumps({"code": "PROCESS_RESTARTED"}),),
            )

    def permissions(self):
        return self.configuration().get("permissions", {})

    def root(self):
        default = (
            Path(self.s.path).parent / "workspace"
            if self.s.path != ":memory:"
            else Path(".device_agent/workspace")
        )
        return Path(self.permissions().get("workspaceRoot") or str(default)).resolve()

    def path(self, value):
        if (
            not isinstance(value, str)
            or not value
            or Path(value).is_absolute()
            or any(part.startswith(".") for part in Path(value).parts)
        ):
            raise ServiceError("PATH_DENIED", "Relative workspace path required", 403)
        root = self.root()
        target = (root / value).resolve()
        if not target.is_relative_to(root):
            raise ServiceError("PATH_DENIED", "Path outside workspace", 403)
        return target

    def read(self, path):
        target = self.path(path)
        if not target.is_file():
            raise ServiceError("NOT_FOUND", "Workspace file not found", 404)
        if target.stat().st_size > 65536:
            raise ServiceError("RESOURCE_TOO_LARGE", "Maximum file size is 64 KiB", 413)
        return {"base": "workspace", "path": path, "content": target.read_text(encoding="utf-8")}

    def list(self, path):
        target = self.root() if path == "" else self.path(path)
        if not target.exists():
            return {"entries": []}
        if not target.is_dir():
            raise ServiceError("INVALID_PATH", "Directory required")
        return {
            "entries": [
                {"name": item.name, "directory": item.is_dir()}
                for item in sorted(target.iterdir())
                if not item.name.startswith(".") and item.resolve().is_relative_to(self.root())
            ][:200]
        }

    def validate(self, tool, args):
        flag = {"write_file": "writeFile", "execute_command": "executeCommand"}[tool]
        if self.permissions().get(flag) is not True:
            raise ServiceError("APPROVAL_TOOL_DISABLED", tool + " is disabled", 403)
        if tool == "write_file":
            if (
                not isinstance(args, dict)
                or set(args) != {"path", "content"}
                or not isinstance(args["content"], str)
            ):
                raise ServiceError("INVALID_TOOL_ARGUMENTS", "Path and content required")
            self.path(args["path"])
            if len(args["content"].encode()) > 65536:
                raise ServiceError("RESOURCE_TOO_LARGE", "Maximum file size is 64 KiB", 413)
        else:
            argv = args.get("argv") if isinstance(args, dict) and set(args) == {"argv"} else None
            if (
                not isinstance(argv, list)
                or not 1 <= len(argv) <= 32
                or any(
                    not isinstance(item, str) or not item or "\0" in item or len(item) > 8000
                    for item in argv
                )
            ):
                raise ServiceError("INVALID_TOOL_ARGUMENTS", "Bounded argument array required")
            if argv[0] not in self.permissions().get("commandAllowlist", []):
                raise ServiceError(
                    "COMMAND_NOT_ALLOWED", "Executable outside configured allowlist", 403
                )

    def request(self, tool, args, pid, did, idem):
        self.s.inspect(pid, did)
        self.validate(tool, args)
        encoded = json.dumps(args, sort_keys=True, allow_nan=False)
        with self.s.lock, self.s.db:
            previous = self.s.db.execute(
                "SELECT * FROM tool_approvals WHERE product_id=? AND device_id=? AND idem=?",
                (pid, did, idem),
            ).fetchone()
            if previous:
                if (
                    previous["tool"] != tool
                    or previous["args"] != encoded
                    or previous["workspace_root"] != str(self.root())
                ):
                    raise ServiceError("IDEMPOTENCY_CONFLICT", "Approval key reused", 409)
                return self.get(previous["id"], pid, did)
            identity = uuid4().hex
            self.s.db.execute(
                "INSERT INTO tool_approvals(id,product_id,device_id,idem,tool,args,status,result,created,workspace_root) VALUES(?,?,?,?,?,?,?,?,?,?)",
                (
                    identity,
                    pid,
                    did,
                    idem,
                    tool,
                    encoded,
                    "pending",
                    None,
                    time.time(),
                    str(self.root()),
                ),
            )
        return self.get(identity, pid, did)

    def get(self, identity, pid=None, did=None):
        with self.s.lock:
            row = self.s.db.execute(
                "SELECT * FROM tool_approvals WHERE id=?", (identity,)
            ).fetchone()
        if row is None:
            raise ServiceError("NOT_FOUND", "Approval not found", 404)
        if pid is not None and (row["product_id"], row["device_id"]) != (pid, did):
            raise ServiceError("SCOPE_DENIED", "Approval outside scope", 403)
        return {
            "approvalId": row["id"],
            "productId": row["product_id"],
            "deviceId": row["device_id"],
            "tool": row["tool"],
            "workspaceRoot": row["workspace_root"],
            "arguments": json.loads(row["args"]),
            "status": row["status"],
            "result": json.loads(row["result"]) if row["result"] else None,
        }

    def pending(self):
        with self.s.lock:
            ids = [
                row[0]
                for row in self.s.db.execute(
                    "SELECT id FROM tool_approvals WHERE status='pending' ORDER BY created LIMIT 100"
                )
            ]
        return [self.get(identity) for identity in ids]

    def decide(self, identity, approved):
        if type(approved) is not bool:
            raise ServiceError("INVALID_APPROVAL", "Boolean decision required")
        with self.s.lock, self.s.db:
            current = self.get(identity)
            if current["status"] != "pending":
                raise ServiceError("APPROVAL_SETTLED", "Approval already settled", 409)
            self.s.db.execute(
                "UPDATE tool_approvals SET status=?,result=? WHERE id=?",
                (
                    "running" if approved else "denied",
                    None if approved else json.dumps({"code": "APPROVAL_DENIED"}),
                    identity,
                ),
            )
        if not approved:
            return self.get(identity)
        try:
            tool, args = current["tool"], current["arguments"]
            self.validate(tool, args)
            if current["workspaceRoot"] != str(self.root()):
                raise ServiceError(
                    "APPROVAL_SCOPE_CHANGED", "Workspace root changed; request a new approval", 409
                )
            if tool == "write_file":
                target = self.path(args["path"])
                target.parent.mkdir(parents=True, exist_ok=True)
                self.path(args["path"])
                fd, temporary = tempfile.mkstemp(dir=target.parent, prefix=".write-")
                try:
                    with os.fdopen(fd, "w", encoding="utf-8") as stream:
                        stream.write(args["content"])
                        stream.flush()
                        os.fsync(stream.fileno())
                    os.replace(temporary, target)
                finally:
                    if os.path.exists(temporary):
                        os.unlink(temporary)
                result = {
                    "path": args["path"],
                    "bytes": len(args["content"].encode()),
                    "sha256": hashlib.sha256(args["content"].encode()).hexdigest(),
                }
            else:
                self.root().mkdir(parents=True, exist_ok=True)
                # No shell interpolation; environment excludes credentials and model keys.
                env = {
                    key: os.environ[key]
                    for key in ("PATH", "LANG", "LC_ALL", "TMPDIR")
                    if key in os.environ
                }
                import signal
                import threading

                process = subprocess.Popen(
                    args["argv"],
                    cwd=self.root(),
                    env=env,
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.STDOUT,
                    start_new_session=True,
                )

                def kill_group():
                    try:
                        if os.name == "nt":
                            subprocess.run(
                                ["taskkill", "/PID", str(process.pid), "/T", "/F"],
                                stdout=subprocess.DEVNULL,
                                stderr=subprocess.DEVNULL,
                                timeout=3,
                                check=False,
                            )
                        else:
                            os.killpg(process.pid, signal.SIGKILL)
                    except ProcessLookupError:
                        pass

                output = bytearray()
                overflow = threading.Event()

                def drain():
                    try:
                        while True:
                            chunk = os.read(process.stdout.fileno(), 8192)
                            if not chunk:
                                return
                            output.extend(chunk[: max(0, 65537 - len(output))])
                            if len(output) > 65536:
                                overflow.set()
                                kill_group()
                                return
                    except (OSError, ValueError):
                        return

                reader = threading.Thread(target=drain, daemon=True)
                reader.start()
                try:
                    try:
                        process.wait(timeout=10)
                    except subprocess.TimeoutExpired:
                        raise ServiceError(
                            "COMMAND_TIMEOUT", "Approved command exceeded 10 seconds", 504
                        )
                finally:
                    kill_group()
                    if process.poll() is None:
                        process.wait()
                    reader.join(2)
                    process.stdout.close()
                truncated = overflow.is_set()
                result = {
                    "exitCode": process.returncode,
                    "output": output[:65536].decode(errors="ignore"),
                    "truncated": truncated,
                }
                if process.returncode:
                    result["code"] = "COMMAND_FAILED"
            status = "completed" if result.get("exitCode", 0) == 0 else "failed"
        except Exception as exc:
            status = "failed"
            result = {"code": getattr(exc, "code", "WORKSPACE_EFFECT_FAILED")}
        with self.s.lock, self.s.db:
            self.s.db.execute(
                "UPDATE tool_approvals SET status=?,result=? WHERE id=?",
                (status, json.dumps(result), identity),
            )
        return self.get(identity)
