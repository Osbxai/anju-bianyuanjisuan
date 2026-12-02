"""Opt-in synthetic speech -> real Whisper -> live model -> local PCM TTS check.

Run with the vision environment. Requires cached Whisper tiny, macOS say, ffmpeg
and local model configuration. Does not capture the microphone or retain audio.
"""

import json
import secrets
import sys
import threading
import time
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from websockets.sync.client import connect

from device_agent.agent_runtime import AgentRuntime
from device_agent.auth import Sessions
from device_agent.config import load_local_env
from device_agent.device_service import DeviceService
from device_agent.local_speech import LocalSpeech
from device_agent.voice_channel import VoiceChannel, decode_frame, encode_frame, serve


def main():
    load_local_env()
    service = DeviceService(":memory:")
    service.create_product(
        {
            "id": "voice-test",
            "deviceSpec": {
                "name": "虚拟照护传感器",
                "description": "合成语音验收设备",
                "commands": {},
                "properties": {},
                "events": {},
            },
        }
    )
    service.register("voice-test", {"id": "sensor"})
    agent = AgentRuntime(service, execute=lambda command: None)
    speech = LocalSpeech()
    prepare_at = time.monotonic()
    speech.prepare()
    prepare_ms = round((time.monotonic() - prepare_at) * 1000)
    pcm = b"".join(speech.synthesize("请检查设备状态。", threading.Event()))
    token = Sessions(service).login("voice-test", secrets.token_urlsafe(24), enroll=True)
    channel = VoiceChannel(service, agent, {"http://127.0.0.1:3010"}, speech)
    server = serve(channel, 0)
    worker = threading.Thread(target=server.serve_forever)
    worker.start()
    try:
        rounds = []
        with connect(
            f"ws://127.0.0.1:{server.socket.getsockname()[1]}/voice",
            origin="http://127.0.0.1:3010",
            additional_headers={"Cookie": "care_session=" + token},
            proxy=None,
        ) as socket:
            for attempt in range(4):
                if attempt < 3:
                    channel.cache.clear()
                start = time.monotonic()
                events, received_bytes = [], 0
                first_audio = answer_at = None
                cached = False
                socket.send(
                    json.dumps(
                        {
                            "type": "audio_start",
                            "productId": "voice-test",
                            "deviceId": "sensor",
                            "sampleRate": 16000,
                            "channels": 1,
                            "encoding": "pcm_s16le",
                        }
                    )
                )
                assert json.loads(socket.recv(timeout=5))["type"] == "audio_ready"
                for offset in range(0, len(pcm), 1920):
                    socket.send(encode_frame(1, pcm[offset : offset + 1920].ljust(1920, b"\0")))
                socket.send(json.dumps({"type": "audio_end"}))
                input_end = time.monotonic()
                while True:
                    raw = socket.recv(timeout=60)
                    if isinstance(raw, bytes):
                        if first_audio is None:
                            first_audio = time.monotonic()
                        received_bytes += len(decode_frame(raw, 2))
                        continue
                    event = json.loads(raw)
                    events.append(event["type"])
                    if event["type"] == "error":
                        raise RuntimeError(event.get("code"))
                    if event["type"] == "complete":
                        answer_at = time.monotonic()
                        cached = event.get("cached", False)
                    if event["type"] == "audio_end":
                        break
                assert received_bytes > 0 and {
                    "transcript",
                    "complete",
                    "audio_start",
                    "audio_end",
                } <= set(events)
                assert cached == (attempt == 3), "Second read-only query must reuse cached reply"
                if cached:
                    assert "tool_result" not in events, "Cache hit must not run model tools"
                rounds.append(
                    {
                        "cached": cached,
                        "eventCounts": dict(Counter(events)),
                        "receivedPcmBytes": received_bytes,
                        "totalMs": round((time.monotonic() - start) * 1000),
                        "firstAudioAfterInputMs": round((first_audio - input_end) * 1000),
                        "ttsFirstFrameAfterAnswerMs": round((first_audio - answer_at) * 1000),
                    }
                )
                time.sleep(0.05)
        assert (
            max(item["firstAudioAfterInputMs"] for item in rounds if not item["cached"]) < 1500
        ), "Uncached local status reply missed 1500ms target"
        print(
            json.dumps(
                {
                    "input": "synthetic local speech; not microphone",
                    "binaryFraming": "u8 type, u8 reserved, u16 big-endian length",
                    "asr": "real cached Whisper tiny CPU on both turns",
                    "model": "local read-only status route; complex prompts use the configured model",
                    "device": "virtual read-only sensor",
                    "recognizerPreparationMs": prepare_ms,
                    "coldReplyMeans": "first uncached request after speech service preparation",
                    "rounds": rounds,
                    "rawAudioRetained": False,
                },
                ensure_ascii=False,
            )
        )
    finally:
        server.shutdown()
        worker.join(35)
        service.db.close()


if __name__ == "__main__":
    main()
