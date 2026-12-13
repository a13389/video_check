import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from video_checker.media import extract_frames, group_segments, probe_duration


class MediaTests(unittest.TestCase):
    def test_probe_duration_reads_ffprobe_json(self):
        completed = SimpleNamespace(stdout='{"format": {"duration": "12.5"}}')
        with patch("video_checker.media.subprocess.run", return_value=completed) as run:
            self.assertEqual(probe_duration("input.mp4"), 12.5)
        self.assertEqual(run.call_args.args[0][0], "ffprobe")

    def test_extract_frames_assigns_timestamps_in_file_order(self):
        with tempfile.TemporaryDirectory() as tmp_dir:
            for name in ("frame_000000002.jpg", "frame_000000001.jpg"):
                Path(tmp_dir, name).write_bytes(b"jpeg")
            with patch("video_checker.media.subprocess.run") as run:
                frames = extract_frames("input.mp4", fps=2, tmp_dir=tmp_dir)

        self.assertEqual(frames[0][0], 0)
        self.assertEqual(frames[1][0], 0.5)
        self.assertTrue(frames[0][1].endswith("frame_000000001.jpg"))
        self.assertIn("fps=2", run.call_args.args[0][5])

    def test_group_segments_sorts_and_uses_half_open_windows(self):
        frames = [(15.0, "b.jpg"), (0.0, "a.jpg"), (14.9, "c.jpg")]
        self.assertEqual(
            group_segments(frames, segment_sec=15),
            [(0, 15, ["a.jpg", "c.jpg"]), (15, 30, ["b.jpg"])],
        )
    def test_probe_duration_rejects_missing_invalid_and_non_finite_values(self):
        from video_checker.media import VideoProcessingError

        outputs = [
            "not json",
            '{"format": {}}',
            '{"format": {"duration": "N/A"}}',
            '{"format": {"duration": "nan"}}',
            '{"format": {"duration": "inf"}}',
            '{"format": {"duration": "-1"}}',
        ]
        for stdout in outputs:
            with self.subTest(stdout=stdout):
                completed = SimpleNamespace(stdout=stdout)
                with (
                    patch("video_checker.media.subprocess.run", return_value=completed),
                    self.assertRaises(VideoProcessingError),
                ):
                    probe_duration("input.mp4")


if __name__ == "__main__":
    unittest.main()
