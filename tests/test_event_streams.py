import json
import threading
import unittest

from device_agent.device_service import DeviceService, ServiceError
from device_api import handler_for


class BroadcastTests(unittest.TestCase):
    def test_journal_is_bounded_during_writes_before_periodic_cleanup(self):
        with self.s.db:
            self.s.db.executemany(
                "INSERT INTO broadcast_events(channel,body) VALUES('device',?)",
                [("{}",)] * 10005,
            )
        count, minimum, maximum = self.s.db.execute(
            "SELECT count(*),min(id),max(id) FROM broadcast_events"
        ).fetchone()
        self.assertEqual((count, maximum - minimum + 1), (10000, 10000))

    def test_expired_events_are_not_replayed_before_cleanup_runs(self):
        with self.s.db:
            self.s.db.execute(
                "INSERT INTO broadcast_events(channel,body,created) VALUES('device','{}',0)"
            )
        self.assertEqual(self.handler.broadcasts.read("device"), [])
        self.assertEqual(
            self.s.db.execute("SELECT count(*) FROM broadcast_events").fetchone()[0], 1
        )

    def setUp(self):
        self.service = DeviceService(":memory:")
        self.addCleanup(self.service.db.close)
        self.handler = handler_for(self.service)
        self.addCleanup(self.handler.streams.shutdown)
        self.s = self.service
        for pid in ("p", "other"):
            self.s.create_product(
                {
                    "id": pid,
                    "deviceSpec": {
                        "name": pid,
                        "description": "",
                        "commands": {},
                        "properties": {},
                        "events": {},
                    },
                }
            )
            self.s.register(pid, {"id": "d" if pid == "p" else "another"})

    def test_device_events_are_transactional_scoped_and_cursor_resumable(self):
        with self.s.db:
            for pid, did in (("p", "d"), ("other", "another")):
                self.s.db.execute(
                    "INSERT INTO device_events VALUES(?,?,?,?,?,?)",
                    (pid, pid, did, "telemetry", 100, json.dumps({"temperature": 21})),
                )
        journal = self.handler.broadcasts
        events = journal.read("device", product="p", device="d")
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0][1]["payload"]["temperature"], 21)
        self.assertEqual(journal.read("device", after=events[0][0], product="p"), [])
        with self.assertRaises(ServiceError):
            journal.read("device", device="d")
        self.s.delete_product("p")
        self.assertEqual(len(journal.read("device")), 1)

    def test_actual_http_routes_require_login_and_resume_without_duplicate_events(self):
        import http.client
        import secrets
        from http.server import ThreadingHTTPServer
        from types import SimpleNamespace
        from unittest.mock import Mock
        from urllib.parse import urlencode
        from device_agent.auth import protect
        from gateway import combined_handler
        from mqtt_dashboard import Monitor

        client = Mock()
        client.is_connected.return_value = False
        client.publish.return_value = SimpleNamespace(rc=0)
        handler = protect(combined_handler(self.s, Monitor(client)), self.s)
        handler.agent._model = lambda *_: {"content": "reviewed"}
        server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
        worker = threading.Thread(target=server.serve_forever)
        worker.start()
        cookie = ""

        def request(method, path, body=None, extra=None):
            connection = http.client.HTTPConnection("127.0.0.1", server.server_port, timeout=3)
            try:
                connection.request(method, path, body, {"Cookie": cookie, **(extra or {})})
                response = connection.getresponse()
                return response.status, response.getheader("Set-Cookie"), response.read()
            finally:
                connection.close()

        try:
            routes = [
                "/api/device-events/stream",
                "/api/agent-replies/events",
                "/api/timers/events",
            ]
            for route in routes:
                self.assertEqual(request("GET", route + "?once=1")[0], 401)
            status, header, _ = request(
                "POST",
                "/api/auth/setup",
                urlencode({"username": "test", "password": secrets.token_urlsafe(24)}),
            )
            self.assertEqual(status, 303)
            cookie = header.split(";", 1)[0]
            status, _, raw = request(
                "POST",
                "/api/chat",
                json.dumps(
                    {
                        "productId": "p",
                        "deviceIds": ["d"],
                        "sessionId": "alias",
                        "message": "inspect",
                        "stream": False,
                    }
                ),
            )
            self.assertEqual(status, 200)
            reply = json.loads(raw)
            self.assertEqual(
                (reply["content"], reply["text"], reply["sessionId"]),
                ("reviewed", "reviewed", "alias"),
            )
            for route in routes:
                self.assertEqual(request("GET", route + "?once=1")[0], 200)
            _, _, raw = request("GET", routes[1] + "?once=1&productId=p&deviceId=d")
            cursor = max(
                int(line[4:]) for line in raw.decode().splitlines() if line.startswith("id: ")
            )
            self.assertIn(b"agent_reply", raw)
            _, _, resumed = request(
                "GET", routes[1] + "?once=1", extra={"Last-Event-ID": str(cursor)}
            )
            self.assertEqual(resumed, b"")
            self.assertEqual(
                request("GET", routes[1] + "?once=1", extra={"Last-Event-ID": "-1"})[0], 400
            )
        finally:
            handler.broadcasts.closed.set()
            handler.streams.shutdown()
            server.shutdown()
            worker.join()
            server.server_close()

    def test_chat_aliases_and_broadcast_have_same_scope_and_do_not_repeat_model(self):
        called = []
        done = threading.Event()

        def model(messages, tools):
            called.append(messages)
            done.set()
            return {"content": "reviewed"}

        self.handler.agent._model = model
        data = {"productId": "p", "deviceIds": ["d"], "message": "inspect", "sessionId": "s"}
        rid = self.handler.streams.start(data, "one")
        self.assertTrue(done.wait(2))
        self.handler.streams.shutdown()
        self.assertEqual(self.handler.streams.read(rid, 0)[1], "completed")
        events = self.handler.broadcasts.read("agent", product="p", device="d")
        self.assertEqual(events[-1][1]["event"]["content"], "reviewed")
        self.assertEqual(events[-1][1]["runId"], rid)
        self.assertEqual(len(called), 1)

    def test_ambiguous_device_aliases_are_rejected(self):
        from device_agent.streams import normalize_chat

        for data in (
            {"deviceIds": []},
            {"deviceIds": ["d", "other"]},
            {"deviceId": "other", "deviceIds": ["d"]},
            {"deviceIds": "d"},
        ):
            with self.assertRaises(ServiceError):
                normalize_chat(data)

    def test_timer_start_and_completion_are_distinct_and_old_replay_is_cleaned(self):
        with self.s.db:
            self.s.db.execute(
                "INSERT INTO agent_timers VALUES(?,?,?,?)",
                ("t", json.dumps({"productId": "p", "deviceId": "d"}), "active", 100),
            )
            self.s.db.execute(
                "INSERT INTO agent_timer_runs VALUES(?,?,?,?,?)", ("r", "t", 100, "running", None)
            )
            self.s.db.execute(
                "UPDATE agent_timer_runs SET status='completed',result='{}' WHERE id='r'"
            )
        journal = self.handler.broadcasts
        events = journal.read("timer", product="p")
        self.assertEqual([e[1]["status"] for e in events], ["running", "completed"])
        with self.s.db:
            self.s.db.execute("UPDATE broadcast_events SET created=0")
        journal.cleanup()
        self.assertEqual(journal.read("timer"), [])
        self.assertEqual(
            self.s.db.execute("SELECT count(*) FROM agent_timer_runs").fetchone()[0], 1
        )
