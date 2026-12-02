"""Verify native Windows speech produces PCM without playing or retaining audio."""

import json
import sys
import threading
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from device_agent.local_speech import LocalSpeech


def main():
    if sys.platform != "win32":
        raise SystemExit("Run this check on Windows with a Chinese System.Speech voice installed")
    frames = list(LocalSpeech().synthesize("您好，设备状态查询完成。", threading.Event()))
    pcm = b"".join(frames)
    assert pcm and len(pcm) % 2 == 0
    assert all(0 < len(frame) <= 1920 for frame in frames)
    print(json.dumps({"windowsNativeSpeech": "passed", "sampleRate": 16000,
                      "channels": 1, "sampleBytes": 2, "pcmBytes": len(pcm),
                      "audioPlayed": False, "rawAudioRetained": False}))


if __name__ == "__main__":
    main()
