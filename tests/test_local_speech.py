import subprocess
import threading
import unittest
import wave
from pathlib import Path
from unittest.mock import patch

from device_agent.local_speech import LocalSpeech
from device_agent.device_service import ServiceError


class LocalSpeechPlatformTests(unittest.TestCase):
    def test_windows_writes_native_pcm_without_shell_text_or_ffmpeg(self):
        text = '您好；$(Remove-Item *) "引号"'
        seen = []

        def synthesize(command, **kwargs):
            seen.append(command)
            self.assertEqual(Path(command[-2]).read_text(encoding='utf-8'), text)
            self.assertNotIn(text, command)
            self.assertIn('System.Speech', Path(command[-3]).read_text(encoding='utf-8-sig'))
            with wave.open(command[-1], 'wb') as audio:
                audio.setnchannels(1)
                audio.setsampwidth(2)
                audio.setframerate(16000)
                audio.writeframes(b'\x01\x00' * 2000)

        with patch('device_agent.local_speech.sys.platform', 'win32'), patch(
            'device_agent.local_speech.shutil.which', return_value='powershell.exe'
        ), patch('device_agent.local_speech.subprocess.run', side_effect=synthesize):
            frames = list(LocalSpeech().synthesize(text, threading.Event()))
        self.assertEqual(b''.join(frames), b'\x01\x00' * 2000)
        self.assertTrue(all(len(frame) <= 1920 for frame in frames))
        self.assertEqual(len(seen), 1)

    def test_windows_missing_voice_has_clear_error(self):
        with patch('device_agent.local_speech.sys.platform', 'win32'), patch(
            'device_agent.local_speech.shutil.which', return_value='powershell.exe'
        ), patch('device_agent.local_speech.subprocess.run', side_effect=subprocess.CalledProcessError(1, 'powershell')):
            with self.assertRaises(ServiceError) as result:
                list(LocalSpeech().synthesize('您好', threading.Event()))
        self.assertIn('Chinese', str(result.exception))

    def test_cancelled_speech_starts_no_process(self):
        cancel = threading.Event()
        cancel.set()
        with patch('device_agent.local_speech.subprocess.run') as run:
            self.assertEqual(list(LocalSpeech().synthesize('您好', cancel)), [])
            run.assert_not_called()
