import threading
import unittest
from types import SimpleNamespace

from device_agent.automation import Automation
from device_agent.device_service import DeviceService
from device_agent.metrics import ChannelMetrics
from device_agent.mqtt_chat import MqttChat
from device_agent.mqtt_provider import MqttProvider


class ChannelMetricTests(unittest.TestCase):
    def test_fixed_series_and_thread_safe_counts(self):
        metrics = ChannelMetrics()

        def count():
            for _ in range(100):
                metrics.received("http")

        workers = [threading.Thread(target=count) for _ in range(4)]
        for worker in workers:
            worker.start()
        for worker in workers:
            worker.join()
        metrics.failure("http")
        rendered = metrics.render().decode()
        self.assertIn("device_agent_http_total 400\n", rendered)
        self.assertIn("device_agent_http_failed_total 1\n", rendered)
        self.assertNotIn("deviceId", rendered)
        self.assertNotIn("sessionId", rendered)
        for channel in metrics.channels:
            self.assertIn("device_agent_" + channel + "_failed_total ", rendered)

    def test_invalid_mqtt_payloads_increment_real_channel_failure_counter(self):
        service = DeviceService(":memory:")
        self.addCleanup(service.db.close)
        metrics = ChannelMetrics()
        agent = SimpleNamespace(channels=metrics)
        client = SimpleNamespace()
        provider = MqttProvider(service, client, Automation(service, None, agent))
        self.assertTrue(provider.receive("v1/unknown/d/telemetry", "{invalid"))
        chat = MqttChat(service, client, agent)
        self.assertTrue(chat.receive("device-agent/p/in", "{invalid"))
        text = metrics.render().decode()
        self.assertIn("device_agent_mqtt_total 2\n", text)
        self.assertIn("device_agent_mqtt_failed_total 2\n", text)
