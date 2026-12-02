"""PostgreSQL worker with lease renewal and cancellation before device effects."""

from contextlib import nullcontext, ExitStack
from pathlib import Path

import threading
import time
from uuid import uuid4

from device_agent.device_service import ServiceError


class CloudWorker:
    def __init__(self, store, agent, identity=None):
        self.store, self.agent = store, agent
        self.identity = identity or uuid4().hex

    def once(self):
        run = self.store.claim(self.identity)
        if run is None:
            return False
        cancelled = threading.Event()
        finished = threading.Event()

        def renew():
            while not finished.wait(10):
                try:
                    if not self.store.renew(run["id"], self.identity):
                        cancelled.set()
                        return
                    self.store.heartbeat(self.identity, "cloud-worker")
                except Exception:
                    cancelled.set()
                    return

        lease = threading.Thread(target=renew, daemon=True)
        lease.start()
        try:
            payload = run["payload"]
            pinned = (self.agent.service.pinned_product(payload["productId"], payload["deviceSpec"])
                      if "deviceSpec" in payload else nullcontext())
            with ExitStack() as contexts:
                contexts.enter_context(pinned)
                if "configurationSnapshot" in payload:
                    from device_agent.config import RuntimeConfigStore
                    service = self.agent.service
                    settings = RuntimeConfigStore(Path(service.path).parent if service.path != ":memory:" else None)
                    snapshot = settings._secrets(payload["configurationSnapshot"], False)
                    contexts.enter_context(self.agent.pinned_configuration(snapshot))
                if "productPolicy" in payload:
                    contexts.enter_context(self.agent.service.pinned_policy(payload["productId"], payload["productPolicy"]))
                events = list(self.agent.turn(
                    payload["productId"], payload["deviceId"], payload["message"],
                    session_id="cloud-" + run["id"], cancel=cancelled,
                ))
            result = {"events": events, "configRevision": run["config_revision"]}
            success = True
        except Exception as exc:
            result = {
                "code": getattr(exc, "code", "WORKER_FAILED"),
                "configRevision": run["config_revision"],
            }
            success = False
        finally:
            finished.set()
            lease.join()
        if cancelled.is_set():
            return True
        try:
            self.store.settle(run["id"], self.identity, result, success)
        except ServiceError as exc:
            if exc.code != "LEASE_LOST":
                raise
        return True

    def serve(self, stop):
        cleanup_at = 0.0
        while not stop.is_set():
            self.store.heartbeat(self.identity, "cloud-worker")
            self.store.reconcile()
            if time.monotonic() >= cleanup_at:
                self.store.cleanup()
                cleanup_at = time.monotonic() + 60
            if not self.once():
                stop.wait(1)
