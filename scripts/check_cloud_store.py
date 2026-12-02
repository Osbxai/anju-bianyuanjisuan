"""Verify real PostgreSQL concurrency, frozen configuration and lease fencing."""

import os
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from uuid import uuid4

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from device_agent.cloud_store import CloudStore
from device_agent.device_service import ServiceError


def main():
    store = CloudStore(os.environ["DATABASE_URL"], 4)
    try:
        key = uuid4().hex
        run = store.enqueue(key, {"prompt": "inspect"}, "revision-1")
        assert store.enqueue(key, {"prompt": "inspect"}, "revision-1")["id"] == run["id"]
        try:
            store.enqueue(key, {"prompt": "switch"}, "revision-1")
        except ServiceError:
            pass
        else:
            raise AssertionError("Conflicting idempotency key accepted")
        with ThreadPoolExecutor(2) as pool:
            claims = list(pool.map(store.claim, ["worker-one", "worker-two"]))
        owned = [r for r in claims if r and r["id"] == run["id"]]
        assert len(owned) == 1
        winner = owned[0]
        assert winner["config_revision"] == "revision-1"
        assert store.renew(run["id"], winner["owner"])
        with store.pool.connection() as db:
            db.execute(
                "UPDATE cloud_runs SET lease_until=now()-interval '1 second' WHERE id=%s",
                (run["id"],),
            )
        assert store.reconcile() >= 1
        try:
            store.settle(run["id"], winner["owner"], {}, True)
        except ServiceError:
            pass
        else:
            raise AssertionError("Expired worker settled run")
        from device_agent.cloud_api import CloudApi
        from device_agent.cloud_worker import CloudWorker
        from device_agent.device_service import DeviceService

        devices = DeviceService(":memory:")
        try:
            devices.create_product(
                {
                    "id": "p",
                    "deviceSpec": {
                        "name": "Care",
                        "description": "",
                        "commands": {},
                        "properties": {},
                        "events": {},
                    },
                }
            )
            devices.register("p", {"id": "d"})
            api = CloudApi(store, devices)
            request_key = uuid4().hex
            submitted = api.submit(
                {"productId": "p", "deviceId": "d", "message": "inspect"}, request_key
            )

            repeated = api.submit({"productId":"p","deviceId":"d","message":"inspect"}, request_key)
            assert repeated["id"] == submitted["id"], "Encrypted snapshot must preserve idempotency"

            class Agent:
                service = devices

                def pinned_configuration(self, snapshot):
                    from contextlib import nullcontext
                    return nullcontext()

                def turn(self, *args, **kwargs):
                    yield {"type": "complete", "content": "reviewed"}

            assert CloudWorker(store, Agent(), "integration-worker").once()
            completed = store.get(submitted["id"])
            assert (
                completed["status"] == "completed"
                and completed["result"]["events"][-1]["content"] == "reviewed"
            )
        finally:
            devices.db.close()
        print(
            "PASS: PostgreSQL idempotency, concurrent claims, pinned revision, renewal, reconciliation and fencing"
        )
    finally:
        store.close()


if __name__ == "__main__":
    main()
