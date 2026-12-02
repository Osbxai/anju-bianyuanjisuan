"""Feishu long-connection event intake. Chat bindings grant device access explicitly."""

import asyncio
import json
import logging
import os
import threading
from concurrent.futures import ThreadPoolExecutor

from device_agent.device_service import ServiceError


class MessageDispatcher:
    """Keep slow model and HTTP work off the SDK's WebSocket event loop."""

    def __init__(self, process, stop, on_error=None, capacity=64):
        self.process, self.stop, self.on_error = process, stop, on_error
        self.pending = threading.BoundedSemaphore(capacity)
        self.executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="feishu-message")

    def submit(self, message):
        if self.stop.is_set():
            return
        if not self.pending.acquire(blocking=False):
            raise ServiceError("FEISHU_BUSY", "Feishu message queue is full", 503)

        def work():
            if not self.stop.is_set():
                try:
                    self.process(message)
                except Exception as exc:
                    if self.on_error:
                        self.on_error(exc)

        try:
            future = self.executor.submit(work)
        except RuntimeError:
            self.pending.release()
            if not self.stop.is_set():
                raise
            return
        future.add_done_callback(lambda _: self.pending.release())
        return future

    def close(self):
        self.stop.set()
        self.executor.shutdown(wait=True, cancel_futures=True)


def validate_bindings(bindings):
    if not isinstance(bindings, dict) or any(
        not isinstance(chat, str)
        or not chat
        or not isinstance(scope, list)
        or len(scope) != 2
        or any(not isinstance(value, str) or not value for value in scope)
        for chat, scope in bindings.items()
    ):
        raise ValueError("Invalid Feishu bindings")
    return bindings


def initialize(service):
    with service.lock, service.db:
        service.db.execute(
            "CREATE TABLE IF NOT EXISTS feishu_messages(id TEXT PRIMARY KEY,status TEXT,result TEXT,delivery TEXT NOT NULL DEFAULT 'legacy')"
        )
        columns = {row[1] for row in service.db.execute("PRAGMA table_info(feishu_messages)")}
        if "delivery" not in columns:
            service.db.execute(
                "ALTER TABLE feishu_messages ADD COLUMN delivery TEXT NOT NULL DEFAULT 'legacy'"
            )
        service.db.execute("UPDATE feishu_messages SET delivery='failed' WHERE delivery='sending'")
        service.db.execute(
            "UPDATE feishu_messages SET status='failed',result='任务因重启中断，请重新提交。',delivery='failed' WHERE status='running'"
        )


def handle_message(service, agent, bindings, message, reply, cancel=None):
    metrics = getattr(agent, "channels", None)
    if metrics:
        metrics.received("im")
    if (
        (cancel is not None and cancel.is_set())
        or message.message_type != "text"
        or message.chat_id not in bindings
    ):
        return "ignored"
    try:
        text = json.loads(message.content).get("text", "")
    except (ValueError, TypeError, AttributeError):
        return "ignored"
    if not isinstance(text, str) or not 0 < len(text) <= 8000:
        return "ignored"
    with service.lock, service.db:
        existing = service.db.execute(
            "SELECT status,result,delivery FROM feishu_messages WHERE id=?", (message.message_id,)
        ).fetchone()
        if existing:
            if existing["delivery"] not in ("failed", "pending") or existing["status"] == "running":
                return existing["status"]
            status, answer = existing["status"], existing["result"]
        else:
            service.db.execute(
                "INSERT INTO feishu_messages(id,status,result,delivery) VALUES(?,'running',NULL,'pending')",
                (message.message_id,),
            )
    if not existing:
        try:
            pid, did = bindings[message.chat_id]
            events = list(
                agent.turn(
                    pid,
                    did,
                    text,
                    session_id="feishu-" + message.chat_id,
                    allowed_tools={"inspect_device", "use_command", "log_event"},
                    cancel=cancel,
                )
            )
            if not events or events[-1].get("type") != "complete":
                raise ServiceError("AGENT_FAILED", "No completed answer")
            answer, status = events[-1]["content"], "completed"
        except Exception as exc:
            answer, status = "处理失败：" + getattr(exc, "code", "AGENT_FAILED"), "failed"
            if metrics:
                metrics.failure("im")
        with service.lock, service.db:
            service.db.execute(
                "UPDATE feishu_messages SET status=?,result=? WHERE id=?",
                (status, answer, message.message_id),
            )
    if cancel is not None and cancel.is_set():
        return status
    with service.lock, service.db:
        claimed = service.db.execute(
            "UPDATE feishu_messages SET delivery='sending' WHERE id=? AND delivery IN ('pending','failed')",
            (message.message_id,),
        ).rowcount
    if not claimed:
        return status
    try:
        reply(message.message_id, answer)
    except Exception:
        with service.lock, service.db:
            service.db.execute(
                "UPDATE feishu_messages SET delivery='failed' WHERE id=?", (message.message_id,)
            )
        if metrics:
            metrics.failure("im")
        raise ServiceError(
            "FEISHU_REPLY_FAILED", "Feishu delivery failed; cached reply can be retried", 502
        )
    with service.lock, service.db:
        service.db.execute(
            "UPDATE feishu_messages SET delivery='sent' WHERE id=?", (message.message_id,)
        )
    return status


def run(service, agent, stop=None, logger=None):
    stop = stop or threading.Event()
    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)
    import lark_oapi as lark
    import lark_oapi.ws.client as ws_module
    from lark_oapi.api.im.v1 import ReplyMessageRequest, ReplyMessageRequestBody

    class SafeSdkLog(logging.Handler):
        def emit(self, record):
            if logger and not stop.is_set():
                logger.write("IM", "Feishu transport event", "warn", {"code": "FEISHU_TRANSPORT"})

    sdk_logger = ws_module.logger
    previous_handlers = list(sdk_logger.handlers)
    sdk_logger.handlers = [SafeSdkLog()]
    sdk_logger.propagate = False
    loop.set_exception_handler(
        lambda *_: None if stop.is_set() else sdk_logger.error("Feishu task failed")
    )

    bindings = validate_bindings(json.loads(os.environ.get("FEISHU_CHAT_BINDINGS", "{}")))
    initialize(service)
    client = (
        lark.Client.builder()
        .app_id(os.environ["FEISHU_APP_ID"])
        .app_secret(os.environ["FEISHU_APP_SECRET"])
        .timeout(15)
        .build()
    )

    def reply(message_id, answer):
        request = (
            ReplyMessageRequest.builder()
            .message_id(message_id)
            .request_body(
                ReplyMessageRequestBody.builder()
                .msg_type("text")
                .content(json.dumps({"text": answer[:4000]}))
                .build()
            )
            .build()
        )
        response = client.im.v1.message.reply(request)
        if not response.success():
            raise ServiceError("FEISHU_REPLY_FAILED", "Feishu rejected reply", 502)

    def failed(exc):
        if logger:
            logger.write(
                "IM", "Feishu message processing failed", "warn",
                {"code": getattr(exc, "code", "FEISHU_MESSAGE_FAILED")},
            )

    dispatcher = MessageDispatcher(
        lambda message: handle_message(service, agent, bindings, message, reply, cancel=stop),
        stop,
        failed,
    )

    def receive(data):
        dispatcher.submit(data.event.message)

    handler = (
        lark.EventDispatcherHandler.builder("", "")
        .register_p2_im_message_receive_v1(receive)
        .build()
    )
    client = lark.ws.Client(
        os.environ["FEISHU_APP_ID"],
        os.environ["FEISHU_APP_SECRET"],
        event_handler=handler,
        log_level=lark.LogLevel.ERROR,
    )
    # The official SDK's synchronous start uses a module-level event loop.
    # Keep that loop owned by this single dedicated channel thread.
    ws_module.loop = loop

    def stop_connection():
        stop.wait()
        if loop.is_closed() or not loop.is_running():
            return
        client._auto_reconnect = False
        future = asyncio.run_coroutine_threadsafe(client._disconnect(), loop)
        try:
            future.result(timeout=6)
        except Exception:
            future.cancel()
        if not loop.is_closed() and loop.is_running():
            loop.call_soon_threadsafe(loop.stop)

    watcher = threading.Thread(target=stop_connection, daemon=True)
    watcher.start()
    try:
        client.start()
    except RuntimeError:
        if not stop.is_set():
            raise
    finally:
        stop.set()
        watcher.join(7)
        dispatcher.close()
        pending = asyncio.all_tasks(loop)
        for task in pending:
            task.cancel()
        loop.run_until_complete(asyncio.gather(*pending, return_exceptions=True))
        loop.close()
        sdk_logger.handlers = previous_handlers
