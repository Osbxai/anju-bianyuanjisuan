import unittest
from unittest.mock import Mock

from device_agent.device_service import DeviceService
from device_agent.telegram_channel import TelegramChannel


class TelegramTests(unittest.TestCase):
    def test_binding_deduplication_and_reply(self):
        service = DeviceService(":memory:")
        self.addCleanup(service.db.close)
        agent = Mock()
        agent.turn.return_value = iter([{"type": "complete", "content": "done"}])
        transport = Mock()
        channel = TelegramChannel(service, agent, "test", {"12": ("home", "lamp")}, transport)
        update = {"update_id": 1, "message": {"chat": {"id": 12}, "text": "inspect"}}
        self.assertEqual(channel.handle(update), "completed")
        self.assertEqual(channel.handle(update), "completed")
        agent.turn.assert_called_once()
        transport.assert_called_once_with("sendMessage", {"chat_id": "12", "text": "done"})
        channel.handle({"update_id": 2, "message": {"chat": {"id": 99}, "text": "switch"}})
        agent.turn.assert_called_once()
