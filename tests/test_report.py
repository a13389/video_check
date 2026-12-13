import json
import tempfile
import unittest
from pathlib import Path

from video_checker.report import build_report, save_report


class ReportTests(unittest.TestCase):
    def test_report_sorts_segments_and_collects_hits(self):
        miss = {
            "start": 0,
            "end": 15,
            "found": False,
            "confidence": "high",
            "evidence": "未见目标行为",
        }
        hit = {
            "start": 15,
            "end": 30,
            "found": True,
            "confidence": "medium",
            "evidence": "有人倒地",
        }
        report = build_report(
            video="input.mp4",
            behavior="有人摔倒",
            provider="dashscope",
            model="qwen3-vl-plus",
            results=[hit, miss],
        )

        self.assertEqual(report["total_segments"], 2)
        self.assertEqual(report["all_segments"], [miss, hit])
        self.assertEqual(report["hits"], [hit])
        self.assertEqual(report["hit_time_ranges"], ["15-30s"])

    def test_save_report_preserves_chinese_and_schema(self):
        report = build_report("视频.mp4", "有人摔倒", "dashscope", "model", [])
        with tempfile.TemporaryDirectory() as tmp_dir:
            output = Path(tmp_dir, "result.json")
            save_report(report, str(output))
            saved = json.loads(output.read_text(encoding="utf-8"))
            raw = output.read_text(encoding="utf-8")

        self.assertEqual(saved, report)
        self.assertIn("有人摔倒", raw)
        self.assertNotIn("\\u6709", raw)
    def test_only_boolean_true_counts_as_hit(self):
        results = [
            {"start": 0, "end": 15, "found": "false"},
            {"start": 15, "end": 30, "found": 1},
            {"start": 30, "end": 45, "found": True},
        ]
        report = build_report("input.mp4", "有人摔倒", "dashscope", "model", results)

        self.assertEqual(report["hits"], [results[2]])
        self.assertEqual(report["hit_time_ranges"], ["30-45s"])


if __name__ == "__main__":
    unittest.main()
