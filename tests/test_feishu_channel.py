import unittest
import threading
from types import SimpleNamespace
from unittest.mock import Mock

from device_agent.device_service import DeviceService, ServiceError
from device_agent.feishu_channel import MessageDispatcher, handle_message, initialize, validate_bindings


class FeishuTests(unittest.TestCase):
    def test_slow_message_does_not_block_intake_and_queue_is_bounded(self):
        entered, release, stop = threading.Event(), threading.Event(), threading.Event()

        def slow(_):
            entered.set()
            release.wait(2)

        dispatcher = MessageDispatcher(slow, stop, capacity=1)
        try:
            future = dispatcher.submit("first")
            self.assertTrue(entered.wait(1))
            self.assertFalse(future.done())
            with self.assertRaises(ServiceError) as caught:
                dispatcher.submit("second")
            self.assertEqual(caught.exception.code, "FEISHU_BUSY")
            release.set()
            future.result(1)
        finally:
            release.set()
            dispatcher.close()
        self.assertIsNone(dispatcher.submit("stopped"))

    def setUp(self):
        self.service = DeviceService(":memory:")
        self.addCleanup(self.service.db.close)
        initialize(self.service)
        self.agent = Mock()
        self.agent.turn.return_value = iter([{"type": "complete", "content": "read-only answer"}])
        self.message = SimpleNamespace(
            message_id="m1", chat_id="bound", message_type="text", content='{"text":"设备状态查询"}'
        )
        self.bindings = {"bound": ["p", "d"]}

    def test_binding_validation_and_unbound_messages_have_no_effects(self):
        for value in [[], {"a": []}, {"a": ["p", 1]}, {"": ["p", "d"]}]:
            with self.assertRaises(ValueError):
                validate_bindings(value)
        self.assertEqual(validate_bindings(self.bindings), self.bindings)
        self.message.chat_id = "other"
        reply = Mock()
        self.assertEqual(
            handle_message(self.service, self.agent, self.bindings, self.message, reply), "ignored"
        )
        self.agent.turn.assert_not_called()
        reply.assert_not_called()

    def test_duplicate_messages_do_not_repeat_model_or_delivery(self):
        reply = Mock()
        for _ in range(2):
            self.assertEqual(
                handle_message(self.service, self.agent, self.bindings, self.message, reply),
                "completed",
            )
        self.agent.turn.assert_called_once()
        reply.assert_called_once_with("m1", "read-only answer")
        self.assertEqual(
            self.service.db.execute("SELECT delivery FROM feishu_messages").fetchone()[0], "sent"
        )

    def test_delivery_retry_reuses_answer_without_repeating_device_effects(self):
        reply = Mock(side_effect=[OSError("offline"), None])
        with self.assertRaises(ServiceError):
            handle_message(self.service, self.agent, self.bindings, self.message, reply)
        self.assertEqual(
            self.service.db.execute("SELECT delivery FROM feishu_messages").fetchone()[0], "failed"
        )
        handle_message(self.service, self.agent, self.bindings, self.message, reply)
        self.agent.turn.assert_called_once()
        self.assertEqual(reply.call_count, 2)

    def test_restart_recovers_running_state_without_reexecuting_effects(self):
        self.service.db.execute("INSERT INTO feishu_messages VALUES('m1','running',NULL,'pending')")
        initialize(self.service)
        reply = Mock()
        self.assertEqual(
            handle_message(self.service, self.agent, self.bindings, self.message, reply), "failed"
        )
        self.agent.turn.assert_not_called()
        self.assertIn("重启", reply.call_args.args[1])
