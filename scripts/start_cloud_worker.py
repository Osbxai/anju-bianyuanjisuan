"""Start a PostgreSQL worker without an HTTP listener."""

import argparse
import os
import signal
import sys
import threading
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from device_agent.agent_runtime import AgentRuntime
from device_agent.cloud_store import CloudStore
from device_agent.cloud_worker import CloudWorker
from device_agent.config import load_local_env
from device_agent.device_service import DeviceService


REVIEW_TOOLS = frozenset({"inspect_device", "search_memory", "search_knowledge", "use_skill"})


def review_agent(agent):
    """Keep independently deployed workers read-only, including local knowledge retrieval."""
    original = agent.turn

    def scoped(*args, **kwargs):
        requested = kwargs.get("allowed_tools")
        kwargs["allowed_tools"] = (
            REVIEW_TOOLS if requested is None else REVIEW_TOOLS & set(requested)
        )
        return original(*args, **kwargs)

    agent.turn = scoped
    return agent


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--device-db", type=Path, required=True, help="Existing device registry for this worker"
    )
    args = parser.parse_args()
    load_local_env()
    if os.environ.get("DATABASE_DRIVER") != "postgres":
        parser.error("DATABASE_DRIVER must be postgres")
    if not args.device_db.is_file():
        parser.error("Device database must already exist")
    store = CloudStore(os.environ["DATABASE_URL"])
    devices = DeviceService(args.device_db)

    # This worker only permits evidence review until a distributed device provider is configured.
    def unavailable(command):
        raise RuntimeError("Distributed device provider unavailable")

    from device_agent.config import RuntimeConfigStore

    settings = RuntimeConfigStore(args.device_db.parent)
    agent = review_agent(
        AgentRuntime(devices, execute=unavailable, configuration=settings.snapshot)
    )
    stop = threading.Event()
    for sig in (signal.SIGINT, signal.SIGTERM):
        signal.signal(sig, lambda *_: stop.set())
    try:
        CloudWorker(store, agent).serve(stop)
    finally:
        store.close()
        devices.db.close()


if __name__ == "__main__":
    main()
