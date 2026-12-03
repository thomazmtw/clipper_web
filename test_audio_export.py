import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

import ffmpeg_director
import shorts_clipper as core


class MultichannelAudioExportTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        core.ensure_tools_in_path()
        if not shutil.which("ffmpeg") or not shutil.which("ffprobe"):
            raise unittest.SkipTest("FFmpeg and FFprobe are required for this export test.")

    def test_director_export_downmixes_multichannel_audio_to_stereo(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            work_dir = Path(temp_dir)
            source = work_dir / "six_channel_source.mp4"
            segment = work_dir / "stereo_segment.mp4"
            output = work_dir / "stereo_output.mp4"
            subprocess.run(
                [
                    "ffmpeg", "-y",
                    "-f", "lavfi", "-i", "testsrc=size=320x240:rate=10:duration=2",
                    "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=48000:duration=2",
                    "-filter_complex",
                    "[1:a]pan=5.1|FL=c0|FR=c0|FC=c0|LFE=c0|BL=c0|BR=c0[a]",
                    "-map", "0:v", "-map", "[a]", "-t", "2",
                    "-c:v", "libx264", "-pix_fmt", "yuv420p",
                    "-c:a", "aac", "-shortest", str(source),
                ],
                check=True,
                capture_output=True,
                text=True,
            )

            ffmpeg_director.render_subsegment(source, 0, 2, segment)
            ffmpeg_director.concatenate_and_finalize_clip(
                [segment], output, temp_dir=work_dir,
            )

            for path in (segment, output):
                result = subprocess.run(
                    [
                        "ffprobe", "-v", "error", "-select_streams", "a:0",
                        "-show_entries", "stream=channels", "-of", "csv=p=0",
                        str(path),
                    ],
                    check=True,
                    capture_output=True,
                    text=True,
                )
                self.assertEqual(result.stdout.strip(), "2")


if __name__ == "__main__":
    unittest.main()
