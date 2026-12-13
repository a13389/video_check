import unittest
from unittest.mock import patch

from video_checker.config import PROVIDERS
from video_checker.detector import detect_camera_segment, detect_video
from video_checker.media import VideoProcessingError


class DetectorTests(unittest.TestCase):
    def test_zero_frames_is_processing_error_and_never_calls_model(self):
        with (
            patch("video_checker.detector.probe_duration", return_value=12),
            patch("video_checker.detector.extract_frames", return_value=[]),
            patch("video_checker.detector.analyze_segments") as analyze,
            self.assertRaisesRegex(VideoProcessingError, "没有可分析"),
        ):
            detect_video(
                PROVIDERS["dashscope"],
                "test-key",
                "audio-only.mp4",
                "有人摔倒",
                "dashscope",
            )

        analyze.assert_not_called()

    def test_camera_segment_preserves_time_window_frame_order_and_report_schema(self):
        model_result = {
            "start": 12.5,
            "end": 17.5,
            "found": True,
            "confidence": "high",
            "evidence": "有人倒地",
        }
        with patch(
            "video_checker.detector.analyze_segments", return_value=[model_result]
        ) as analyze:
            report = detect_camera_segment(
                PROVIDERS["dashscope"],
                "test-key",
                ["first.jpg", "second.jpg"],
                "有人摔倒",
                12.5,
                17.5,
                "dashscope",
            )

        analyze.assert_called_once_with(
            PROVIDERS["dashscope"],
            "test-key",
            "有人摔倒",
            [(12.5, 17.5, ["first.jpg", "second.jpg"])],
            workers=1,
        )
        self.assertEqual(report["video"], "本机摄像头")
        self.assertEqual(report["model"], PROVIDERS["dashscope"]["model"])
        self.assertEqual(report["total_segments"], 1)
        self.assertEqual(report["hits"], [model_result])
        self.assertEqual(report["hit_time_ranges"], ["12-18s"])
        self.assertEqual(report["all_segments"], [model_result])

    def test_camera_segment_rejects_missing_frames_and_invalid_time_windows(self):
        with patch("video_checker.detector.analyze_segments") as analyze:
            with self.assertRaisesRegex(VideoProcessingError, "至少需要一张"):
                detect_camera_segment(
                    PROVIDERS["dashscope"], "key", [], "行为", 0, 5, "dashscope"
                )

            invalid_windows = [(-1, 5), (5, 5), (6, 5), (float("inf"), 6), (0, float("nan"))]
            for start, end in invalid_windows:
                with self.subTest(start=start, end=end):
                    with self.assertRaisesRegex(VideoProcessingError, "分段时间"):
                        detect_camera_segment(
                            PROVIDERS["dashscope"],
                            "key",
                            ["frame.jpg"],
                            "行为",
                            start,
                            end,
                            "dashscope",
                        )

        analyze.assert_not_called()


if __name__ == "__main__":
    unittest.main()
