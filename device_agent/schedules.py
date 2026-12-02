"""Persistent once/interval/cron schedules with UTC storage and explicit timezone."""

import json
import re
import time
from datetime import datetime, timedelta
from uuid import uuid4
from zoneinfo import ZoneInfo

from device_agent.device_service import ServiceError


def cron_field(expr, lo, hi):
    values = set()
    for part in expr.split(","):
        base, sep, step = part.partition("/")
        step = int(step) if sep else 1
        if step < 1:
            raise ValueError("Invalid step")
        if base == "*":
            a, b = lo, hi
        elif "-" in base:
            a, b = map(int, base.split("-"))
        else:
            a = b = int(base)
        if not lo <= a <= b <= hi:
            raise ValueError("Cron field out of range")
        values.update(range(a, b + 1, step))
    return values


def next_run(kind, expr, zone, now):
    tz = ZoneInfo(zone)
    if kind == "interval":
        m = re.fullmatch(r"(\d+)([smhd])", expr)
        if not m:
            raise ValueError("Invalid interval")
        seconds = max(60, int(m[1]) * {"s": 1, "m": 60, "h": 3600, "d": 86400}[m[2]])
        return now + seconds, f"{seconds}s"
    if kind == "once":
        dt = datetime.fromisoformat(expr.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=tz)
        value = dt.timestamp()
        if value <= now:
            raise ValueError("Once schedule must be in future")
        return value, dt.isoformat()
    if kind != "cron":
        raise ValueError("Unknown schedule kind")
    fields = expr.split()
    if len(fields) != 5:
        raise ValueError("Five cron fields required")
    minute, hour, dom, month, dow = [
        cron_field(f, *limits)
        for f, limits in zip(fields, [(0, 59), (0, 23), (1, 31), (1, 12), (0, 7)])
    ]
    if 7 in dow:
        dow.add(0)
    # Iterate local dates, round-trip candidate UTC values to reject DST gaps.
    start = datetime.fromtimestamp(now, tz).date()
    for offset in range(366 * 400):
        day = start + timedelta(days=offset)
        weekday = (day.weekday() + 1) % 7
        dmatch = day.day in dom
        wmatch = weekday in dow
        match = (
            (dmatch and wmatch)
            if fields[2].startswith("*") or fields[4].startswith("*")
            else (dmatch or wmatch)
        )
        if day.month not in month or not match:
            continue
        candidates = set()
        for h in hour:
            for m in minute:
                naive = datetime(day.year, day.month, day.day, h, m)
                for fold in (0, 1):
                    dt = naive.replace(tzinfo=tz, fold=fold)
                    stamp = dt.timestamp()
                    if (
                        stamp > now
                        and datetime.fromtimestamp(stamp, tz).replace(tzinfo=None) == naive
                    ):
                        candidates.add(stamp)
        if candidates:
            return min(candidates), expr
    raise ValueError("No occurrence within 400 years")


class Schedules:
    def __init__(self, service, execute):
        self.s, self.execute = service, execute
        with service.lock, service.db:
            service.db.executescript("""CREATE TABLE IF NOT EXISTS agent_timers(id TEXT PRIMARY KEY,definition TEXT,status TEXT,next_run REAL);
            CREATE TABLE IF NOT EXISTS agent_timer_runs(id TEXT PRIMARY KEY,timer_id TEXT,due REAL,status TEXT,result TEXT,UNIQUE(timer_id,due));""")
            service.db.execute(
                "UPDATE agent_timer_runs SET status='failed',result=? WHERE status='running'",
                (json.dumps({"code": "PROCESS_RESTARTED"}),),
            )

    def create(self, data, now=None):
        now = time.time() if now is None else now
        if (
            not isinstance(data.get("instruction"), str)
            or not 0 < len(data["instruction"].strip()) <= 8000
        ):
            raise ServiceError("INVALID_TIMER", "Instruction required")
        try:
            due, expr = next_run(
                data["scheduleKind"],
                data["scheduleExpr"],
                data.get("timezone", "Asia/Shanghai"),
                now,
            )
        except (KeyError, ValueError, TypeError):
            raise ServiceError("INVALID_SCHEDULE", "Invalid schedule or timezone")
        if data.get("misfirePolicy", "run_once") not in ("skip", "run_once", "catch_up"):
            raise ServiceError("INVALID_MISFIRE", "Unknown misfire policy")
        self.s.inspect(data.get("productId"), data.get("deviceId"))
        policy = data.get(
            "executionPolicy",
            {
                "toolNames": [
                    "inspect_device",
                    "query_event_page",
                    "query_metric_page",
                    "search_memory",
                ],
                "skillNames": [],
            },
        )
        if not isinstance(policy, dict) or set(policy) - {"toolNames", "skillNames"}:
            raise ServiceError("INVALID_POLICY", "Invalid execution policy")
        for key in ("toolNames", "skillNames"):
            values = policy.get(key, [])
            if (
                not isinstance(values, list)
                or any(not isinstance(v, str) for v in values)
                or len(values) != len(set(values))
            ):
                raise ServiceError("INVALID_POLICY", "String list required")
        data = {
            **data,
            "executionPolicy": json.loads(json.dumps(policy)),
            "id": uuid4().hex,
            "timezone": data.get("timezone", "Asia/Shanghai"),
            "scheduleExpr": expr,
        }
        with self.s.lock, self.s.db:
            self.s.db.execute(
                "INSERT INTO agent_timers VALUES(?,?,?,?)",
                (data["id"], json.dumps(data), "active", due),
            )
        return {**data, "status": "active", "nextRunAt": due}

    def list(self):
        with self.s.lock:
            return [
                {**json.loads(r["definition"]), "status": r["status"], "nextRunAt": r["next_run"]}
                for r in self.s.db.execute("SELECT * FROM agent_timers")
            ]

    def pause(self, tid, active):
        if type(active) is not bool:
            raise ServiceError("INVALID_TIMER", "enabled must be boolean")
        with self.s.lock, self.s.db:
            row = self.s.db.execute("SELECT * FROM agent_timers WHERE id=?", (tid,)).fetchone()
            if not row:
                raise ServiceError("NOT_FOUND", "Timer not found", 404)
            if row["status"] in ("completed", "deleted"):
                raise ServiceError("TIMER_COMPLETED", "Create a new timer", 409)
            self.s.db.execute(
                "UPDATE agent_timers SET status=? WHERE id=?",
                ("active" if active else "paused", tid),
            )
        return {"id": tid, "enabled": active}

    def runs(self, tid):
        with self.s.lock:
            return [
                dict(r)
                for r in self.s.db.execute(
                    "SELECT * FROM agent_timer_runs WHERE timer_id=? ORDER BY due DESC LIMIT 100",
                    (tid,),
                )
            ]

    def tick(self, now=None):
        now = time.time() if now is None else now
        claimed = []
        with self.s.lock, self.s.db:
            rows = self.s.db.execute(
                "SELECT * FROM agent_timers WHERE status='active' AND next_run<=? ORDER BY next_run LIMIT 20",
                (now,),
            ).fetchall()
            for row in rows:
                d = json.loads(row["definition"])
                rid = uuid4().hex
                skipped = (
                    d.get("misfirePolicy", "run_once") == "skip" and now - row["next_run"] > 60
                )
                self.s.db.execute(
                    "INSERT INTO agent_timer_runs VALUES(?,?,?,?,?)",
                    (
                        rid,
                        d["id"],
                        row["next_run"],
                        "skipped" if skipped else "running",
                        json.dumps(
                            {
                                "code": "MISFIRE_SKIPPED",
                                "durationMs": 0,
                                "summary": "Missed scheduled execution skipped",
                            }
                        )
                        if skipped
                        else None,
                    ),
                )
                if d["scheduleKind"] == "once":
                    status, due = "completed", None
                else:
                    status = "active"
                    due, _ = next_run(
                        d["scheduleKind"],
                        d["scheduleExpr"],
                        d["timezone"],
                        row["next_run"] if d.get("misfirePolicy") == "catch_up" else now,
                    )
                self.s.db.execute(
                    "UPDATE agent_timers SET status=?,next_run=? WHERE id=?", (status, due, d["id"])
                )
                if not skipped:
                    claimed.append((rid, d))
        for rid, d in claimed:
            started = time.monotonic()
            attempts = []
            for attempt in range(1, 4):
                try:
                    output = self.execute(d, rid)
                    result = {"output": output}
                    status = "completed"
                    attempts.append({"attempt": attempt, "status": "completed"})
                    break
                except Exception as exc:
                    code = getattr(exc, "code", "TIMER_EXECUTION_FAILED")
                    result = {"code": code}
                    status = "failed"
                    attempts.append({"attempt": attempt, "status": "failed", "code": code})
                    retryable = (
                        isinstance(exc, (TimeoutError, ConnectionError))
                        or getattr(exc, "status", 0) >= 500
                    )
                    if not retryable or attempt == 3:
                        break
                    time.sleep(0.25 * 2 ** (attempt - 1))
            result["attempts"] = attempts
            result["durationMs"] = round((time.monotonic() - started) * 1000)
            result["summary"] = str(result.get("output", result.get("code", "")))[:72]
            with self.s.lock, self.s.db:
                self.s.db.execute(
                    "UPDATE agent_timer_runs SET status=?,result=? WHERE id=?",
                    (status, json.dumps(result), rid),
                )
        return len(claimed)

    def get(self, identity):
        with self.s.lock:
            row = self.s.db.execute("SELECT * FROM agent_timers WHERE id=?", (identity,)).fetchone()
        if row is None:
            raise ServiceError("NOT_FOUND", "Timer not found", 404)
        return {
            **json.loads(row["definition"]),
            "status": row["status"],
            "nextRunAt": row["next_run"],
        }

    def delete(self, identity):
        with self.s.lock, self.s.db:
            self.get(identity)
            self.s.db.execute(
                "UPDATE agent_timers SET status='deleted',next_run=NULL WHERE id=?", (identity,)
            )
        return {"deleted": identity, "historyRetained": True}

    def update(self, identity, data, now=None):
        allowed = {
            "enabled",
            "instruction",
            "scheduleKind",
            "scheduleExpr",
            "timezone",
            "misfirePolicy",
        }
        if not isinstance(data, dict) or not data or set(data) - allowed:
            raise ServiceError("INVALID_TIMER", "Unknown or immutable timer field")
        if set(data) == {"enabled"}:
            return self.pause(identity, data["enabled"])
        with self.s.lock, self.s.db:
            row = self.s.db.execute("SELECT * FROM agent_timers WHERE id=?", (identity,)).fetchone()
            if row is None:
                raise ServiceError("NOT_FOUND", "Timer not found", 404)
            if row["status"] in ("deleted", "completed"):
                raise ServiceError("TIMER_COMPLETED", "Create a new timer", 409)
            definition = json.loads(row["definition"])
            definition.update({key: value for key, value in data.items() if key != "enabled"})
            if (
                not isinstance(definition["instruction"], str)
                or not 0 < len(definition["instruction"].strip()) <= 8000
            ):
                raise ServiceError("INVALID_TIMER", "Instruction must be 1..8000 characters")
            if definition.get("misfirePolicy", "run_once") not in ("skip", "run_once", "catch_up"):
                raise ServiceError("INVALID_MISFIRE", "Unknown misfire policy")
            due = row["next_run"]
            if set(data) & {"scheduleKind", "scheduleExpr", "timezone"}:
                try:
                    due, expression = next_run(
                        definition["scheduleKind"],
                        definition["scheduleExpr"],
                        definition["timezone"],
                        time.time() if now is None else now,
                    )
                except (ValueError, TypeError, KeyError):
                    raise ServiceError("INVALID_SCHEDULE", "Invalid expression or timezone")
                definition["scheduleExpr"] = expression
            status = row["status"]
            if "enabled" in data:
                if type(data["enabled"]) is not bool:
                    raise ServiceError("INVALID_TIMER", "enabled must be boolean")
                status = "active" if data["enabled"] else "paused"
            self.s.db.execute(
                "UPDATE agent_timers SET definition=?,status=?,next_run=? WHERE id=?",
                (json.dumps(definition), status, due, identity),
            )
        return self.get(identity)
