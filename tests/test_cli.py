import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from video_checker.cli import main


class CliFlowTests(unittest.TestCase):
    @patch.dict(os.environ, {"DASHSCOPE_API_KEY": "test-key"}, clear=False)
    def test_main_keeps_original_report_flow_without_real_api(self):
        result = {
            "start": 0,
            "end": 15,
            "found": True,
            "confidence": "high",
            "evidence": "有人倒地",
        }
        with tempfile.TemporaryDirectory() as tmp_dir:
            output = Path(tmp_dir, "result.json")
            with (
                patch("video_checker.detector.probe_duration", return_value=12),
                patch(
                    "video_checker.detector.extract_frames",
                    return_value=[(0, "frame.jpg")],
                ),
                patch(
                    "video_checker.detector.analyze_segments",
                    return_value=[result],
                ) as analyze,
            ):
                returned = main([
                    "input.mp4",
                    "--behavior",
                    "有人摔倒",
                    "--output",
                    str(output),
                ])
            saved = json.loads(output.read_text(encoding="utf-8"))

        self.assertIsNone(returned)
        self.assertEqual(saved["hits"], [result])
        self.assertEqual(saved["all_segments"], [result])
        self.assertEqual(saved["model"], "qwen3-vl-plus")
        self.assertEqual(analyze.call_args.args[:3], (
            {
                "base_url": "https://dashscope.aliyuncs.com/compatible-mode/v1",
                "model": "qwen3-vl-plus",
                "key_env": "DASHSCOPE_API_KEY",
            },
            "test-key",
            "有人摔倒",
        ))
        self.assertEqual(analyze.call_args.kwargs["workers"], 4)

    def test_print_segment_result_accepts_null_and_non_string_evidence(self):
        import io
        from contextlib import redirect_stdout

        from video_checker.cli import print_segment_result

        for evidence in (None, 123, {"description": "未见异常"}):
            with self.subTest(evidence=evidence):
                output = io.StringIO()
                with redirect_stdout(output):
                    print_segment_result({
                        "start": 0,
                        "end": 15,
                        "found": False,
                        "confidence": "low",
                        "evidence": evidence,
                    })
                self.assertIn("0s", output.getvalue())

    def test_all_failed_segments_do_not_conclude_behavior_was_not_detected(self):
        import io
        from contextlib import redirect_stdout

        from video_checker.cli import create_parser, run
        from video_checker.config import PROVIDERS

        failed = {
            "start": 0,
            "end": 15,
            "found": False,
            "confidence": "error",
            "evidence": "调用失败: timeout",
        }
        report = {
            "video": "input.mp4",
            "behavior": "有人摔倒",
            "provider": "dashscope",
            "model": "qwen3-vl-plus",
            "total_segments": 1,
            "hits": [],
            "hit_time_ranges": [],
            "all_segments": [failed],
        }
        with tempfile.TemporaryDirectory() as tmp_dir:
            output_path = Path(tmp_dir, "result.json")
            args = create_parser().parse_args([
                "input.mp4", "--behavior", "有人摔倒", "--output", str(output_path)
            ])
            stdout = io.StringIO()
            with (
                patch(
                    "video_checker.cli.resolve_provider",
                    return_value=(PROVIDERS["dashscope"], "test-key"),
                ),
                patch("video_checker.cli.detect_video", return_value=report),
                redirect_stdout(stdout),
            ):
                run(args)

            self.assertTrue(output_path.exists())

        self.assertIn("所有分段均分析失败", stdout.getvalue())
        self.assertNotIn("结论：未检出该行为", stdout.getvalue())

    def test_partial_failure_conclusion_mentions_successful_scope(self):
        import io
        from contextlib import redirect_stdout

        from video_checker.cli import create_parser, run
        from video_checker.config import PROVIDERS

        segments = [
            {"start": 0, "end": 15, "found": False, "confidence": "low", "evidence": ""},
            {"start": 15, "end": 30, "found": False, "confidence": "error", "evidence": "失败"},
        ]
        report = {
            "video": "input.mp4",
            "behavior": "有人摔倒",
            "provider": "dashscope",
            "model": "qwen3-vl-plus",
            "total_segments": 2,
            "hits": [],
            "hit_time_ranges": [],
            "all_segments": segments,
        }
        with tempfile.TemporaryDirectory() as tmp_dir:
            args = create_parser().parse_args([
                "input.mp4", "--behavior", "有人摔倒",
                "--output", str(Path(tmp_dir, "result.json")),
            ])
            stdout = io.StringIO()
            with (
                patch(
                    "video_checker.cli.resolve_provider",
                    return_value=(PROVIDERS["dashscope"], "test-key"),
                ),
                patch("video_checker.cli.detect_video", return_value=report),
                redirect_stdout(stdout),
            ):
                run(args)

        self.assertIn("未在成功分析的分段中检出", stdout.getvalue())
        self.assertIn("1 个分段分析失败", stdout.getvalue())

    def test_main_turns_video_processing_error_into_exit_message(self):
        from video_checker.media import VideoProcessingError

        with (
            patch(
                "video_checker.cli.run",
                side_effect=VideoProcessingError("没有可分析的画面内容"),
            ),
            self.assertRaisesRegex(SystemExit, "没有可分析的画面内容"),
        ):
            main(["input.mp4", "--behavior", "有人摔倒"])


if __name__ == "__main__":
    unittest.main()
