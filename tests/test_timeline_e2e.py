import io
import json
import os
import tempfile
import unittest
import zipfile
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

from video_checker.api import app
from video_checker.timeline_store import open_timeline_database


class TimelineEndToEndTests(unittest.TestCase):
    def test_mocked_custom_behavior_to_event_export_and_physical_delete(self):
        with tempfile.TemporaryDirectory() as tmp_dir:
            root = Path(tmp_dir)
            with (
                patch("video_checker.settings.DATABASE_PATH", root / "test.db"),
                patch("video_checker.evidence_store.EVIDENCE_ROOT", root / "evidence"),
                patch.dict(os.environ, {"DASHSCOPE_API_KEY": "test-key"}, clear=False),
            ):
                client = TestClient(app)
                payload = {
                    "name": "阅读", "kind": "continuous", "evidence_prompt": "正在阅读书籍",
                    "exclusions": "仅拿着书不算", "enabled": True, "include_daily_summary": True,
                    "merge_gap_seconds": 30, "pair_window_seconds": 60, "group_gap_seconds": 120,
                }
                created = client.post("/behaviors", json=payload)
                self.assertEqual(created.status_code, 201)
                second = client.post("/behaviors", json={**payload, "name": "用餐"})
                ids = [created.json()["id"], second.json()["id"]]
                started = client.post("/timeline/sessions", json={
                    "behavior_ids": ids, "segment": 15, "fps": 1, "workers": 1,
                    "timezone": "Asia/Shanghai",
                })
                self.assertEqual(started.status_code, 201)
                session_id = started.json()["id"]

                def analyze(_provider, _key, behaviors, start, end, _frames):
                    return {
                        "start": start, "end": end, "status": "success",
                        "assessments": {
                            behavior["id"]: {
                                "found": True, "confidence": "high",
                                "evidence": f"{behavior['name']}画面",
                            } for behavior in behaviors
                        },
                        "error_type": "", "error_detail": "", "used_frame_indices": [0],
                    }

                with patch("video_checker.timeline_service.analyze_multi_segment", side_effect=analyze) as model:
                    for index in range(2):
                        response = client.post(
                            f"/timeline/sessions/{session_id}/segments",
                            data={"window_id": f"w{index}", "start": str(index * 15), "end": str((index + 1) * 15), "frame_offsets": json.dumps([index * 15 + 0.25])},
                            files=[("frames", ("frame.jpg", b"\xff\xd8\xffmock-image", "image/jpeg"))],
                        )
                        self.assertEqual(response.status_code, 200)
                self.assertEqual(model.call_count, 2)
                detail = client.get(f"/timeline/sessions/{session_id}").json()
                self.assertEqual(len(detail["events"]), 2)
                self.assertTrue(all(item["record_type"] == "event" for item in detail["events"]))
                self.assertGreaterEqual(len(detail["evidence"]), 2)
                evidence_id = detail["evidence"][0]["id"]
                image = client.get(f"/evidence/{evidence_id}")
                self.assertEqual(image.status_code, 200)
                self.assertEqual(image.content, b"\xff\xd8\xffmock-image")
                evidence_path = root / "evidence" / f"{evidence_id}.jpg"
                self.assertTrue(evidence_path.exists())

                nested_error = f"PermissionError: 无权写入 {root / 'evidence' / 'denied.jpg'}；E2E中文摘要保留"
                event_error = f"OSError: {tempfile.gettempdir()} 读取失败；E2E事件摘要保留"
                with closing(open_timeline_database()) as connection, connection:
                    connection.execute(
                        """UPDATE segment_observations
                           SET evidence_errors_json = ?, error_detail = ?
                           WHERE session_id = ? AND window_id = 'w0'""",
                        (json.dumps({"nested": [nested_error]}, ensure_ascii=False),
                         nested_error, session_id),
                    )
                    connection.execute(
                        """UPDATE segment_observations SET status = 'error', error_detail = ?
                           WHERE session_id = ? AND window_id = 'w1'""",
                        (event_error, session_id),
                    )
                    connection.execute(
                        "UPDATE behavior_events SET evidence_error = ? WHERE session_id = ?",
                        (event_error, session_id),
                    )
                source_before = client.get(f"/timeline/sessions/{session_id}").json()
                self.assertEqual(source_before["observations"][0]["error_detail"], nested_error)
                placeholder = "[服务端路径已移除]"
                sensitive_paths = {
                    str(root), str(root.resolve()), tempfile.gettempdir(),
                    str(Path(tempfile.gettempdir()).resolve()), str(evidence_path),
                    str(evidence_path.resolve()),
                }

                history = client.get("/timeline/sessions").json()
                self.assertEqual(history["total"], 1)
                self.assertEqual(history["items"][0]["id"], session_id)
                for format in ("json", "csv", "zip"):
                    exported = client.get(f"/timeline/sessions/{session_id}/export?format={format}")
                    self.assertEqual(exported.status_code, 200)
                    self.assertNotIn(tmp_dir.encode(), exported.content)
                    text_entries = {}
                    if format == "json":
                        text_entries["report.json"] = exported.content.decode("utf-8")
                        self.assertEqual(len(json.loads(exported.content)["events"]), 2)
                    elif format == "csv":
                        text_entries["events.csv"] = exported.content.decode("utf-8")
                        self.assertTrue(exported.content.startswith(b"\xef\xbb\xbf"))
                    else:
                        with zipfile.ZipFile(io.BytesIO(exported.content)) as archive:
                            self.assertIn(f"evidence/{evidence_id}.jpg", archive.namelist())
                            self.assertEqual(
                                archive.read(f"evidence/{evidence_id}.jpg"),
                                b"\xff\xd8\xffmock-image",
                            )
                            for name in archive.namelist():
                                if name.endswith((".json", ".csv")):
                                    text_entries[name] = archive.read(name).decode("utf-8")
                    for name, text in text_entries.items():
                        with self.subTest(format=format, entry=name):
                            for sensitive_path in sensitive_paths:
                                self.assertNotIn(sensitive_path, text)
                            if name != "evidence/manifest.json":
                                self.assertIn(placeholder, text)
                                self.assertIn("E2E事件摘要保留", text)
                self.assertEqual(client.get(f"/timeline/sessions/{session_id}").json(), source_before)

                deleted = client.delete(f"/timeline/sessions/{session_id}")
                self.assertEqual(deleted.status_code, 200)
                self.assertEqual(deleted.json()["pending_file_deletions"], 0)
                self.assertFalse(evidence_path.exists())
                self.assertEqual(client.get("/timeline/sessions").json()["total"], 0)
                self.assertEqual(list((root / "evidence").glob("*.jpg")), [])


if __name__ == "__main__":
    unittest.main()
