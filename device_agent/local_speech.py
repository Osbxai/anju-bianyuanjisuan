"""Local PCM16 speech provider: Whisper ASR and platform-native file-only speech synthesis."""

import os
import shutil
import subprocess
import sys
import tempfile
import threading
import wave
from pathlib import Path

from device_agent.device_service import ServiceError


class LocalSpeech:
    sample_rate = 16000
    frame_bytes = 1920  # mono PCM16, 60 ms
    max_bytes = 16000 * 2 * 30

    def __init__(self, model="tiny", cache=None):
        self.model_name = model
        default_cache = (
            (
                Path(
                    os.environ.get("DEVICE_AGENT_HOME")
                    or os.environ.get("EDGE_CARE_STATE_DIR", ".device_agent")
                )
                / "models"
                / "whisper"
            )
            if getattr(sys, "frozen", False)
            else Path(__file__).resolve().parents[1] / "models" / "whisper"
        )
        self.cache = Path(cache or os.environ.get("VOICE_MODEL_CACHE_DIR") or default_cache)
        self.model = None
        self.lock = threading.Lock()

    def prepare(self):
        """Load the recognition model before accepting audio, without opening a microphone."""
        import whisper

        if self.model_name not in whisper.available_models():
            raise ServiceError("INVALID_SPEECH_MODEL", "Choose a supported pretrained speech model")
        if not (self.cache / (self.model_name + ".pt")).is_file():
            raise ServiceError(
                "SPEECH_MODEL_MISSING",
                "Cache the speech model before enabling local PCM speech",
                503,
            )
        with self.lock:
            if self.model is None:
                self.model = whisper.load_model(
                    self.model_name, device="cpu", download_root=str(self.cache)
                )

    def transcribe(self, pcm, cancel):
        if not pcm or len(pcm) > self.max_bytes or len(pcm) % 2:
            raise ServiceError("INVALID_AUDIO", "Expected at most 30 seconds of PCM16")
        if cancel.is_set():
            raise ServiceError("SESSION_INTERRUPTED", "Interrupted", 409)
        import numpy as np

        self.prepare()

        with self.lock:
            audio = np.frombuffer(pcm, dtype="<i2").astype(np.float32) / 32768
            result = self.model.transcribe(
                audio, language="zh", fp16=False, temperature=0, condition_on_previous_text=False
            )
        if cancel.is_set():
            raise ServiceError("SESSION_INTERRUPTED", "Interrupted", 409)
        text = result["text"].strip()
        if not text:
            raise ServiceError("NO_SPEECH", "No intelligible speech detected")
        return text

    def synthesize(self, text, cancel):
        if cancel.is_set():
            return
        windows = sys.platform == "win32"
        if windows:
            executable = shutil.which("powershell.exe")
            if not executable:
                raise ServiceError("TTS_UNAVAILABLE", "Windows PowerShell is required for local speech", 503)
        elif sys.platform != "darwin" or not shutil.which("say") or not shutil.which("ffmpeg"):
            raise ServiceError("TTS_UNAVAILABLE", "Local speech requires Windows System.Speech or macOS say and ffmpeg", 503)
        with tempfile.TemporaryDirectory(prefix="care-tts-") as temp:
            source = Path(temp) / "text.txt"
            source.write_text(text[:240], encoding="utf-8")
            target = Path(temp) / ("speech.wav" if windows else "speech.aiff")
            if windows:
                script = Path(temp) / "speak.ps1"
                script.write_text("""param([string]$TextPath, [string]$WavePath)
$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName System.Speech
$speaker = New-Object System.Speech.Synthesis.SpeechSynthesizer
try {
    $voice = $speaker.GetInstalledVoices() | Where-Object { $_.Enabled -and $_.VoiceInfo.Culture.Name -like 'zh-*' } | Select-Object -First 1
    if (-not $voice) { throw 'Install a Chinese Windows speech voice in Language and speech settings.' }
    $speaker.SelectVoice($voice.VoiceInfo.Name)
    $format = New-Object System.Speech.AudioFormat.SpeechAudioFormatInfo(16000, [System.Speech.AudioFormat.AudioBitsPerSample]::Sixteen, [System.Speech.AudioFormat.AudioChannel]::Mono)
    $speaker.SetOutputToWaveFile($WavePath, $format)
    $speaker.Speak([System.IO.File]::ReadAllText($TextPath, [System.Text.Encoding]::UTF8))
} finally { $speaker.Dispose() }
""", encoding="utf-8-sig")
                try:
                    subprocess.run(
                        [executable, "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File", str(script), str(source), str(target)],
                        check=True, timeout=30, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
                    )
                except (subprocess.SubprocessError, OSError) as exc:
                    raise ServiceError("TTS_UNAVAILABLE", "Windows speech failed; install an enabled Chinese System.Speech voice", 503) from exc
                with wave.open(str(target), "rb") as audio:
                    if (audio.getnchannels(), audio.getsampwidth(), audio.getframerate(), audio.getcomptype()) != (1, 2, 16000, "NONE"):
                        raise ServiceError("TTS_UNAVAILABLE", "Unexpected Windows PCM format", 503)
                    pcm = audio.readframes(16000 * 30)
            else:
                subprocess.run(
                    ["say", "-o", str(target), "-f", str(source)],
                    check=True, timeout=30, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                )
                result = subprocess.run(
                    ["ffmpeg", "-hide_banner", "-loglevel", "error", "-i", str(target), "-f", "s16le", "-ar", "16000", "-ac", "1", "-t", "30", "pipe:1"],
                    check=True, timeout=30, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                )
                pcm = result.stdout
        for offset in range(0, len(pcm), self.frame_bytes):
            if cancel.is_set():
                return
            yield pcm[offset : offset + self.frame_bytes]
