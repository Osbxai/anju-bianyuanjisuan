import unittest

from device_agent.device_service import DeviceService


class CatalogTests(unittest.TestCase):
    def test_versions_are_immutable_and_tag_pages_are_scoped(self):
        service = DeviceService(":memory:")
        self.addCleanup(service.db.close)
        spec = {
            "name": "Original",
            "description": "",
            "commands": {},
            "properties": {},
            "events": {},
        }
        service.create_product({"id": "p", "deviceSpec": spec})
        for name in ["a", "b", "c"]:
            service.register("p", {"id": name})
        service.publish_product("p")
        service.update_product("p", {"deviceSpec": {**spec, "name": "Changed"}})
        self.assertEqual(service.versions("p")[0]["deviceSpec"]["name"], "Original")
        self.assertEqual(service.product_info("p")["lifecycleStatus"], "developing")
        service.publish_product("p")
        self.assertEqual(service.product_info("p")["version"], 2)
        service.set_tags("p", "a", ["卧室"])
        service.set_tags("p", "c", ["卧室"])
        first = service.device_page("p", 1, tag="卧室")
        second = service.device_page("p", 1, after=first["nextCursor"], tag="卧室")
        self.assertEqual([first["devices"][0]["id"], second["devices"][0]["id"]], ["a", "c"])
        service.delete_product("p")
        self.assertEqual(
            service.db.execute("SELECT count(*) FROM product_versions").fetchone()[0], 0
        )
        self.assertEqual(service.db.execute("SELECT count(*) FROM device_tags").fetchone()[0], 0)
