import json
import threading
import unittest
from types import SimpleNamespace

from websockets.sync.client import connect

from device_agent.auth import Sessions
from device_agent.device_service import DeviceService
from device_agent.voice_channel import VoiceChannel, decode_frame, encode_frame, serve


class VoiceTests(unittest.TestCase):
    def test_real_websocket_authentication_and_transcript_reply(self):
        service = DeviceService(":memory:")
        self.addCleanup(service.db.close)
        sessions = Sessions(service)
        token = sessions.login("student", "temporary-password", enroll=True)
        calls = []

        def turn(*args, **kwargs):
            calls.append((args, kwargs))
            yield {"type": "complete", "content": "设备状态已读取"}

        channel = VoiceChannel(service, SimpleNamespace(turn=turn), {"http://127.0.0.1:3010"})
        server = serve(channel, 0)
        worker = threading.Thread(target=server.serve_forever)
        worker.start()
        try:
            port = server.socket.getsockname()[1]
            with connect(
                f"ws://127.0.0.1:{port}/voice",
                origin="http://127.0.0.1:3010",
                additional_headers={"Cookie": "care_session=" + token},
            ) as socket:
                socket.send(
                    json.dumps(
                        {
                            "type": "transcript",
                            "productId": "p",
                            "deviceId": "d",
                            "text": "查看设备",
                        }
                    )
                )
                self.assertEqual(json.loads(socket.recv(timeout=3))["type"], "complete")
                socket.send(b"audio")
                self.assertEqual(
                    json.loads(socket.recv(timeout=3))["code"], "AUDIO_PROVIDER_NOT_CONFIGURED"
                )
            self.assertEqual(calls[0][0], ("p", "d", "查看设备"))
            self.assertNotIn("use_a2a", calls[0][1]["allowed_tools"])
        finally:
            server.shutdown()
            worker.join(5)

    def test_pcm_frames_transcription_and_binary_reply_share_auth_scope(self):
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
        token = Sessions(service).login("student", "temporary-password", enroll=True)
        seen = []

        class Speech:
            def transcribe(self, pcm, cancel):
                seen.append(pcm)
                return "检查设备"

            def synthesize(self, text, cancel):
                yield bytes(1920)

        def turn(*args, **kwargs):
            self.assertEqual(args, ("p", "d", "检查设备"))
            yield {"type": "complete", "content": "已检查"}

        server = serve(
            VoiceChannel(service, SimpleNamespace(turn=turn), {"http://127.0.0.1:3010"}, Speech()),
            0,
        )
        worker = threading.Thread(target=server.serve_forever)
        worker.start()
        try:
            with connect(
                f"ws://127.0.0.1:{server.socket.getsockname()[1]}/voice",
                origin="http://127.0.0.1:3010",
                additional_headers={"Cookie": "care_session=" + token},
            ) as socket:
                start = {
                    "type": "audio_start",
                    "productId": "p",
                    "deviceId": "d",
                    "sampleRate": 16000,
                    "channels": 1,
                    "encoding": "pcm_s16le",
                }
                socket.send(json.dumps(start))
                self.assertEqual(json.loads(socket.recv())["type"], "audio_ready")
                socket.send(bytes(2))
                self.assertEqual(json.loads(socket.recv())["code"], "INVALID_AUDIO_FRAME")
                socket.send(json.dumps(start))
                self.assertEqual(json.loads(socket.recv())["type"], "audio_ready")
                socket.send(encode_frame(1, bytes(1920)))
                socket.send(json.dumps({"type": "audio_end"}))
                events = [socket.recv(timeout=3) for _ in range(5)]
                self.assertEqual(json.loads(events[0])["type"], "transcript")
                self.assertEqual(json.loads(events[1])["type"], "complete")
                self.assertEqual(json.loads(events[2])["encoding"], "pcm_s16le")
                self.assertEqual(decode_frame(events[3], 2), bytes(1920))
                self.assertEqual(json.loads(events[4])["type"], "audio_end")
                self.assertEqual(seen, [bytes(1920)])
        finally:
            server.shutdown()
            worker.join(5)

    def test_binary_audio_header_uses_big_endian_and_rejects_malformed_lengths(self):
        packet = encode_frame(1, bytes(1920))
        self.assertEqual(packet[:4], bytes([1, 0, 7, 128]))
        self.assertEqual(decode_frame(packet, 1), bytes(1920))
        for packet in [
            bytes([1, 0, 128, 7]) + bytes(1920),
            bytes([1, 1, 7, 128]) + bytes(1920),
            encode_frame(2, bytes(1920)),
            bytes([1, 0, 0, 3]) + bytes(3),
            b"bad",
        ]:
            with self.assertRaises(ValueError):
                decode_frame(packet, 1)

    def test_shutdown_cancels_and_drains_active_transcription_before_database_close(self):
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
        token = Sessions(service).login("student", "temporary-password", enroll=True)
        entered = threading.Event()
        cancelled = threading.Event()

        class Speech:
            def transcribe(self, pcm, cancel):
                entered.set()
                if cancel.wait(3):
                    cancelled.set()
                raise RuntimeError("cancelled")

        channel = VoiceChannel(service, SimpleNamespace(), {"http://127.0.0.1:3010"}, Speech())
        server = serve(channel, 0)
        worker = threading.Thread(target=server.serve_forever)
        worker.start()
        try:
            with connect(
                f"ws://127.0.0.1:{server.socket.getsockname()[1]}/voice",
                origin="http://127.0.0.1:3010",
                additional_headers={"Cookie": "care_session=" + token},
                proxy=None,
            ) as socket:
                socket.send(
                    json.dumps(
                        {
                            "type": "audio_start",
                            "productId": "p",
                            "deviceId": "d",
                            "sampleRate": 16000,
                            "channels": 1,
                            "encoding": "pcm_s16le",
                        }
                    )
                )
                self.assertEqual(json.loads(socket.recv(timeout=3))["type"], "audio_ready")
                socket.send(encode_frame(1, bytes(1920)))
                socket.send(json.dumps({"type": "audio_end"}))
                self.assertTrue(entered.wait(3))
                server.shutdown()
                self.assertTrue(cancelled.is_set())
                self.assertTrue(server.voice_drained)
                self.assertFalse(channel.jobs)
                self.assertFalse(channel.connections)
                self.assertTrue(service.check_health())
        finally:
            server.shutdown()
            worker.join(5)
