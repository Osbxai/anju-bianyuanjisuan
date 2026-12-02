"""Versioned scene DAGs stored in PostgreSQL; definitions freeze at execution."""

from graphlib import CycleError, TopologicalSorter
from uuid import uuid4

from psycopg.types.json import Jsonb

from device_agent.device_service import ServiceError


def validate(data, devices):
    if not isinstance(data, dict) or not isinstance(data.get("name"), str):
        raise ServiceError("INVALID_SCENE", "Scene name required")
    steps = data.get("steps")
    if not isinstance(steps, list) or not 1 <= len(steps) <= 20:
        raise ServiceError("INVALID_SCENE", "Expected 1..20 steps")
    graph = {}
    for step in steps:
        if not isinstance(step, dict):
            raise ServiceError("INVALID_SCENE", "Invalid step")
        identity = devices.identifier(step.get("id"))
        if identity in graph:
            raise ServiceError("INVALID_SCENE", "Duplicate step")
        deps = step.get("requires", [])
        if not isinstance(deps, list) or any(not isinstance(d, str) for d in deps):
            raise ServiceError("INVALID_SCENE", "Invalid dependencies")
        if not isinstance(step.get("message"), str) or not 0 < len(step["message"]) <= 8000:
            raise ServiceError("INVALID_SCENE", "Instruction required")
        devices.inspect(step.get("productId"), step.get("deviceId"))
        graph[identity] = deps
    if any(d not in graph for deps in graph.values() for d in deps):
        raise ServiceError("INVALID_SCENE", "Unknown dependency")
    try:
        list(TopologicalSorter(graph).static_order())
    except CycleError:
        raise ServiceError("INVALID_SCENE", "Scene contains a cycle")
    return data


class Scenes:
    def __init__(self, cloud):
        self.cloud = cloud
        with cloud.store.pool.connection() as db:
            db.execute("""CREATE TABLE IF NOT EXISTS cloud_scenes(
                id TEXT PRIMARY KEY,revision INTEGER NOT NULL,definition JSONB NOT NULL)""")
            db.execute("""CREATE TABLE IF NOT EXISTS cloud_scene_runs(
                id TEXT PRIMARY KEY,scene_id TEXT NOT NULL,revision INTEGER NOT NULL,
                definition JSONB NOT NULL,status TEXT NOT NULL,steps JSONB NOT NULL)""")

    def save(self, identity, data, revision):
        self.cloud.devices.identifier(identity)
        if type(revision) is not int or revision < 0:
            raise ServiceError("INVALID_REVISION", "Nonnegative integer revision required")
        validate(data, self.cloud.devices)
        with self.cloud.store.pool.connection() as db:
            if revision == 0:
                changed = db.execute(
                    "INSERT INTO cloud_scenes VALUES(%s,1,%s) ON CONFLICT DO NOTHING",
                    (identity, Jsonb(data)),
                ).rowcount
            else:
                changed = db.execute(
                    """UPDATE cloud_scenes SET revision=revision+1,definition=%s
                    WHERE id=%s AND revision=%s""",
                    (Jsonb(data), identity, revision),
                ).rowcount
            if not changed:
                raise ServiceError("REVISION_CONFLICT", "Reload scene before updating", 409)
        return {"id": identity, "revision": revision + 1, "definition": data}

    def start(self, identity):
        self.cloud.admission.require("cloud-runs")
        with self.cloud.store.pool.connection() as db:
            row = db.execute("SELECT * FROM cloud_scenes WHERE id=%s", (identity,)).fetchone()
            if not row:
                raise ServiceError("NOT_FOUND", "Scene not found", 404)
            rid = uuid4().hex
            from copy import deepcopy
            definition = deepcopy(row["definition"])
            frozen = self.cloud.settings._secrets(self.cloud.settings.snapshot(), True)
            definition["executionSnapshots"] = {
                step["id"]: {"deviceSpec": self.cloud.devices.product(step["productId"]),
                             "productPolicy": self.cloud.devices.product_policy(step["productId"]),
                             "configurationSnapshot": frozen}
                for step in definition["steps"]
            }
            db.execute(
                "INSERT INTO cloud_scene_runs VALUES(%s,%s,%s,%s,'running','{}')",
                (rid, identity, row["revision"], Jsonb(definition)),
            )
        return self.advance(rid)

    def advance(self, rid):
        with self.cloud.store.pool.connection() as db:
            run = db.execute(
                "SELECT * FROM cloud_scene_runs WHERE id=%s FOR UPDATE", (rid,)
            ).fetchone()
            if not run:
                raise ServiceError("NOT_FOUND", "Scene run not found", 404)
            if run["status"] != "running":
                return run
            states = run["steps"]
            failed = False
            for step in run["definition"]["steps"]:
                prior = states.get(step["id"])
                if prior:
                    job = db.execute(
                        "SELECT status FROM cloud_runs WHERE id=%s", (prior["runId"],)
                    ).fetchone()
                    states[step["id"]]["status"] = job["status"] if job else "failed"
                    failed |= states[step["id"]]["status"] == "failed"
            if not failed:
                for step in run["definition"]["steps"]:
                    if step["id"] in states:
                        continue
                    if not all(
                        states.get(d, {}).get("status") == "completed"
                        for d in step.get("requires", [])
                    ):
                        continue
                    # Queue insertion shares this transaction with scene progress.
                    jobid = uuid4().hex
                    payload = {key: step[key] for key in ("productId", "deviceId", "message")}
                    payload.update(run["definition"].get("executionSnapshots", {}).get(step["id"], {}))
                    db.execute(
                        """INSERT INTO cloud_runs(id,idem,payload,config_revision)
                        VALUES(%s,%s,%s,%s)""",
                        (
                            jobid,
                            rid + ":" + step["id"],
                            Jsonb(payload),
                            "scene-" + str(run["revision"]),
                        ),
                    )
                    states[step["id"]] = {"runId": jobid, "status": "queued"}
            completed = len(states) == len(run["definition"]["steps"]) and all(
                s["status"] == "completed" for s in states.values()
            )
            status = "failed" if failed else "completed" if completed else "running"
            db.execute(
                "UPDATE cloud_scene_runs SET status=%s,steps=%s WHERE id=%s",
                (status, Jsonb(states), rid),
            )
            return {**run, "status": status, "steps": states}

    def get(self, rid):
        with self.cloud.store.pool.connection() as db:
            row = db.execute("SELECT * FROM cloud_scene_runs WHERE id=%s", (rid,)).fetchone()
        if not row:
            raise ServiceError("NOT_FOUND", "Scene run not found", 404)
        return row

    def tick(self):
        with self.cloud.store.pool.connection() as db:
            ids = [
                r["id"]
                for r in db.execute(
                    "SELECT id FROM cloud_scene_runs WHERE status='running' LIMIT 100"
                )
            ]
        for rid in ids:
            self.advance(rid)
