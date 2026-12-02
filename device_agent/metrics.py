"""Process-local model request metrics with bounded series cardinality."""

from contextlib import contextmanager
from threading import Lock
from time import monotonic


class ModelMetrics:
    bounds = (5, 10, 25, 50, 100, 250, 500, 1000)

    def __init__(self):
        self.lock = Lock()
        self.counts = dict(success=0, failure=0)
        self.inflight = 0
        self.buckets = [0] * len(self.bounds)
        self.total_ms = 0.0

    @contextmanager
    def request(self):
        start = monotonic()
        outcome = "failure"
        with self.lock:
            self.inflight += 1
        try:
            yield
            outcome = "success"
        finally:
            elapsed = (monotonic() - start) * 1000
            with self.lock:
                self.counts[outcome] += 1
                self.inflight -= 1
                self.total_ms += elapsed
                for index, bound in enumerate(self.bounds):
                    if elapsed <= bound:
                        self.buckets[index] += 1

    def render(self):
        prefix = "device_agent_model_"
        with self.lock:
            count = sum(self.counts.values())
            lines = [f"# TYPE {prefix}requests_total counter"]
            for outcome, value in self.counts.items():
                lines.append(f'{prefix}requests_total{{outcome="{outcome}"}} {value}')
            lines.extend(
                [
                    f"# TYPE {prefix}inflight gauge",
                    f"{prefix}inflight {self.inflight}",
                    f"# TYPE {prefix}duration_ms histogram",
                ]
            )
            for bound, value in zip(self.bounds, self.buckets):
                lines.append(f'{prefix}duration_ms_bucket{{le="{bound}"}} {value}')
            lines.extend(
                [
                    f'{prefix}duration_ms_bucket{{le="+Inf"}} {count}',
                    f"{prefix}duration_ms_count {count}",
                    f"{prefix}duration_ms_sum {self.total_ms:.3f}",
                ]
            )
        return ("\n".join(lines) + "\n").encode()


class ChannelMetrics:
    """Fixed channel series only: no device, user or session labels."""

    channels = ("http", "mqtt", "im", "a2a", "voice", "vision")

    def __init__(self):
        self.lock = Lock()
        self.counts = {channel: [0, 0] for channel in self.channels}

    def received(self, channel):
        with self.lock:
            self.counts[channel][0] += 1

    def failure(self, channel):
        with self.lock:
            self.counts[channel][1] += 1

    def render(self):
        with self.lock:
            lines = []
            for channel, (total, failed) in self.counts.items():
                for suffix, value in [("total", total), ("failed_total", failed)]:
                    name = "device_agent_" + channel + "_" + suffix
                    lines.extend(["# TYPE " + name + " counter", name + " " + str(value)])
            return ("\n".join(lines) + "\n").encode()
