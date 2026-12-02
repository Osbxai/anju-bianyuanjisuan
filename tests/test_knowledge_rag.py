import unittest
from pathlib import Path

from device_agent.capabilities import Capabilities
from device_agent.device_service import DeviceService
from device_agent.knowledge_rag import KnowledgeRAG


class KnowledgeRAGTest(unittest.TestCase):
    def test_search_retrieves_fall_and_smoke_protocols(self):
        rag = KnowledgeRAG(Path(__file__).resolve().parents[1] / "knowledge")
        fall = rag.search("老人疑似跌倒怎么处置")
        self.assertEqual(fall["retrievalMode"], "lexical")
        self.assertTrue(any(item["id"] == "KB-FALL-01" for item in fall["matches"]))

        smoke = rag.search("烟雾报警撤离", top_k=2)
        self.assertTrue(any(item["id"] == "KB-SMOKE-01" for item in smoke["matches"]))

    def test_capability_executes_search_knowledge(self):
        service = DeviceService(":memory:")
        self.addCleanup(service.db.close)
        service.create_product(
            {
                "id": "p-rag",
                "deviceSpec": {
                    "name": "rag",
                    "description": "rag",
                    "commands": {},
                    "properties": {},
                    "events": {},
                },
            }
        )
        service.register("p-rag", {"id": "d-rag"})
        caps = Capabilities(service)
        names = {tool["function"]["name"] for tool in caps.catalog()}
        self.assertIn("search_knowledge", names)
        result = caps.execute(
            "search_knowledge", {"query": "失败降级 local_fallback"}, "p-rag", "d-rag", "k1", None
        )
        self.assertTrue(any("local_fallback" in item["content"] for item in result["matches"]))


if __name__ == "__main__":
    unittest.main()
