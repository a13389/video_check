import hashlib
import os
import sqlite3
import tempfile
import threading
import unittest
import uuid
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

from video_checker import behavior_store
from video_checker import evidence_store


def valid_behavior(kind="continuous"):
    return {
        "name": "测试行为", "kind": kind, "evidence_prompt": "测试依据",
        "exclusions": "", "enabled": True, "include_daily_summary": True,
        "merge_gap_seconds": 30, "pair_window_seconds": 60, "group_gap_seconds": 120,
    }


class EvidenceStoreTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp_dir.cleanup)
        self.root = Path(self.temp_dir.name, "evidence")
        self.database = Path(self.temp_dir.name, "timeline-test.db")
        for target, value in (
            ("video_checker.settings.DATABASE_PATH", self.database),
            ("video_checker.evidence_store.EVIDENCE_ROOT", self.root),
        ):
            patcher = patch(target, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.behavior = behavior_store.create_behavior(valid_behavior())
        self.session_id = str(uuid.uuid4())
        now = datetime.now(timezone.utc).isoformat()
        with closing(evidence_store.open_timeline_database()) as connection:
            connection.execute(
                """INSERT INTO detection_sessions (
                    id, started_at, segment_seconds, fps, workers, provider, model,
                    created_at, updated_at
                ) VALUES (?, ?, 15, 1, 1, 'dashscope', 'test', ?, ?)""",
                (self.session_id, now, now, now),
            )
            connection.commit()

    def make_frame(self, index, content=None, precision="captured"):
        path = Path(self.temp_dir.name, f"source-{index}.jpg")
        data = content if content is not None else f"jpeg-{index}".encode()
        path.write_bytes(data)
        return {
            "index": index, "path": str(path), "offset": index * 0.5,
            "time_precision": precision, "data": data,
        }

    def persist(self, index, window_id=None, behavior_id=None, kind=None):
        return evidence_store.persist_candidate_frame(
            self.make_frame(index), self.session_id, window_id or f"w{index}",
            behavior_id or self.behavior["id"],
        )

    def set_evidence_limit_gib(self, value):
        with closing(evidence_store.open_timeline_database()) as connection:
            connection.execute(
                """INSERT INTO app_state (key, value) VALUES ('evidence_limit_gib', ?)
                   ON CONFLICT(key) DO UPDATE SET value = excluded.value""",
                (str(value),),
            )
            connection.commit()

    def commit_observation(self, window_id, status="success"):
        now = datetime.now(timezone.utc).isoformat()
        with closing(evidence_store.open_timeline_database()) as connection:
            connection.execute(
                """INSERT INTO segment_observations (
                    session_id, window_id, start_offset, end_offset, status,
                    created_at, updated_at
                ) VALUES (?, ?, 0, 15, ?, ?, ?)""",
                (self.session_id, window_id, status, now, now),
            )
            connection.commit()

    def make_event(self, record_type="event", count=10, kind="continuous"):
        event = {
            "event_id": str(uuid.uuid4()), "record_type": record_type,
            "kind": kind, "source_window_ids": [f"w{index}" for index in range(count)],
        }
        with closing(evidence_store.open_timeline_database()) as connection:
            connection.execute(
                """INSERT INTO behavior_events (
                    event_id, session_id, behavior_id, behavior_version, record_type,
                    start_offset, end_offset, state
                ) VALUES (?, ?, ?, 1, ?, 0, 15, 'final')""",
                (event["event_id"], self.session_id, self.behavior["id"], record_type),
            )
            connection.commit()
        return event

    def test_persists_only_selected_actual_frame_with_metadata_and_permissions(self):
        selected = evidence_store.select_candidate_frame(
            [self.make_frame(index) for index in (0, 2, 4)], [0, 2, 4]
        )
        record = evidence_store.persist_candidate_frame(
            selected, self.session_id, "w0", self.behavior["id"]
        )
        self.assertEqual(record["frame_index"], 2)
        self.assertEqual(record["captured_offset"], 1)
        self.assertEqual(record["time_precision"], "captured")
        self.assertEqual(record["sha256"], hashlib.sha256(b"jpeg-2").hexdigest())
        self.assertEqual([path.name for path in self.root.iterdir()], [Path(record["storage_path"]).name])
        if os.name == "posix":
            self.assertEqual(self.root.stat().st_mode & 0o777, 0o700)
            self.assertEqual(evidence_store.open_evidence(record["id"]).stat().st_mode & 0o777, 0o600)

    def test_trims_continuous_instant_and_candidate_evidence(self):
        for index in range(10):
            self.persist(index)
            self.commit_observation(f"w{index}")
        continuous = self.make_event()
        evidence_store.sync_event_evidence(self.session_id, self.behavior["id"], [continuous])
        with closing(evidence_store.open_timeline_database()) as connection:
            rows = connection.execute(
                "SELECT * FROM evidence_frames WHERE event_id = ? ORDER BY frame_index",
                (continuous["event_id"],),
            ).fetchall()
            event = connection.execute(
                "SELECT cover_evidence_id FROM behavior_events WHERE event_id = ?",
                (continuous["event_id"],),
            ).fetchone()
        self.assertEqual([row["frame_index"] for row in rows], [0, 1, 3, 5, 6, 8])
        self.assertEqual(event["cover_evidence_id"], rows[3]["id"])
        self.assertEqual(evidence_store.evidence_usage()["file_count"], 6)

        for index in range(10, 14):
            self.persist(index)
            self.commit_observation(f"w{index}")
        instant = self.make_event(count=4, kind="instant")
        instant["source_window_ids"] = ["w10", "w11", "w12", "w13"]
        evidence_store.sync_event_evidence(self.session_id, self.behavior["id"], [instant])
        with closing(evidence_store.open_timeline_database()) as connection:
            instant_count = connection.execute(
                "SELECT COUNT(*) FROM evidence_frames WHERE event_id = ?",
                (instant["event_id"],),
            ).fetchone()[0]
        self.assertEqual(instant_count, 3)

        for index in range(20, 23):
            self.persist(index)
            self.commit_observation(f"w{index}")
        candidate = self.make_event(record_type="candidate", count=3)
        candidate["source_window_ids"] = ["w20", "w21", "w22"]
        evidence_store.sync_event_evidence(self.session_id, self.behavior["id"], [candidate])
        with closing(evidence_store.open_timeline_database()) as connection:
            candidate_count = connection.execute(
                "SELECT COUNT(*) FROM evidence_frames WHERE event_id = ?",
                (candidate["event_id"],),
            ).fetchone()[0]
        self.assertEqual(candidate_count, 1)

    def test_sync_preserves_evidence_whose_observation_is_not_committed(self):
        first = self.persist(0)
        self.commit_observation("w0")
        event = self.make_event(count=1)
        pending = self.persist(1)

        evidence_store.sync_event_evidence(self.session_id, self.behavior["id"], [event])

        with closing(evidence_store.open_timeline_database()) as connection:
            pending_row = connection.execute(
                "SELECT event_id FROM evidence_frames WHERE id = ?", (pending["id"],)
            ).fetchone()
        self.assertIsNotNone(pending_row)
        self.assertIsNone(pending_row["event_id"])
        self.assertTrue((self.root / pending["storage_path"]).is_file())

        self.commit_observation("w1", status="error")
        event["source_window_ids"].append("w1")
        evidence_store.sync_event_evidence(self.session_id, self.behavior["id"], [event])

        with closing(evidence_store.open_timeline_database()) as connection:
            rows = connection.execute(
                "SELECT id FROM evidence_frames WHERE event_id = ? ORDER BY frame_index",
                (event["event_id"],),
            ).fetchall()
        self.assertEqual([row["id"] for row in rows], [first["id"], pending["id"]])
        self.assertTrue((self.root / first["storage_path"]).is_file())
        self.assertTrue((self.root / pending["storage_path"]).is_file())

    def test_quota_rejects_new_image_without_deleting_old_images(self):
        first = self.persist(0)
        usage = evidence_store.evidence_usage()["bytes"]
        self.set_evidence_limit_gib(1)
        with patch("video_checker.evidence_store.GIB_BYTES", usage + 1):
            with self.assertRaises(evidence_store.EvidenceCapacityError):
                self.persist(1)
        self.assertTrue(evidence_store.open_evidence(first["id"]).is_file())
        self.assertEqual(evidence_store.evidence_usage()["file_count"], 1)

    def test_configured_evidence_limit_controls_usage_and_new_writes(self):
        self.set_evidence_limit_gib(1)
        with patch("video_checker.evidence_store.GIB_BYTES", 8):
            first = evidence_store.persist_candidate_frame(
                self.make_frame(0, content=b"123456"), self.session_id, "w0",
                self.behavior["id"],
            )
            self.assertEqual(evidence_store.evidence_usage()["limit_bytes"], 8)
            with self.assertRaises(evidence_store.EvidenceCapacityError):
                evidence_store.persist_candidate_frame(
                    self.make_frame(1, content=b"1234"), self.session_id, "w1",
                    self.behavior["id"],
                )
            self.assertTrue(evidence_store.open_evidence(first["id"]).is_file())
            self.assertEqual(
                evidence_store.evidence_usage(),
                {"file_count": 1, "bytes": 6, "limit_bytes": 8},
            )
            self.assertEqual(
                [path.name for path in self.root.glob("*.jpg")],
                [Path(first["storage_path"]).name],
            )

    def test_concurrent_writes_allow_only_one_to_use_remaining_quota(self):
        self.set_evidence_limit_gib(1)
        with patch("video_checker.evidence_store.GIB_BYTES", 8):
            evidence_store.persist_candidate_frame(
                self.make_frame(0, content=b"12"), self.session_id, "w0",
                self.behavior["id"],
            )
            frames = [
                self.make_frame(index, content=b"123456") for index in (1, 2)
            ]
            barrier = threading.Barrier(2)

            def contend(frame):
                barrier.wait()
                try:
                    evidence_store.persist_candidate_frame(
                        frame, self.session_id, f"w{frame['index']}", self.behavior["id"]
                    )
                except evidence_store.EvidenceCapacityError:
                    return "capacity"
                return "stored"

            with ThreadPoolExecutor(max_workers=2) as executor:
                futures = [executor.submit(contend, frame) for frame in frames]
                outcomes = [future.result(timeout=10) for future in futures]

            self.assertCountEqual(outcomes, ["stored", "capacity"])
            self.assertEqual(
                evidence_store.evidence_usage(),
                {"file_count": 2, "bytes": 8, "limit_bytes": 8},
            )
            self.assertEqual(len(list(self.root.glob("*.jpg"))), 2)

    def test_open_rejects_invalid_ids_missing_and_unsafe_paths(self):
        record = self.persist(0)
        with self.assertRaises(evidence_store.EvidenceNotFoundError):
            evidence_store.open_evidence("not-a-uuid")
        with self.assertRaises(evidence_store.EvidenceNotFoundError):
            evidence_store.open_evidence(str(uuid.uuid4()))
        with closing(evidence_store.open_timeline_database()) as connection:
            for unsafe in (str(Path(self.temp_dir.name, "absolute.jpg")), "../secret.jpg"):
                with self.subTest(unsafe=unsafe):
                    connection.execute(
                        "UPDATE evidence_frames SET storage_path = ? WHERE id = ?",
                        (unsafe, record["id"]),
                    )
                    connection.commit()
                    with self.assertRaises(evidence_store.EvidenceSecurityError):
                        evidence_store.open_evidence(record["id"])

    def test_database_failure_removes_new_file_and_text_database_remains_usable(self):
        before = evidence_store.evidence_usage()["file_count"]
        with patch(
            "video_checker.evidence_store.open_timeline_database",
            side_effect=sqlite3.Error("transaction failed"),
        ):
            with self.assertRaises(sqlite3.Error):
                self.persist(0)
        self.assertEqual(evidence_store.evidence_usage()["file_count"], before)
        self.assertEqual(list(self.root.glob("*.jpg")), [])

    def test_failed_unlink_stays_queued_until_retry(self):
        record = self.persist(0)
        relative_path = record["storage_path"]
        evidence_store.queue_file_deletion(relative_path)
        with patch("pathlib.Path.unlink", side_effect=OSError("busy")):
            result = evidence_store.process_deletion_queue()
        self.assertEqual(result["pending"], 1)
        with closing(evidence_store.open_timeline_database()) as connection:
            error = connection.execute(
                "SELECT last_error FROM pending_file_deletions WHERE path = ?",
                (relative_path,),
            ).fetchone()[0]
        self.assertIn("busy", error)
        result = evidence_store.process_deletion_queue()
        self.assertEqual(result["pending"], 0)
        self.assertFalse((self.root / relative_path).exists())

    def test_orphan_cleanup_only_removes_old_unregistered_root_files(self):
        old = self.root
        old.mkdir(parents=True)
        orphan = old / "orphan.jpg"
        recent = old / "recent.jpg"
        orphan.write_bytes(b"old")
        recent.write_bytes(b"new")
        past = (datetime.now(timezone.utc) - timedelta(hours=25)).timestamp()
        os.utime(orphan, (past, past))
        evidence_store.cleanup_orphan_files()
        self.assertFalse(orphan.exists())
        self.assertTrue(recent.exists())


if __name__ == "__main__":
    unittest.main()
