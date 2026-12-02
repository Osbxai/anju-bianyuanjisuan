import io
import json
import unittest
from unittest.mock import patch

from device_agent.agent_runtime import CompatibleModel
from device_agent.device_service import ServiceError


def frame(delta=None, finish=None):
    return (
        "data: "
        + json.dumps({"choices": [{"delta": delta or {}, "finish_reason": finish}]})
        + "\n\n"
    ).encode()


class ModelStreamTests(unittest.TestCase):
    def test_text_is_emitted_before_completion_and_tool_arguments_assemble(self):
        wire = (
            frame({"content": "hello"})
            + frame(
                {
                    "tool_calls": [
                        {
                            "index": 0,
                            "id": "call",
                            "function": {"name": "power", "arguments": '{"on":'},
                        }
                    ]
                }
            )
            + frame(
                {"tool_calls": [{"index": 0, "function": {"arguments": "true}"}}]}, "tool_calls"
            )
            + b"data: [DONE]\n\n"
        )
        with (
            patch.dict(
                "os.environ",
                {"AGENT_MODEL_BASE_URL": "https://example.invalid", "AGENT_MODEL_NAME": "test"},
            ),
            patch("device_agent.agent_runtime.load_local_env"),
            patch("urllib.request.urlopen", return_value=io.BytesIO(wire)),
        ):
            events = list(CompatibleModel().events([], []))
        self.assertEqual(events[0], {"type": "text_delta", "text": "hello"})
        self.assertEqual(
            events[-1]["message"]["tool_calls"][0]["function"]["arguments"], '{"on":true}'
        )

    def test_missing_completion_or_truncation_never_yields_executable_answer(self):
        for wire, expected in [
            (frame({"content": "partial"}), "MODEL_STREAM_INCOMPLETE"),
            (frame({}, "length"), "MODEL_OUTPUT_TRUNCATED"),
        ]:
            with (
                patch.dict(
                    "os.environ",
                    {"AGENT_MODEL_BASE_URL": "https://example.invalid", "AGENT_MODEL_NAME": "test"},
                ),
                patch("device_agent.agent_runtime.load_local_env"),
                patch("urllib.request.urlopen", return_value=io.BytesIO(wire)),
            ):
                with self.assertRaises(ServiceError) as error:
                    list(CompatibleModel().events([], []))
                self.assertEqual(error.exception.code, expected)

    def test_final_usage_chunk_preserves_request_id_for_accounting(self):
        from unittest.mock import Mock

        first = {
            "id": "provider-request",
            "model": "reported-model",
            "choices": [{"delta": {"content": "done"}, "finish_reason": "stop"}],
        }
        last = {
            "id": "provider-request",
            "choices": [],
            "usage": {"prompt_tokens": 12, "completion_tokens": 3},
        }
        wire = (
            b"".join(("data: " + json.dumps(chunk) + "\n\n").encode() for chunk in (first, last))
            + b"data: [DONE]\n\n"
        )
        ledger = Mock()
        with (
            patch.dict(
                "os.environ",
                {"AGENT_MODEL_BASE_URL": "https://example.invalid", "AGENT_MODEL_NAME": "test"},
            ),
            patch("device_agent.agent_runtime.load_local_env"),
            patch("urllib.request.urlopen", return_value=io.BytesIO(wire)),
        ):
            list(CompatibleModel(ledger).events([], []))
        self.assertEqual(ledger.record.call_args.args[2]["id"], "provider-request")
        self.assertEqual(ledger.record.call_args.args[2]["usage"]["prompt_tokens"], 12)

    def test_interrupt_unblocks_a_stream_waiting_for_the_provider(self):
        import threading
        import time
        from concurrent.futures import ThreadPoolExecutor
        from http.server import BaseHTTPRequestHandler, HTTPServer

        release = threading.Event()

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                self.rfile.read(int(self.headers["Content-Length"]))
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.end_headers()
                self.wfile.write(frame({"content": "first"}))
                self.wfile.flush()
                release.wait(3)

            def log_message(self, *args):
                pass

        server = HTTPServer(("127.0.0.1", 0), Handler)
        worker = threading.Thread(target=server.serve_forever)
        worker.start()
        cancel = threading.Event()
        try:
            with (
                patch.dict(
                    "os.environ",
                    {
                        "AGENT_MODEL_BASE_URL": "http://127.0.0.1:" + str(server.server_port),
                        "AGENT_MODEL_NAME": "test",
                    },
                ),
                patch("device_agent.agent_runtime.load_local_env"),
            ):
                events = CompatibleModel().events([], [], cancel)
                self.assertEqual(next(events)["text"], "first")
                with ThreadPoolExecutor(1) as pool:
                    pending = pool.submit(list, events)
                    started = time.monotonic()
                    cancel.set()
                    with self.assertRaises(ServiceError) as error:
                        pending.result(timeout=1)
                    self.assertEqual(error.exception.code, "SESSION_INTERRUPTED")
                    self.assertLess(time.monotonic() - started, 1)
        finally:
            release.set()
            server.shutdown()
            worker.join()
            server.server_close()
