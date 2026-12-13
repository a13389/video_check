import os
import sqlite3
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

from video_checker import behavior_store, evidence_store, timeline_service, timeline_store


NOW = datetime(2026, 12, 5, 0, 0, tzinfo=timezone.utc)


def behavior_input(name="作业"):
    return {
        "name": name, "kind": "continuous", "evidence_prompt": "正在书写",
        "exclusions": "仅坐着不算", "enabled": True, "include_daily_summary": True,
        "merge_gap_seconds": 30, "pair_window_seconds": 60, "group_gap_seconds": 120,
    }


def analysis_result(start, end, behavior_id, found=True):
    return {
        "start": start, "end": end, "status": "success",
        "assessments": {behavior_id: {
            "found": found, "confidence": "high", "evidence": "画面依据"
        }},
        "error_type": "", "error_detail": "", "used_frame_indices": [0],
    }


class TimelineServiceTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp_dir.cleanup)
        for target, value in (
            ("video_checker.settings.DATABASE_PATH", Path(self.temp_dir.name, "test.db")),
            ("video_checker.evidence_store.EVIDENCE_ROOT", Path(self.temp_dir.name, "evidence")),
        ):
            patcher = patch(target, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.behavior = behavior_store.create_behavior(behavior_input())
        self.env = patch.dict(os.environ, {"DASHSCOPE_API_KEY": "test-key"}, clear=False)
        self.env.start()
        self.addCleanup(self.env.stop)

    def create(self, now=NOW):
        return timeline_service.create_session(
            [self.behavior["id"]], 15, 1, 1, "Asia/Shanghai", now=now
        )

    def test_schema_version_1_migrates_without_losing_existing_rows(self):
        legacy_path = Path(self.temp_dir.name, "legacy.db")
        with closing(sqlite3.connect(legacy_path)) as connection:
            connection.row_factory = sqlite3.Row
            connection.executescript(timeline_store._SCHEMA_SQL)
            connection.execute(
                "CREATE TABLE schema_migrations (version INTEGER PRIMARY KEY)"
            )
            connection.execute("INSERT INTO schema_migrations (version) VALUES (1)")
            timestamp = NOW.isoformat()
            connection.execute(
                """INSERT INTO detection_sessions (
                    id, started_at, segment_seconds, fps, workers, provider, model,
                    created_at, updated_at
                ) VALUES ('legacy', ?, 15, 1, 1, 'dashscope', 'test', ?, ?)""",
                (timestamp, timestamp, timestamp),
            )
            connection.execute(
                """INSERT INTO segment_observations (
                    session_id, window_id, request_hash, start_offset, end_offset,
                    status, created_at, updated_at
                ) VALUES ('legacy', 'w0', 'old-hash', 0, 15, 'success', ?, ?)""",
                (timestamp, timestamp),
            )
            connection.commit()

        with patch("video_checker.settings.DATABASE_PATH", legacy_path):
            with closing(timeline_store.open_timeline_database()) as connection:
                timeline_store.initialize_schema(connection)
                observation = connection.execute(
                    "SELECT request_hash FROM segment_observations WHERE session_id = 'legacy' AND window_id = 'w0'"
                ).fetchone()
                versions = [row[0] for row in connection.execute(
                    "SELECT version FROM schema_migrations ORDER BY version"
                )]
                claim_table = connection.execute(
                    "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'segment_request_claims'"
                ).fetchone()
            with closing(timeline_store.open_timeline_database()) as connection:
                repeated_versions = connection.execute(
                    "SELECT COUNT(*) FROM schema_migrations"
                ).fetchone()[0]

        self.assertEqual(observation["request_hash"], "old-hash")
        self.assertEqual(versions, [1, 2, 3, 4])
        self.assertIsNotNone(claim_table)
        self.assertEqual(repeated_versions, 4)

    def test_applied_schema_initialization_does_not_wait_for_migration_write_lock(self):
        database_path = Path(self.temp_dir.name, "applied-schema.db")
        with patch("video_checker.settings.DATABASE_PATH", database_path):
            with closing(timeline_store.open_timeline_database()):
                pass
            with closing(timeline_store.open_timeline_database()) as blocker:
                blocker.execute("BEGIN IMMEDIATE")
                with closing(sqlite3.connect(database_path, timeout=0.1)) as reader:
                    reader.row_factory = sqlite3.Row
                    try:
                        timeline_store.initialize_schema(reader)
                    except sqlite3.OperationalError as error:
                        self.fail(f"已应用 schema 的读取不应等待迁移写锁：{error}")
                    versions = [row[0] for row in reader.execute(
                        "SELECT version FROM schema_migrations ORDER BY version"
                    )]

        self.assertEqual(versions, [1, 2, 3, 4])

    def test_duplicate_skipped_retry_returns_one_observation_without_lock(self):
        session = self.create()
        first = timeline_service.record_skipped(
            session["id"], "w0", 0, 15, "queue_full", "队列已满", now=NOW
        )
        try:
            retry = timeline_service.record_skipped(
                session["id"], "w0", 0, 15, "queue_full", "队列已满", now=NOW
            )
        except sqlite3.OperationalError as error:
            self.fail(f"相同跳过窗口的幂等重试不应自锁：{error}")

        self.assertEqual(first["observations"][0]["window_id"], "w0")
        self.assertEqual(len(retry["observations"]), 1)
        self.assertEqual(retry["observations"][0]["status"], "skipped")

    def test_completed_same_hash_retry_returns_report_but_new_window_conflicts(self):
        session = self.create()
        frames = [{"index": 0, "data": b"frame", "offset": 0}]
        with patch(
            "video_checker.timeline_service.analyze_multi_segment",
            return_value=analysis_result(0, 15, self.behavior["id"]),
        ) as analyze:
            first = timeline_service.record_segment(
                session["id"], "w0", 0, 15, frames, "same-hash", now=NOW
            )
            timeline_service.stop_session(session["id"], 15, 15, now=NOW)
            completed = timeline_service.finish_session(session["id"], now=NOW)
            try:
                retry = timeline_service.record_segment(
                    session["id"], "w0", 0, 15, frames, "same-hash", now=NOW
                )
            except timeline_service.SessionConflictError as error:
                self.fail(f"已完成会话的同 hash 重试应返回已有报告：{error}")
            with self.assertRaises(timeline_service.SessionConflictError):
                timeline_service.record_segment(
                    session["id"], "new-window", 15, 30, frames, "new-hash", now=NOW
                )

        self.assertEqual(completed["status"], "completed")
        self.assertEqual(retry["status"], "completed")
        self.assertEqual(
            retry["observations"][0]["request_hash"],
            first["observations"][0]["request_hash"],
        )
        self.assertEqual(analyze.call_count, 1)

    def test_create_session_with_custom_started_at(self):
        custom = datetime(2024, 1, 2, 9, 0, tzinfo=timezone.utc)
        session = timeline_service.create_session(
            [self.behavior["id"]], 15, 1, 1, "Asia/Shanghai", now=NOW, started_at=custom
        )
        self.assertEqual(session["started_at"], custom.isoformat())

    def test_record_segment_returns_next_window(self):
        session = self.create()
        frames = [{"index": 0, "data": b"frame", "offset": 0}]
        with patch(
            "video_checker.timeline_service.analyze_multi_segment",
            return_value=analysis_result(0, 15, self.behavior["id"]),
        ):
            result = timeline_service.record_segment(
                session["id"], "w0", 0, 15, frames, "next-window-hash", now=NOW
            )
        self.assertIn("next_window", result)
        self.assertGreater(result["next_window"]["segment_seconds"], 0)
        self.assertGreater(result["next_window"]["fps"], 0)

    def test_partially_applied_version_2_migration_recovers(self):
        database_path = Path(self.temp_dir.name, "partial-migration.db")
        with closing(sqlite3.connect(database_path)) as connection:
            connection.executescript(timeline_store._SCHEMA_SQL)
            connection.execute(
                "CREATE TABLE schema_migrations (version INTEGER PRIMARY KEY)"
            )
            connection.execute("INSERT INTO schema_migrations (version) VALUES (1)")
            # 模拟 DDL 已执行、version 2 行尚未写入的崩溃中间态。
            connection.execute(timeline_store._CLAIM_SCHEMA_SQL)
            connection.commit()

        try:
            with patch("video_checker.settings.DATABASE_PATH", database_path):
                with closing(timeline_store.open_timeline_database()) as connection:
                    versions = [row[0] for row in connection.execute(
                        "SELECT version FROM schema_migrations ORDER BY version"
                    )]
                    claim_table = connection.execute(
                        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'segment_request_claims'"
                    ).fetchone()
        except sqlite3.Error as error:
            self.fail(f"部分应用的 version 2 迁移应可恢复：{error}")

        self.assertEqual(versions, [1, 2, 3, 4])
        self.assertIsNotNone(claim_table)

    def test_concurrent_duplicate_segment_calls_model_once_without_orphan_evidence(self):
        session = self.create()
        model_entered = threading.Event()
        release_model = threading.Event()
        attempts = 0

        def blocked_analysis(*_args):
            nonlocal attempts
            attempts += 1
            if attempts == 1:
                model_entered.set()
                if not release_model.wait(10):
                    raise RuntimeError("test timed out waiting to release model")
            return analysis_result(0, 15, self.behavior["id"])

        frame_path = Path(self.temp_dir.name, "duplicate.jpg")
        frame_path.write_bytes(b"duplicate-frame")
        frames = [{"index": 0, "path": str(frame_path), "offset": 0}]
        with patch(
            "video_checker.timeline_service.analyze_multi_segment",
            side_effect=blocked_analysis,
        ) as analyze:
            with ThreadPoolExecutor(max_workers=1) as executor:
                first = executor.submit(
                    timeline_service.record_segment,
                    session["id"], "w0", 0, 15, frames, "same-hash", now=NOW,
                )
                self.assertTrue(model_entered.wait(5))
                try:
                    with self.assertRaises(timeline_service.SessionConflictError):
                        timeline_service.record_segment(
                            session["id"], "w0", 0, 15, frames, "same-hash", now=NOW
                        )
                finally:
                    release_model.set()
                result = first.result(timeout=10)

        self.assertEqual(analyze.call_count, 1)
        self.assertEqual(len(result["observations"]), 1)
        event_ids = {item["event_id"] for item in result["events"]}
        self.assertTrue(event_ids)
        self.assertTrue(result["evidence"])
        self.assertTrue(all(item["event_id"] in event_ids for item in result["evidence"]))
        root = Path(self.temp_dir.name, "evidence")
        self.assertEqual(
            {path.name for path in root.glob("*.jpg")},
            {Path(item["storage_path"]).name for item in result["evidence"]},
        )

    def test_finish_rejects_active_claim_and_failed_commit_releases_claim(self):
        session = self.create()
        timeline_service.stop_session(session["id"], 15, 15, now=NOW)
        model_entered = threading.Event()
        release_model = threading.Event()
        attempts = 0

        def analysis_with_failure(*_args):
            nonlocal attempts
            attempts += 1
            if attempts == 1:
                model_entered.set()
                if not release_model.wait(10):
                    raise RuntimeError("test timed out waiting to release model")
            return analysis_result(0, 15, self.behavior["id"])

        frame_path = Path(self.temp_dir.name, "rollback.jpg")
        frame_path.write_bytes(b"rollback-frame")
        frames = [{"index": 0, "path": str(frame_path), "offset": 0}]
        with patch(
            "video_checker.timeline_service.analyze_multi_segment",
            side_effect=analysis_with_failure,
        ) as analyze:
            with ThreadPoolExecutor(max_workers=1) as executor:
                first = executor.submit(
                    timeline_service.record_segment,
                    session["id"], "w0", 0, 15, frames, "same-hash", now=NOW,
                )
                self.assertTrue(model_entered.wait(5))
                try:
                    with self.assertRaisesRegex(
                        timeline_service.SessionConflictError, "仍有窗口正在处理中"
                    ):
                        timeline_service.finish_session(session["id"], now=NOW)
                    with patch(
                        "video_checker.timeline_service._replace_events",
                        side_effect=sqlite3.Error("final write failed"),
                    ):
                        release_model.set()
                        with self.assertRaisesRegex(sqlite3.Error, "final write failed"):
                            first.result(timeout=10)
                finally:
                    release_model.set()

            with closing(timeline_store.open_timeline_database()) as connection:
                self.assertEqual(connection.execute(
                    "SELECT COUNT(*) FROM segment_request_claims WHERE session_id = ?",
                    (session["id"],),
                ).fetchone()[0], 0)
                self.assertEqual(connection.execute(
                    "SELECT COUNT(*) FROM segment_observations WHERE session_id = ?",
                    (session["id"],),
                ).fetchone()[0], 0)
            self.assertEqual(list(Path(self.temp_dir.name, "evidence").glob("*.jpg")), [])

            retry = timeline_service.record_segment(
                session["id"], "w0", 0, 15, frames, "same-hash", now=NOW
            )

        self.assertEqual(analyze.call_count, 2)
        self.assertEqual(len(retry["observations"]), 1)
        self.assertEqual(retry["observations"][0]["request_hash"], "same-hash")

    def test_record_skipped_conflicts_with_processing_claim(self):
        session = self.create()
        model_entered = threading.Event()
        release_model = threading.Event()

        def blocked_analysis(*_args):
            model_entered.set()
            if not release_model.wait(10):
                raise RuntimeError("test timed out waiting to release model")
            return analysis_result(0, 15, self.behavior["id"])

        frames = [{"index": 0, "data": b"frame", "offset": 0}]
        with patch(
            "video_checker.timeline_service.analyze_multi_segment",
            side_effect=blocked_analysis,
        ) as analyze:
            with ThreadPoolExecutor(max_workers=1) as executor:
                first = executor.submit(
                    timeline_service.record_segment,
                    session["id"], "w0", 0, 15, frames, "same-hash", now=NOW,
                )
                self.assertTrue(model_entered.wait(5))
                try:
                    with self.assertRaises(timeline_service.SessionConflictError):
                        timeline_service.record_skipped(
                            session["id"], "w0", 0, 15, "queue_full", "队列已满", now=NOW
                        )
                finally:
                    release_model.set()
                result = first.result(timeout=10)

        self.assertEqual(analyze.call_count, 1)
        self.assertEqual(result["observations"][0]["status"], "success")

    def test_session_snapshot_and_terminal_state_reject_writes(self):
        session = self.create()
        self.assertEqual(session["status"], "running")
        self.assertEqual(session["behaviors"][0]["version"], 1)
        behavior_store.update_behavior(
            self.behavior["id"], {**behavior_input(), "name": "新名称"}
        )
        stopped = timeline_service.stop_session(session["id"], 15, 15, now=NOW)
        self.assertEqual(stopped["status"], "stopping")
        completed = timeline_service.finish_session(session["id"], now=NOW)
        self.assertEqual(completed["status"], "completed")
        self.assertEqual(completed["behaviors"][0]["name"], "作业")
        with self.assertRaises(timeline_service.SessionConflictError):
            timeline_service.heartbeat(session["id"], 15, 1, now=NOW)
        with self.assertRaises(timeline_service.SessionConflictError):
            timeline_service.record_segment(
                session["id"], "late", 15, 30, [], "hash", now=NOW
            )

    def test_heartbeat_expiration_preserves_stopping_requests_and_heartbeat_end(self):
        session = self.create()
        running = timeline_service.reconcile_interrupted_sessions(NOW + timedelta(seconds=29))
        self.assertEqual(running, 0)
        interrupted = timeline_service.reconcile_interrupted_sessions(NOW + timedelta(seconds=31))
        self.assertEqual(interrupted, 1)
        detail = timeline_service.get_session(session["id"])
        self.assertEqual(detail["status"], "interrupted")
        self.assertEqual(detail["ended_at"], NOW.isoformat())
        self.assertEqual(detail["observations"], [])

        second = self.create()
        timeline_service.stop_session(second["id"], 15, 15, now=NOW)
        with patch(
            "video_checker.timeline_service.analyze_multi_segment",
            return_value=analysis_result(0, 15, self.behavior["id"]),
        ), patch(
            "video_checker.timeline_service.persist_candidate_frame",
            side_effect=RuntimeError("disk unavailable"),
        ):
            result = timeline_service.record_segment(
                second["id"], "w0", 0, 15,
                [{"index": 0, "path": "unused.jpg", "offset": 0}],
                "hash", now=NOW + timedelta(seconds=31),
            )
        self.assertEqual(result["status"], "stopping")
        self.assertEqual(result["observations"][0]["status"], "success")
        self.assertEqual(
            timeline_service.reconcile_interrupted_sessions(NOW + timedelta(seconds=401)), 1
        )

    def test_segment_idempotency_and_different_content_conflict(self):
        session = self.create()
        with patch(
            "video_checker.timeline_service.analyze_multi_segment",
            return_value=analysis_result(0, 15, self.behavior["id"]),
        ) as analyze, patch(
            "video_checker.timeline_service.persist_candidate_frame",
            side_effect=RuntimeError("no evidence"),
        ):
            first = timeline_service.record_segment(
                session["id"], "w0", 0, 15,
                [{"index": 0, "path": "0.jpg", "offset": 0}], "same-hash", now=NOW
            )
            second = timeline_service.record_segment(
                session["id"], "w0", 0, 15,
                [{"index": 0, "path": "0.jpg", "offset": 0}], "same-hash", now=NOW
            )
        self.assertEqual(analyze.call_count, 1)
        self.assertEqual(len(second["observations"]), 1)
        self.assertEqual(first["observations"][0]["window_id"], "w0")
        with self.assertRaises(timeline_service.SessionConflictError):
            timeline_service.record_segment(session["id"], "w0", 0, 15, [], "other-hash", now=NOW)

    def test_event_rebuild_removes_stale_ids_and_preserves_text_on_evidence_failure(self):
        session = self.create()
        with patch(
            "video_checker.timeline_service.analyze_multi_segment",
            side_effect=lambda _p, _k, _b, start, end, _f: analysis_result(start, end, self.behavior["id"]),
        ), patch(
            "video_checker.timeline_service.persist_candidate_frame",
            side_effect=RuntimeError("disk unavailable"),
        ):
            timeline_service.record_segment(session["id"], "w0", 0, 15, [{"index": 0, "path": "0.jpg", "offset": 0}], "h0", now=NOW)
            timeline_service.record_segment(session["id"], "w1", 15, 30, [{"index": 0, "path": "1.jpg", "offset": 0}], "h1", now=NOW)
            detail = timeline_service.get_session(session["id"])
            self.assertEqual(len(detail["events"]), 1)
            self.assertEqual(detail["events"][0]["record_type"], "event")
            self.assertEqual(detail["events"][0]["evidence_status"], "missing")
            self.assertIn("disk unavailable", detail["observations"][0]["evidence_errors"][self.behavior["id"]])

    def test_interleaved_segment_sync_uses_latest_events_and_preserves_new_evidence(self):
        session = self.create()
        for index in range(2):
            Path(self.temp_dir.name, f"{index}.jpg").write_bytes(f"frame-{index}".encode())
        original_sync = evidence_store.sync_event_evidence
        entered = False

        def interleaved_sync(session_id, behavior_id, events=None):
            nonlocal entered
            if not entered:
                entered = True
                timeline_service.record_segment(
                    session_id, "w1", 15, 30,
                    [{"index": 0, "path": str(Path(self.temp_dir.name, "1.jpg")), "offset": 15}],
                    "h1", now=NOW,
                )
            return original_sync(session_id, behavior_id, events)

        with patch(
            "video_checker.timeline_service.analyze_multi_segment",
            side_effect=lambda _p, _k, _b, start, end, _f: analysis_result(start, end, self.behavior["id"]),
        ), patch("video_checker.timeline_service.sync_event_evidence", side_effect=interleaved_sync):
            timeline_service.record_segment(
                session["id"], "w0", 0, 15,
                [{"index": 0, "path": str(Path(self.temp_dir.name, "0.jpg")), "offset": 0}],
                "h0", now=NOW,
            )
        detail = timeline_service.get_session(session["id"])
        self.assertEqual(len(detail["events"]), 1)
        event = detail["events"][0]
        self.assertEqual(event["record_type"], "event")
        self.assertEqual(len(detail["evidence"]), 2)
        self.assertTrue(all(item["event_id"] == event["event_id"] for item in detail["evidence"]))
        self.assertTrue(all((Path(self.temp_dir.name, "evidence") / item["storage_path"]).is_file() for item in detail["evidence"]))

    def test_active_session_event_delete_conflicts_until_finish(self):
        session = self.create()
        for index in range(2):
            Path(self.temp_dir.name, f"delete-{index}.jpg").write_bytes(f"frame-{index}".encode())
        with patch(
            "video_checker.timeline_service.analyze_multi_segment",
            side_effect=lambda _p, _k, _b, start, end, _f: analysis_result(
                start, end, self.behavior["id"]
            ),
        ):
            for index in range(2):
                timeline_service.record_segment(
                    session["id"], f"w{index}", index * 15, (index + 1) * 15,
                    [{"index": 0, "path": str(Path(self.temp_dir.name, f"delete-{index}.jpg")), "offset": index * 15}],
                    f"delete-hash-{index}", now=NOW,
                )
        detail = timeline_service.get_session(session["id"])
        self.assertEqual(len(detail["events"]), 1)
        event_id = detail["events"][0]["event_id"]
        evidence_ids = {item["id"] for item in detail["evidence"]}
        self.assertTrue(evidence_ids)

        for status in ("running", "stopping"):
            if status == "stopping":
                timeline_service.stop_session(session["id"], 30, 30, now=NOW)
            with self.subTest(status=status):
                with self.assertRaises(timeline_service.SessionConflictError) as raised:
                    timeline_service.delete_event(event_id)
                self.assertEqual(str(raised.exception), "活动会话结束后才能删除事件")
                current = timeline_service.get_session(session["id"])
                self.assertIn(event_id, {item["event_id"] for item in current["events"]})
                self.assertEqual({item["id"] for item in current["evidence"]}, evidence_ids)
                self.assertTrue(all(
                    (Path(self.temp_dir.name, "evidence") / item["storage_path"]).is_file()
                    for item in current["evidence"]
                ))

        timeline_service.finish_session(session["id"], now=NOW)
        with patch("pathlib.Path.unlink", side_effect=OSError("busy")):
            result = timeline_service.delete_event(event_id)
        self.assertEqual(result["deleted_events"], 1)
        self.assertGreater(result["pending_file_deletions"], 0)
        completed = timeline_service.get_session(session["id"])
        self.assertNotIn(event_id, {item["event_id"] for item in completed["events"]})
        self.assertEqual(completed["evidence"], [])

    def test_skipped_and_finish_only_fill_allocated_gaps(self):
        session = self.create()
        timeline_service.record_skipped(session["id"], "w0", 0, 15, "queue_full", "队列已满", now=NOW)
        stopped = timeline_service.stop_session(session["id"], 45, 45, now=NOW)
        self.assertEqual(stopped["status"], "stopping")
        completed = timeline_service.finish_session(session["id"], now=NOW)
        self.assertEqual(completed["status"], "completed")
        self.assertEqual(len(completed["observations"]), 3)
        self.assertEqual(
            [(item["start_offset"], item["end_offset"]) for item in completed["observations"]],
            [(0, 15), (15, 30), (30, 45)],
        )
        self.assertTrue(all(item["status"] != "success" for item in completed["observations"]))
        self.assertEqual(len(completed["unknown_intervals"]), 3)

    def test_finish_backfills_non_uniform_windows_without_id_collision(self):
        session = self.create()
        timeline_service.record_skipped(session["id"], "window-000000000", 0, 5, "queue_full", "队列已满", now=NOW)
        timeline_service.record_skipped(session["id"], "window-000000001", 5, 15, "queue_full", "队列已满", now=NOW)
        timeline_service.stop_session(session["id"], 15, 15, now=NOW)
        completed = timeline_service.finish_session(session["id"], now=NOW)
        self.assertEqual(completed["status"], "completed")
        self.assertEqual(
            [(item["start_offset"], item["end_offset"], item["status"]) for item in completed["observations"]],
            [(0, 5, "skipped"), (5, 15, "skipped")],
        )

    def test_finish_fills_single_gap_between_non_uniform_observations(self):
        session = self.create()
        timeline_service.record_skipped(session["id"], "w0", 0, 5, "queue_full", "队列已满", now=NOW)
        timeline_service.record_skipped(session["id"], "w2", 10, 15, "queue_full", "队列已满", now=NOW)
        timeline_service.stop_session(session["id"], 15, 15, now=NOW)
        completed = timeline_service.finish_session(session["id"], now=NOW)
        self.assertEqual(completed["status"], "completed")
        self.assertEqual(
            [(item["start_offset"], item["end_offset"], item["status"]) for item in completed["observations"]],
            [(0, 5, "skipped"), (5, 10, "missing"), (10, 15, "skipped")],
        )
        self.assertEqual(len(completed["unknown_intervals"]), 3)

    def test_daily_summary_is_not_limited_to_latest_100_sessions(self):
        target = self.create()
        with patch(
            "video_checker.timeline_service.analyze_multi_segment",
            side_effect=lambda _p, _k, _b, start, end, _f: analysis_result(
                start, end, self.behavior["id"]
            ),
        ):
            for index in range(2):
                timeline_service.record_segment(
                    target["id"], f"w{index}", index * 15, (index + 1) * 15,
                    [], f"summary-hash-{index}", now=NOW,
                )
        timeline_service.stop_session(target["id"], 30, 30, now=NOW)
        timeline_service.finish_session(target["id"], now=NOW + timedelta(seconds=30))

        newer_rows = []
        for index in range(101):
            timestamp = (NOW + timedelta(days=index + 1)).isoformat()
            newer_rows.append((f"newer-{index:03d}", timestamp, timestamp, timestamp, timestamp))
        with closing(timeline_store.open_timeline_database()) as connection, connection:
            connection.executemany(
                """INSERT INTO detection_sessions (
                    id, started_at, ended_at, segment_seconds, fps, workers,
                    provider, model, created_at, updated_at
                ) VALUES (?, ?, ?, 15, 1, 1, 'dashscope', 'test', ?, ?)""",
                newer_rows,
            )

        summary = timeline_service.daily_summary("2026-12-05", "UTC")

        self.assertIn(self.behavior["id"], summary)
        self.assertEqual(summary[self.behavior["id"]], {
            "event_count": 1, "effective_seconds": 30.0, "unknown_seconds": 0.0,
        })


class DailySchemaTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp_dir.cleanup)
        self.database_path = Path(self.temp_dir.name, "daily.db")

    def test_schema_v3_includes_daily_fields(self):
        with patch("video_checker.settings.DATABASE_PATH", self.database_path):
            with closing(timeline_store.open_timeline_database()) as connection:
                columns = {
                    row[1]
                    for row in connection.execute(
                        "PRAGMA table_info(behavior_definitions)"
                    )
                }
                self.assertIn("sampling_policy_json", columns)
                self.assertIn("display_label", columns)
                create_sql = connection.execute(
                    "SELECT sql FROM sqlite_master WHERE name='behavior_definitions'"
                ).fetchone()[0]
                self.assertIn("open_catchall", create_sql)
                job_columns = {
                    row[1]
                    for row in connection.execute(
                        "PRAGMA table_info(daily_detection_jobs)"
                    )
                }
                for column in (
                    "job_id", "session_id", "status", "progress_json",
                    "result_json", "error_detail", "created_at", "updated_at",
                ):
                    self.assertIn(column, job_columns)
                versions = [
                    row[0]
                    for row in connection.execute(
                        "SELECT version FROM schema_migrations ORDER BY version"
                    )
                ]
                self.assertEqual(versions, [1, 2, 3, 4])

    def test_schema_v3_migration_preserves_existing_behavior_rows(self):
        legacy_path = Path(self.temp_dir.name, "v2.db")
        with closing(sqlite3.connect(legacy_path)) as connection:
            connection.executescript(timeline_store._SCHEMA_SQL)
            connection.executescript(timeline_store._CLAIM_SCHEMA_SQL)
            connection.execute(
                "CREATE TABLE schema_migrations (version INTEGER PRIMARY KEY)"
            )
            connection.execute("INSERT INTO schema_migrations (version) VALUES (1)")
            connection.execute("INSERT INTO schema_migrations (version) VALUES (2)")
            timestamp = NOW.isoformat()
            connection.execute(
                """INSERT INTO behavior_definitions (
                    id, name, kind, evidence_prompt, created_at, updated_at
                ) VALUES ('b-legacy', '看书', 'continuous', '正在看书', ?, ?)""",
                (timestamp, timestamp),
            )
            # 会话行为引用旧行为，验证重建表时外键约束不会阻断迁移。
            connection.execute(
                """INSERT INTO detection_sessions (
                    id, started_at, segment_seconds, fps, workers, provider, model,
                    created_at, updated_at
                ) VALUES ('s-legacy', ?, 15, 1, 1, 'dashscope', 'test', ?, ?)""",
                (timestamp, timestamp, timestamp),
            )
            connection.execute(
                """INSERT INTO session_behaviors (
                    session_id, behavior_id, behavior_version, position, snapshot_json
                ) VALUES ('s-legacy', 'b-legacy', 1, 0, '{}')""",
            )
            connection.commit()
        with patch("video_checker.settings.DATABASE_PATH", legacy_path):
            with closing(timeline_store.open_timeline_database()) as connection:
                row = connection.execute(
                    """SELECT name, kind, sampling_policy_json, display_label
                       FROM behavior_definitions WHERE id = 'b-legacy'"""
                ).fetchone()
                linked = connection.execute(
                    "SELECT COUNT(*) FROM session_behaviors WHERE behavior_id = 'b-legacy'"
                ).fetchone()[0]
        self.assertEqual(row[0], "看书")
        self.assertEqual(row[1], "continuous")
        self.assertEqual(row[2], "{}")
        self.assertEqual(row[3], "")
        self.assertEqual(linked, 1)


if __name__ == "__main__":
    unittest.main()
