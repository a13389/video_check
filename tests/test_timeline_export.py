import csv
import io
import json
import os
import tempfile
import unittest
import zipfile
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

from video_checker import behavior_store, timeline_service
from video_checker.timeline_export import export_session
from video_checker.timeline_store import open_timeline_database


NOW = datetime(2026, 12, 5, 0, 0, tzinfo=timezone.utc)


class TimelineExportTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp_dir.cleanup)
        self.root = Path(self.temp_dir.name, "evidence")
        for target, value in (
            ("video_checker.settings.DATABASE_PATH", Path(self.temp_dir.name, "test.db")),
            ("video_checker.evidence_store.EVIDENCE_ROOT", self.root),
        ):
            patcher = patch(target, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.env = patch.dict(os.environ, {"DASHSCOPE_API_KEY": "test-key"}, clear=False)
        self.env.start()
        self.addCleanup(self.env.stop)
        self.behavior = behavior_store.create_behavior({
            "name": "作业", "kind": "continuous", "evidence_prompt": "正在书写",
            "exclusions": "", "enabled": True, "include_daily_summary": True,
            "merge_gap_seconds": 30, "pair_window_seconds": 60, "group_gap_seconds": 120,
        })
        self.session = timeline_service.create_session(
            [self.behavior["id"]], 15, 1, 1, "Asia/Shanghai", now=NOW
        )

    def result(self, start, end, classification):
        confidence = {"candidate": "high", "review": "low", "clear": "high", "unknown": "error"}[classification]
        return {
            "start": start, "end": end, "status": "error" if classification == "unknown" else "success",
            "assessments": {self.behavior["id"]: {
                "found": classification in {"candidate", "review"},
                "confidence": confidence, "evidence": f"{classification} 证据",
            }},
            "error_type": "network" if classification == "unknown" else "",
            "error_detail": "网络完整错误" if classification == "unknown" else "",
            "used_frame_indices": [0],
        }

    def populate(self):
        classifications = ["candidate", "candidate", "review", "unknown", "clear"]
        with patch(
            "video_checker.timeline_service.analyze_multi_segment",
            side_effect=lambda _p, _k, _b, start, end, _f: self.result(
                start, end, classifications[int(start // 15)]
            ),
        ):
            for index, classification in enumerate(classifications):
                path = Path(self.temp_dir.name, f"{index}.jpg")
                path.write_bytes(f"image-{index}".encode())
                timeline_service.record_segment(
                    self.session["id"], f"w{index}", index * 15, (index + 1) * 15,
                    [{"index": 0, "path": str(path), "offset": index * 15}],
                    f"hash-{index}", now=NOW,
                )
        timeline_service.stop_session(self.session["id"], 75, 75, now=NOW)
        return timeline_service.finish_session(self.session["id"], now=NOW)

    def test_json_csv_zip_include_required_records_without_absolute_paths(self):
        detail = self.populate()
        self.assertEqual({item["record_type"] for item in detail["events"]}, {"event", "candidate"})
        for format in ("json", "csv", "zip"):
            with self.subTest(format=format):
                path = export_session(self.session["id"], format)
                self.addCleanup(path.unlink, missing_ok=True)
                raw = path.read_bytes()
                self.assertNotIn(str(self.root).encode(), raw)
                self.assertNotIn(self.temp_dir.name.encode(), raw)
                if format == "json":
                    report = json.loads(raw)
                    self.assertEqual(report["behaviors"][0]["evidence_prompt"], "正在书写")
                    self.assertEqual(report["observations"][3]["error_detail"], "网络完整错误")
                elif format == "csv":
                    rows = list(csv.DictReader(io.StringIO(raw.decode("utf-8-sig"))))
                    self.assertEqual(set(row["record_type"] for row in rows), {"event", "candidate", "unknown"})
                    self.assertNotIn("clear", set(row["record_type"] for row in rows))
                else:
                    with zipfile.ZipFile(path) as archive:
                        names = set(archive.namelist())
                        self.assertTrue({"report.json", "events.csv", "evidence/manifest.json"} <= names)
                        manifest = json.loads(archive.read("evidence/manifest.json"))
                        for item in manifest:
                            self.assertIn(f"evidence/{item['id']}.jpg", names)
                        self.assertNotIn(self.temp_dir.name, archive.read("report.json").decode())

    def test_export_sanitizes_nested_error_paths_without_mutating_source(self):
        detail = self.populate()
        event_id = detail["events"][0]["event_id"]
        frame_path = Path(self.temp_dir.name, "0.jpg")
        nested_error = (
            f"PermissionError: 无权写入 {self.root / 'denied' / 'frame.jpg'}；嵌套中文摘要保留"
        )
        observation_error = f"OSError: 无法读取 {frame_path}；观察中文摘要保留"
        event_error = f"PermissionError: {tempfile.gettempdir()} 写入失败；事件中文摘要保留"
        with closing(open_timeline_database()) as connection, connection:
            connection.execute(
                """UPDATE segment_observations SET evidence_errors_json = ?
                   WHERE session_id = ? AND window_id = 'w0'""",
                (json.dumps({"nested": {"permission": nested_error}}, ensure_ascii=False),
                 self.session["id"]),
            )
            connection.execute(
                """UPDATE segment_observations SET error_detail = ?
                   WHERE session_id = ? AND window_id = 'w3'""",
                (observation_error, self.session["id"]),
            )
            connection.execute(
                "UPDATE behavior_events SET evidence_error = ? WHERE event_id = ?",
                (event_error, event_id),
            )
        source_before = timeline_service.get_session(self.session["id"])
        self.assertEqual(
            source_before["observations"][0]["evidence_errors"]["nested"]["permission"],
            nested_error,
        )
        self.assertEqual(source_before["observations"][3]["error_detail"], observation_error)
        self.assertEqual(source_before["events"][0]["evidence_error"], event_error)

        placeholder = "[服务端路径已移除]"
        sensitive_paths = {
            str(self.root), str(self.root.resolve()),
            str(self.root / "denied" / "frame.jpg"),
            str((self.root / "denied" / "frame.jpg").resolve()),
            tempfile.gettempdir(), str(Path(tempfile.gettempdir()).resolve()),
            str(frame_path), str(frame_path.resolve()), self.temp_dir.name,
        }
        artifacts = {}
        text_entries = {}
        for format in ("json", "csv", "zip"):
            path = export_session(self.session["id"], format)
            self.addCleanup(path.unlink, missing_ok=True)
            raw = path.read_bytes()
            if format == "json":
                artifacts["json"] = raw.decode("utf-8")
                text_entries["json"] = artifacts["json"]
            elif format == "csv":
                artifacts["csv"] = raw.decode("utf-8")
                text_entries["csv"] = artifacts["csv"]
                self.assertTrue(raw.startswith(b"\xef\xbb\xbf"))
            else:
                with zipfile.ZipFile(path) as archive:
                    for name in archive.namelist():
                        if name.endswith((".json", ".csv")):
                            text_entries[f"zip:{name}"] = archive.read(name).decode("utf-8")
                    self.assertEqual(text_entries["zip:report.json"], artifacts["json"])
                    self.assertEqual(text_entries["zip:events.csv"], artifacts["csv"])
                    manifest = json.loads(text_entries["zip:evidence/manifest.json"])
                    for item in manifest:
                        self.assertEqual(item["path"], f"evidence/{item['id']}.jpg")
                        self.assertEqual(
                            archive.read(item["path"]),
                            (self.root / f"{item['id']}.jpg").read_bytes(),
                        )

        for label, text in text_entries.items():
            with self.subTest(entry=label):
                for sensitive_path in sensitive_paths:
                    self.assertNotIn(sensitive_path, text)
        for label in ("json", "csv", "zip:report.json", "zip:events.csv"):
            with self.subTest(sanitized_entry=label):
                self.assertIn(placeholder, text_entries[label])
                self.assertIn("观察中文摘要保留", text_entries[label])
        for label in ("json", "zip:report.json"):
            self.assertIn("嵌套中文摘要保留", text_entries[label])
            self.assertIn("事件中文摘要保留", text_entries[label])

        report = json.loads(artifacts["json"])
        sanitized_nested = report["observations"][0]["evidence_errors"]["nested"]["permission"]
        self.assertIn(placeholder, sanitized_nested)
        self.assertIn("嵌套中文摘要保留", sanitized_nested)
        self.assertIn(placeholder, report["observations"][3]["error_detail"])
        event = next(item for item in report["events"] if item["event_id"] == event_id)
        self.assertIn(placeholder, event["evidence_error"])
        self.assertTrue(all("storage_path" not in item for item in report["evidence"]))
        rows = list(csv.DictReader(io.StringIO(artifacts["csv"].lstrip("﻿"))))
        event_row = next(item for item in rows if item["event_id"] == event_id)
        self.assertTrue(event_row["screenshot_paths"])
        for public_path in event_row["screenshot_paths"].split(";"):
            self.assertTrue(public_path.startswith("evidence/"))
            self.assertNotIn(placeholder, public_path)
        unknown_row = next(item for item in rows if item["record_type"] == "unknown")
        self.assertIn(placeholder, unknown_row["error_detail"])
        self.assertEqual(timeline_service.get_session(self.session["id"]), source_before)

    def test_delete_event_session_and_all_with_confirmation(self):
        detail = self.populate()
        event_id = detail["events"][0]["event_id"]
        result = timeline_service.delete_event(event_id)
        self.assertGreaterEqual(result["deleted_events"], 1)
        self.assertNotIn(event_id, [item["event_id"] for item in timeline_service.get_session(self.session["id"])["events"]])
        with self.assertRaises(timeline_service.SessionValidationError):
            timeline_service.delete_all_sessions("wrong")
        result = timeline_service.delete_session(self.session["id"])
        self.assertEqual(result["deleted_sessions"], 1)
        with self.assertRaises(timeline_service.SessionNotFoundError):
            timeline_service.get_session(self.session["id"])

        second = timeline_service.create_session([self.behavior["id"]], 15, 1, 1, "UTC", now=NOW)
        result = timeline_service.delete_all_sessions("delete_all")
        self.assertEqual(result["deleted_sessions"], 1)
        self.assertEqual(timeline_service.list_sessions()["total"], 0)
        self.assertEqual(second["id"] is not None, True)

    def test_delete_failure_reports_pending_and_retention_only_removes_expired(self):
        detail = self.populate()
        with patch("pathlib.Path.unlink", side_effect=OSError("busy")):
            result = timeline_service.delete_session(self.session["id"])
        self.assertGreater(result["pending_file_deletions"], 0)
        retry = timeline_service.run_maintenance(NOW + timedelta(days=1))
        self.assertEqual(retry["pending_file_deletions"], 0)

        active = timeline_service.create_session([self.behavior["id"]], 15, 1, 1, "UTC", now=NOW)
        timeline_service.stop_session(active["id"], 15, 15, now=NOW)
        timeline_service.finish_session(active["id"], now=NOW)
        timeline_service.update_preferences(7, 2)
        with self.assertRaises(timeline_service.SessionValidationError):
            timeline_service.update_preferences(14, 2)
        early = timeline_service.run_retention_cleanup(NOW + timedelta(days=6))
        self.assertEqual(early["deleted_sessions"], 0)
        late = timeline_service.run_retention_cleanup(NOW + timedelta(days=8))
        self.assertEqual(late["deleted_sessions"], 1)
        self.assertEqual(timeline_service.list_sessions()["total"], 0)

    def test_csv_escapes_formula_prefixes_from_behavior_and_model_text(self):
        dangerous = behavior_store.create_behavior({
            "name": "=2+2", "kind": "continuous", "evidence_prompt": "正在书写",
            "exclusions": "", "enabled": True, "include_daily_summary": True,
            "merge_gap_seconds": 30, "pair_window_seconds": 60, "group_gap_seconds": 120,
        })
        dangerous_session = timeline_service.create_session([dangerous["id"]], 15, 1, 1, "UTC", now=NOW)
        frame = Path(self.temp_dir.name, "danger.jpg")
        frame.write_bytes(b"image")
        result = self.result(0, 15, "candidate")
        result["assessments"] = {dangerous["id"]: {"found": True, "confidence": "high", "evidence": "=HYPERLINK(\"https://example.invalid\")"}}
        with patch("video_checker.timeline_service.analyze_multi_segment", return_value=result):
            timeline_service.record_segment(
                dangerous_session["id"], "w0", 0, 15,
                [{"index": 0, "path": str(frame), "offset": 0}], "danger-hash", now=NOW,
            )
        path = export_session(dangerous_session["id"], "csv")
        self.addCleanup(path.unlink, missing_ok=True)
        rows = list(csv.DictReader(io.StringIO(path.read_text(encoding="utf-8-sig"))))
        self.assertEqual(rows[0]["behavior_name"], "'=2+2")
        self.assertTrue(rows[0]["evidence_summary"].startswith("'=HYPERLINK"))
        for row in rows:
            for value in row.values():
                self.assertFalse(value.startswith(("=", "+", "-", "@")))

    def test_history_date_uses_requested_timezone(self):
        late = datetime(2026, 12, 4, 16, 30, tzinfo=timezone.utc)
        session = timeline_service.create_session([self.behavior["id"]], 15, 1, 1, "Asia/Shanghai", now=late)
        local = timeline_service.list_sessions(date="2026-12-05", timezone="Asia/Shanghai")
        utc = timeline_service.list_sessions(date="2026-12-04", timezone="UTC")
        self.assertIn(session["id"], [item["id"] for item in local["items"]])
        self.assertIn(session["id"], [item["id"] for item in utc["items"]])
        self.assertNotIn(session["id"], [item["id"] for item in timeline_service.list_sessions(date="2026-12-04", timezone="Asia/Shanghai")["items"]])

    def test_daily_endpoint_uses_requested_timezone(self):
        self.populate()
        summary = timeline_service.daily_summary("2026-12-05", "Asia/Shanghai")
        self.assertIn(self.behavior["id"], summary)
        self.assertEqual(summary[self.behavior["id"]]["event_count"], 1)


if __name__ == "__main__":
    unittest.main()
