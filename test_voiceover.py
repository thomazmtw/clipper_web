import array
import math
import shutil
import struct
import subprocess
import tempfile
import unittest
import wave
from pathlib import Path
from unittest.mock import patch

import shorts_clipper as core
import voiceover
import web_app


class VoiceoverLanguageTests(unittest.TestCase):
    def test_voiceover_can_be_disabled(self):
        self.assertIsNone(voiceover.validate_language("off"))

    def test_unsupported_voiceover_language_is_rejected(self):
        with self.assertRaises(ValueError):
            voiceover.validate_language("xx")

    def test_translation_keeps_segment_timestamps_and_order(self):
        entries = [
            {"start": 0.0, "end": 1.2, "text": "Good morning"},
            {"start": 1.4, "end": 2.8, "text": "Welcome back"},
        ]
        with patch.object(
            voiceover.ollama_client,
            "generate_chat_json",
            return_value=({"translations": ["സുപ്രഭാതം", "വീണ്ടും സ്വാഗതം"]}, None),
        ) as generate:
            translated = voiceover.translate_segments(entries, "ml", "llama3.2")

        self.assertEqual([item["start"] for item in translated], [0.0, 1.4])
        self.assertEqual([item["text"] for item in translated], ["സുപ്രഭാതം", "വീണ്ടും സ്വാഗതം"])
        self.assertIn("professional audiovisual translator", generate.call_args.kwargs["system_prompt"])

    def test_translation_rejects_wrong_segment_count(self):
        with patch.object(
            voiceover.ollama_client,
            "generate_chat_json",
            return_value=({"translations": ["only one"]}, None),
        ):
            with self.assertRaisesRegex(RuntimeError, "one non-empty string per transcript"):
                voiceover.translate_segments(
                    [{"start": 0, "end": 1, "text": "One"}, {"start": 1, "end": 2, "text": "Two"}],
                    "ml",
                    "llama3.2",
                )

    def test_tempo_filter_stays_within_ffmpeg_supported_range(self):
        self.assertEqual(voiceover._tempo_filters(4.0, 1.0), ["atempo=2.0", "atempo=2.0000"])
        self.assertEqual(voiceover._tempo_filters(1.0, 4.0), ["atempo=0.5", "atempo=0.5000"])


class VoiceoverRouteTests(unittest.TestCase):
    def test_home_page_lists_supported_voiceover_languages(self):
        response = web_app.app.test_client().get("/")
        self.assertEqual(response.status_code, 200)
        self.assertIn(b"Voiceover language", response.data)
        self.assertIn(b"Malayalam", response.data)
        self.assertIn(b"Bodo (Preview)", response.data)

    def test_job_rejects_unsupported_voiceover_language(self):
        response = web_app.app.test_client().post(
            "/api/jobs",
            data={"source": "https://example.com/video", "voiceoverLanguage": "xx"},
        )
        self.assertEqual(response.status_code, 400)
        self.assertIn("supported voiceover language", response.get_json()["error"])

    def test_job_passes_selected_voiceover_language_to_worker(self):
        with patch.object(web_app.threading, "Thread") as thread:
            response = web_app.app.test_client().post(
                "/api/jobs",
                data={"source": "https://example.com/video", "voiceoverLanguage": "ml"},
            )
        self.assertEqual(response.status_code, 202)
        self.assertEqual(thread.call_args.kwargs["kwargs"]["voiceover_language"], "ml")


class VoiceoverAudioTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        core.ensure_tools_in_path()
        if not shutil.which("ffmpeg") or not shutil.which("ffprobe"):
            raise unittest.SkipTest("FFmpeg and FFprobe are required for voiceover audio tests.")

    def test_timed_voiceover_replaces_source_audio(self):
        class FakeTTS:
            def __init__(self):
                self.speakers = []

            def __call__(self, _text, speaker):
                self.speakers.append(speaker)
                return [0.0] * 12_000

            def save(self, path, _waveform):
                with wave.open(path, "wb") as audio_file:
                    audio_file.setparams((1, 2, voiceover.SAMPLE_RATE, 0, "NONE", "not compressed"))
                    samples = [
                        int(9000 * math.sin(2 * math.pi * 880 * index / voiceover.SAMPLE_RATE))
                        for index in range(12_000)
                    ]
                    audio_file.writeframes(b"".join(struct.pack("<h", sample) for sample in samples))

        with tempfile.TemporaryDirectory() as temp_dir:
            work_dir = Path(temp_dir)
            source = work_dir / "source.mp4"
            dubbed_audio = work_dir / "voiceover.wav"
            subprocess.run(
                [
                    "ffmpeg", "-y",
                    "-f", "lavfi", "-i", "testsrc=size=320x240:rate=10:duration=1",
                    "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=48000:duration=1",
                    "-map", "0:v", "-map", "1:a", "-c:v", "libx264",
                    "-pix_fmt", "yuv420p", "-c:a", "aac", "-shortest", str(source),
                ],
                check=True,
                capture_output=True,
                text=True,
            )

            fake_tts = FakeTTS()
            with tempfile.TemporaryDirectory(dir=work_dir) as temp:
                voiceover._render_timed_voiceover(
                    fake_tts,
                    [
                        {"start": 0.0, "end": 0.5, "text": "first"},
                        {"start": 0.5, "end": 1.0, "text": "second"},
                    ],
                    "ml",
                    1.0,
                    dubbed_audio,
                    Path(temp),
                )
            self.assertEqual(fake_tts.speakers, ["Lakshmi", "Lakshmi"])
            voiceover._replace_audio_track(source, dubbed_audio, 1.0)

            decoded = subprocess.run(
                [
                    "ffmpeg", "-v", "error", "-i", str(source), "-map", "0:a:0",
                    "-ac", "1", "-ar", "24000", "-f", "s16le", "pipe:1",
                ],
                check=True,
                capture_output=True,
            ).stdout
            samples = array.array("h")
            samples.frombytes(decoded)
            middle = samples[2400:21_600]
            crossings = sum(
                (left < 0 <= right) or (left >= 0 > right)
                for left, right in zip(middle, middle[1:])
            )
            detected_frequency = crossings / 2 / (len(middle) / 24_000)
            self.assertGreater(detected_frequency, 800)
            self.assertLess(detected_frequency, 960)


if __name__ == "__main__":
    unittest.main()
