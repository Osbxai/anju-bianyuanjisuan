"""Versioned deployment capabilities with dependency-cycle isolation."""

import hashlib
import json
import re
from graphlib import CycleError, TopologicalSorter

from device_agent.device_service import ServiceError


def validate(manifest):
    if not isinstance(manifest, dict) or manifest.get("version") != 1:
        raise ServiceError("INVALID_MANIFEST", "Expected manifest version 1")
    features = manifest.get("features")
    if not isinstance(features, list) or len(features) > 100:
        raise ServiceError("INVALID_MANIFEST", "Expected at most 100 features")
    indexed = {}
    for feature in features:
        if not isinstance(feature, dict):
            raise ServiceError("INVALID_MANIFEST", "Feature must be an object")
        name = feature.get("name")
        deps = feature.get("requires", [])
        if (
            not isinstance(name, str)
            or not re.fullmatch("[a-z][a-z0-9._:-]{0,63}", name)
            or name in indexed
            or type(feature.get("enabled")) is not bool
            or not isinstance(deps, list)
            or any(not isinstance(d, str) for d in deps)
        ):
            raise ServiceError("INVALID_MANIFEST", "Invalid capability")
        indexed[name] = dict(feature)
    if any(d not in indexed for f in indexed.values() for d in f.get("requires", [])):
        raise ServiceError("INVALID_MANIFEST", "Unknown dependency")
    graph = {name: set(f.get("requires", [])) for name, f in indexed.items()}
    cyclic = set()
    remaining = dict(graph)
    while remaining:
        sorter = TopologicalSorter(remaining)
        try:
            sorter.prepare()
            break
        except CycleError as exc:
            members = set(exc.args[1])
            cyclic.update(members)
            remaining = {k: v - members for k, v in remaining.items() if k not in members}
    for name in cyclic:
        indexed[name].update(enabled=False, reason="dependency_cycle")
    changed = True
    while changed:
        changed = False
        for feature in indexed.values():
            if feature["enabled"] and any(
                not indexed[d]["enabled"] for d in feature.get("requires", [])
            ):
                feature.update(enabled=False, reason="dependency_disabled")
                changed = True
    return {"version": 1, "features": list(indexed.values())}


class Admission:
    def __init__(self, service):
        self.service = service
        with service.lock, service.db:
            service.db.execute(
                "CREATE TABLE IF NOT EXISTS deployment_manifest(id INTEGER PRIMARY KEY,revision INTEGER,body TEXT)"
            )
            default = {
                "version": 1,
                "features": [
                    {"name": "cloud-runs", "enabled": True},
                    {"name": "mqtt-operations", "enabled": True},
                ],
            }
            service.db.execute(
                "INSERT OR IGNORE INTO deployment_manifest VALUES(1,1,?)", (json.dumps(default),)
            )

    def get(self):
        with self.service.lock:
            row = self.service.db.execute(
                "SELECT revision,body FROM deployment_manifest WHERE id=1"
            ).fetchone()
        data = validate(json.loads(row["body"]))
        return {
            **data,
            "revision": row["revision"],
            "digest": hashlib.sha256(row["body"].encode()).hexdigest(),
        }

    def update(self, data, revision):
        validated = validate(data)
        with self.service.lock, self.service.db:
            changed = self.service.db.execute(
                "UPDATE deployment_manifest SET body=?,revision=revision+1 WHERE id=1 AND revision=?",
                (json.dumps(validated, sort_keys=True), revision),
            ).rowcount
            if not changed:
                raise ServiceError("REVISION_CONFLICT", "Reload manifest before updating", 409)
        return self.get()

    def require(self, name):
        snapshot = self.get()
        if not any(f["name"] == name and f["enabled"] for f in snapshot["features"]):
            raise ServiceError(
                "CAPABILITY_DISABLED",
                json.dumps(
                    {
                        "feature": name,
                        "revision": snapshot["revision"],
                        "digest": snapshot["digest"],
                    }
                ),
                403,
            )
        return snapshot
