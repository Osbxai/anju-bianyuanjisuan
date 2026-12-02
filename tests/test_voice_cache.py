import tempfile
import unittest
from pathlib import Path

from device_agent.config import RuntimeConfigStore, public_config
from device_agent.voice_cache import VoiceCache, cacheable_status_query


class VoiceCacheTests(unittest.TestCase):
    def test_lexical_cache_scope_expiry_and_audio_memory_bound(self):
        clock = [0]
        cache = VoiceCache(ttl=60, max_bytes=20, clock=lambda: clock[0])
        cache.put("scope", "abcdef", "reply", [bytes(2)])
        hit = cache.get(
            "scope", "abcde", lambda _: self.fail("Lexical hit must not use remote embeddings")
        )
        self.assertEqual(hit["match"], "lexical")
        self.assertIsNone(cache.get("other-user", "abcdef"))
        self.assertIsNone(cache.put("scope", "too large", "reply", [bytes(30)]))
        clock[0] = 61
        self.assertIsNone(cache.get("scope", "abcdef"))

    def test_semantic_threshold_and_ambiguity_margin_fail_closed(self):
        cache = VoiceCache()
        cache.put("scope", "aaaaaaaa", "first", [bytes(2)], vector=[1, 0])
        cache.put("scope", "bbbbbbbb", "second", [bytes(2)], vector=[0, 1])
        hit = cache.get("scope", "cccccccc", lambda _: [1, 0])
        self.assertEqual((hit["match"], hit["text"]), ("semantic", "first"))
        self.assertIsNone(cache.get("scope", "cccccccc", lambda _: [1, 1]))
        cache.put("scope", "dddddddd", "ambiguous", [bytes(2)], vector=[1, 0.01])
        self.assertIsNone(cache.get("scope", "cccccccc", lambda _: [1, 0]))
        self.assertIsNone(cache.get("scope", "cccccccc", lambda _: [0, 0]))
        self.assertIsNone(
            cache.get("scope", "cccccccc", lambda _: (_ for _ in ()).throw(TimeoutError()))
        )

    def test_effects_negation_and_other_room_queries_cannot_use_read_only_cache(self):
        for prompt in ["请检查设备状态。", "請檢查設備狀態", "查看当前虚拟设备状态", "设备状态查询"]:
            self.assertTrue(cacheable_status_query(prompt), prompt)
        for prompt in [
            "不要检查设备状态",
            "不要设备状态查询",
            "检查设备状态并开灯",
            "查看卧室设备状态",
            "设置设备状态",
        ]:
            self.assertFalse(cacheable_status_query(prompt), prompt)

    def test_nested_secret_mask_merge_does_not_replace_credentials_or_mask_token_limits(self):
        with tempfile.TemporaryDirectory() as temp:
            store = RuntimeConfigStore(temp)
            store.update(
                {
                    "voice": {
                        "embedding": {
                            "baseUrl": "https://example.invalid",
                            "model": "fixture",
                            "apiKey": "private-embedding-key",
                        }
                    },
                    "models": {"agent": {"maxTokens": 1000, "apiKey": "private-model-key"}},
                },
                store.read()["revision"],
            )
            store.update(
                {"voice": {"embedding": {"apiKey": "***"}}, "models": {"agent": {"apiKey": "***"}}},
                store.read()["revision"],
            )
            self.assertEqual(
                store.snapshot()["voice"]["embedding"]["apiKey"], "private-embedding-key"
            )
            self.assertEqual(store.snapshot()["models"]["agent"]["apiKey"], "private-model-key")
            self.assertEqual(public_config(store.snapshot())["models"]["agent"]["maxTokens"], 1000)
            self.assertNotIn(
                "private-embedding-key", Path(temp, "config.json").read_text(encoding="utf-8")
            )
            store.update({"voice": {"embedding": {"apiKey": None}}}, store.read()["revision"])
            self.assertNotIn("apiKey", store.snapshot()["voice"]["embedding"])

    def test_invalid_or_overflowing_embedding_vectors_fail_closed(self):
        from device_agent.voice_cache import unit_vector

        for values in [
            [10**1000],
            [float("inf")],
            [float("nan")],
            [True],
            [0, 0],
            [1e308, 1e308],
            None,
        ]:
            self.assertIsNone(unit_vector(values))

    def test_status_cache_invalidates_for_state_policy_user_and_configuration_changes(self):
        from types import SimpleNamespace

        from device_agent.auth import Sessions
        from device_agent.device_service import DeviceService
        from device_agent.voice_channel import VoiceChannel

        service = DeviceService(":memory:")
        self.addCleanup(service.db.close)
        service.create_product(
            {
                "id": "p",
                "deviceSpec": {
                    "name": "p",
                    "description": "",
                    "commands": {},
                    "properties": {},
                    "events": {},
                },
            }
        )
        service.register("p", {"id": "d"})
        sessions = Sessions(service)
        token = sessions.login("student", "temporary-password", enroll=True)
        config = {"voice": {"cacheEnabled": True}}
        channel = VoiceChannel(service, SimpleNamespace(configuration=lambda: config), set())
        data = {"productId": "p", "deviceId": "d", "text": "检查设备状态"}
        original = channel.cache_context(data, token)
        self.assertEqual(original, channel.cache_context(data, token))
        self.assertNotEqual(original, channel.cache_context(data, token + "-different"))
        service.update_device("p", "d", {"metadata": {"changed": True}})
        self.assertNotEqual(original, channel.cache_context(data, token))
        original = channel.cache_context(data, token)
        config["permissions"] = {"tools": []}
        self.assertNotEqual(original, channel.cache_context(data, token))
        config.pop("permissions")
        service.set_product_policy("p", {"toolNames": []})
        self.assertNotEqual(original, channel.cache_context(data, token))
        config["voice"]["cacheEnabled"] = False
        self.assertIsNone(channel.cache_context(data, token))
        config["voice"]["cacheEnabled"] = True
        self.assertIsNone(channel.cache_context({**data, "text": "检查设备状态并开灯"}, token))
