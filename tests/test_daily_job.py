import os
import tempfile
import threading
import unittest
from contextlib import closing
from datetime import datetime, timezone as dt_timezone
from pathlib import Path
from unittest.mock import patch

from video_checker import behavior_store, daily_job, timeline_service
from video_checker.behaviors import template_id
from video_checker.media import VideoProcessingError
from video_checker.timeline_store import open_timeline_database


class DailyJobTests(unittest.TestCase):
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
        env = patch.dict(os.environ, {"DASHSCOPE_API_KEY": "test-key"}, clear=False)
        env.start()
        self.addCleanup(env.stop)

    def session_id_for_job(self, job_id):
        with closing(open_timeline_database()) as connection:
            row = connection.execute(
                "SELECT session_id FROM daily_detection_jobs WHERE job_id = ?", (job_id,)
            ).fetchone()
        return row["session_id"]

    def frame_files(self, count):
        frames = []
        for index in range(count):
            path = Path(self.temp_dir.name, f"frame_{index:09d}.jpg")
            path.write_bytes(b"frame-data")
            frames.append((float(index), str(path)))
        return frames

    def video_path(self):
        path = Path(self.temp_dir.name, "day.mp4")
        path.write_bytes(b"video-bytes")
        return str(path)

    def fake_analysis(self, hit_behavior_id):
        def analyze(provider_cfg, api_key, behaviors, start, end, frames):
            assessments = {
                item["id"]: {
                    "found": item["id"] == hit_behavior_id,
                    "confidence": "high",
                    "evidence": "在书桌前" if item["id"] == hit_behavior_id else "未见行为",
                }
                for item in behaviors
            }
            return {
                "start": start, "end": end, "status": "success",
                "assessments": assessments,
                "error_type": "", "error_detail": "",
                "used_frame_indices": [frames[0]["index"]],
            }
        return analyze

    def test_submit_rejects_more_than_eight_enabled_behaviors(self):
        behavior_store.create_behavior({
            "name": "第九个行为",
            "kind": "instant",
            "evidence_prompt": "出现新增事件",
            "exclusions": "",
        })
        with self.assertRaisesRegex(
            ValueError, "启用中的行为超过 8 个（9 个），请到行为管理精简后再检测"
        ):
            daily_job.submit_daily_detection(
                self.video_path(), None, "Asia/Shanghai", None, 1
            )

    def test_submit_rejects_zero_enabled_behaviors(self):
        for row in behavior_store.list_behaviors():
            behavior_store.disable_behavior(row["id"])
        with self.assertRaisesRegex(ValueError, "没有启用的全天行为"):
            daily_job.submit_daily_detection(
                self.video_path(), None, "Asia/Shanghai", None, 1
            )

    def test_offline_job_lifecycle(self):
        frames = self.frame_files(6)
        reading_id = template_id("homework")
        with (
            patch("video_checker.daily_job.extract_frames", return_value=frames),
            patch(
                "video_checker.timeline_service.analyze_multi_segment",
                side_effect=self.fake_analysis(reading_id),
            ),
        ):
            job_id = daily_job.submit_daily_detection(
                self.video_path(), None, "Asia/Shanghai", "test", workers=2
            )
            self.assertEqual(daily_job.get_job_status(job_id)["status"], "queued")
            daily_job.run_daily_job(job_id)
            result = daily_job.get_job_result(job_id)

        self.assertEqual(result["status"], "completed")
        self.assertIn("activities", result)
        self.assertIn("pending_candidates", result)
        self.assertEqual(len(result["activities"]), 1)
        self.assertEqual(result["activities"][0]["activity"], "在桌子前看书/写作业")
        self.assertEqual(
            daily_job.get_job_status(job_id)["progress"],
            {"processed": 2, "total": 2},
        )

    def test_failed_job_records_error(self):
        with patch(
            "video_checker.daily_job.extract_frames",
            side_effect=VideoProcessingError("视频损坏"),
        ):
            job_id = daily_job.submit_daily_detection(
                self.video_path(), None, "Asia/Shanghai", "test", workers=1
            )
            daily_job.run_daily_job(job_id)
        status = daily_job.get_job_status(job_id)
        self.assertEqual(status["status"], "failed")
        self.assertIn("视频损坏", status["error_detail"])
        self.assertIsNone(daily_job.get_job_result(job_id))
        session_id = self.session_id_for_job(job_id)
        self.assertEqual(timeline_service.get_session(session_id)["status"], "interrupted")

    def test_failed_job_cleanup_preserves_terminal_session(self):
        job_id = daily_job.submit_daily_detection(
            self.video_path(), None, "Asia/Shanghai", "test", workers=1
        )
        session_id = self.session_id_for_job(job_id)
        timeline_service.stop_session(session_id, 0, 0)
        terminal = timeline_service.finish_session(session_id)
        with patch(
            "video_checker.daily_job.extract_frames",
            side_effect=VideoProcessingError("视频损坏"),
        ):
            daily_job.run_daily_job(job_id)
        preserved = timeline_service.get_session(session_id)
        self.assertEqual(preserved["status"], terminal["status"])
        self.assertEqual(preserved["ended_at"], terminal["ended_at"])

    def test_unknown_intervals_merged_per_window_in_result(self):
        frames = self.frame_files(6)

        def error_analysis(provider_cfg, api_key, behaviors, start, end, frames):
            return {
                "start": start, "end": end, "status": "error",
                "assessments": {
                    item["id"]: {
                        "found": False, "confidence": "error", "evidence": "模型调用失败",
                    }
                    for item in behaviors
                },
                "error_type": "network", "error_detail": "模型调用失败",
                "used_frame_indices": [],
            }

        with (
            patch("video_checker.daily_job.extract_frames", return_value=frames),
            patch(
                "video_checker.timeline_service.analyze_multi_segment",
                side_effect=error_analysis,
            ),
        ):
            job_id = daily_job.submit_daily_detection(
                self.video_path(), None, "Asia/Shanghai", "test", workers=1
            )
            daily_job.run_daily_job(job_id)
            result = daily_job.get_job_result(job_id)

        self.assertEqual(result["status"], "completed")
        unknowns = result["unknown_intervals"]
        self.assertEqual(len(unknowns), 2)
        self.assertEqual(
            [(item["start_offset"], item["end_offset"]) for item in unknowns],
            [(0, 5), (5, 10)],
        )
        self.assertEqual(unknowns[0]["error_detail"], "模型调用失败")
        self.assertEqual(
            set(unknowns[0]["behavior_ids"]),
            set(behavior_store.get_enabled_behavior_ids()),
        )

    def test_successful_windows_without_any_hit_are_unrecognized(self):
        frames = self.frame_files(6)
        with (
            patch("video_checker.daily_job.extract_frames", return_value=frames),
            patch(
                "video_checker.timeline_service.analyze_multi_segment",
                side_effect=self.fake_analysis(None),
            ),
        ):
            job_id = daily_job.submit_daily_detection(
                self.video_path(), None, "Asia/Shanghai", "test", workers=1
            )
            daily_job.run_daily_job(job_id)
            result = daily_job.get_job_result(job_id)

        self.assertEqual(result["status"], "completed")
        self.assertEqual(result["activities"], [])
        self.assertEqual(result["pending_candidates"], [])
        self.assertEqual(len(result["unknown_intervals"]), 2)
        self.assertEqual(
            [item["error_type"] for item in result["unknown_intervals"]],
            ["unrecognized", "unrecognized"],
        )

    def test_new_session_creation_does_not_kill_running_daily_job(self):
        frames = self.frame_files(6)
        reading_id = behavior_store.get_enabled_behavior_ids()[0]
        with patch("video_checker.daily_job.extract_frames", return_value=frames):
            job_id = daily_job.submit_daily_detection(
                self.video_path(), None, "Asia/Shanghai", "test", workers=1
            )
        # 任务运行期间用户开启新的摄像头会话。
        timeline_service.create_session(
            behavior_store.get_enabled_behavior_ids(), 5, 1, 1, "Asia/Shanghai",
        )
        with (
            patch("video_checker.daily_job.extract_frames", return_value=frames),
            patch(
                "video_checker.timeline_service.analyze_multi_segment",
                side_effect=self.fake_analysis(reading_id),
            ),
        ):
            daily_job.run_daily_job(job_id)
        result = daily_job.get_job_result(job_id)
        self.assertIsNotNone(result)
        self.assertEqual(result["status"], "completed")

    def test_second_daily_job_submit_does_not_kill_first_job(self):
        frames = self.frame_files(6)
        reading_id = behavior_store.get_enabled_behavior_ids()[0]
        with patch("video_checker.daily_job.extract_frames", return_value=frames):
            job_id = daily_job.submit_daily_detection(
                self.video_path(), None, "Asia/Shanghai", "first", workers=1
            )
            daily_job.submit_daily_detection(
                self.video_path(), None, "Asia/Shanghai", "second", workers=1
            )
        with (
            patch("video_checker.daily_job.extract_frames", return_value=frames),
            patch(
                "video_checker.timeline_service.analyze_multi_segment",
                side_effect=self.fake_analysis(reading_id),
            ),
        ):
            daily_job.run_daily_job(job_id)
        result = daily_job.get_job_result(job_id)
        self.assertIsNotNone(result)
        self.assertEqual(result["status"], "completed")

    def test_offline_job_adopts_adaptive_windowing(self):
        # 4 fps 稠密帧（0.25 秒一张，共 60 秒）；会话基础窗口 5 秒/1 fps。
        # 连续命中长时行为后窗口按 next_window 逐轮延长，帧按建议 fps 均匀抽取。
        frames = []
        for index in range(240):
            path = Path(self.temp_dir.name, f"dense_{index:05d}.jpg")
            path.write_bytes(b"frame-data")
            frames.append((index * 0.25, str(path)))
        seen_windows = []
        reading_id = behavior_store.get_enabled_behavior_ids()[0]

        def analyze(provider_cfg, api_key, behaviors, start, end, window_frames):
            seen_windows.append((start, end, len(window_frames)))
            return self.fake_analysis(reading_id)(
                provider_cfg, api_key, behaviors, start, end, window_frames
            )

        with (
            patch("video_checker.daily_job.extract_frames", return_value=frames),
            patch(
                "video_checker.timeline_service.analyze_multi_segment",
                side_effect=analyze,
            ),
        ):
            job_id = daily_job.submit_daily_detection(
                self.video_path(), None, "Asia/Shanghai", "test", workers=1
            )
            daily_job.run_daily_job(job_id)
            result = daily_job.get_job_result(job_id)

        self.assertEqual(result["status"], "completed")
        # 窗口宽度 5, 5, 10, 20, 40：前两窗为基础窗口，之后按命中加倍延长。
        self.assertEqual(
            [(start, end) for start, end, _ in seen_windows],
            [(0, 5), (5, 10), (10, 20), (20, 40), (40, 80)],
        )
        # 每窗送检帧按建议 fps（1 fps）从整个窗口均匀抽取：
        # 宽度 × 1，均少于稠密原始帧数（宽度 × 4）。
        self.assertEqual(
            [length for _, _, length in seen_windows],
            [5, 5, 10, 20, 40],
        )

    def test_concurrent_round_resets_after_earlier_instant_hit(self):
        frames = self.frame_files(100)
        ids = behavior_store.get_enabled_behavior_ids()
        snapshots = behavior_store.load_behavior_snapshots(ids)
        reading_id = next(item["id"] for item in snapshots if item["kind"] == "continuous")
        instant_id = next(item["id"] for item in snapshots if item["kind"] == "instant")
        seen_windows = []

        def analyze(provider_cfg, api_key, behaviors, start, end, window_frames):
            seen_windows.append((start, end))
            assessments = {
                item["id"]: {
                    "found": item["id"] == reading_id or (start == 20 and item["id"] == instant_id),
                    "confidence": "high", "evidence": "观察结果",
                }
                for item in behaviors
            }
            return {
                "start": start, "end": end, "status": "success",
                "assessments": assessments, "error_type": "", "error_detail": "",
                "used_frame_indices": [window_frames[0]["index"]],
            }

        with (
            patch("video_checker.daily_job.extract_frames", return_value=frames),
            patch("video_checker.timeline_service.analyze_multi_segment", side_effect=analyze),
        ):
            job_id = daily_job.submit_daily_detection(
                self.video_path(), None, "Asia/Shanghai", "test", workers=4
            )
            daily_job.run_daily_job(job_id)
            result = daily_job.get_job_result(job_id)

        self.assertEqual(result["status"], "completed")
        # 第一轮 4×5 秒后延长为 4×10 秒；第二轮最早窗口出现即时行为，
        # 即使该轮最后两窗都是同一持续行为，第三轮也必须立即恢复 5 秒基础窗口。
        self.assertEqual(sorted(seen_windows)[8], (60, 65))

    def test_concurrent_round_failure_resets_to_base_window(self):
        # 同一并发轮次中一个窗口 record_segment 抛错时，该窗口没有观察记录，
        # 必须与命中/错误一样让下一轮恢复基础参数，不能被其余稳定结果掩盖。
        frames = self.frame_files(100)
        ids = behavior_store.get_enabled_behavior_ids()
        snapshots = behavior_store.load_behavior_snapshots(ids)
        reading_id = next(item["id"] for item in snapshots if item["kind"] == "continuous")
        seen_windows = []
        real_record_segment = timeline_service.record_segment

        def flaky_record_segment(session_id, window_id, start, end, window_frames, request_hash):
            if window_id == "window-000000003":
                raise RuntimeError("数据库写入失败")
            return real_record_segment(
                session_id, window_id, start, end, window_frames, request_hash
            )

        def analyze(provider_cfg, api_key, behaviors, start, end, window_frames):
            seen_windows.append((start, end))
            return self.fake_analysis(reading_id)(
                provider_cfg, api_key, behaviors, start, end, window_frames
            )

        with (
            patch("video_checker.daily_job.extract_frames", return_value=frames),
            patch("video_checker.daily_job.record_segment", side_effect=flaky_record_segment),
            patch(
                "video_checker.timeline_service.analyze_multi_segment",
                side_effect=analyze,
            ),
        ):
            job_id = daily_job.submit_daily_detection(
                self.video_path(), None, "Asia/Shanghai", "test", workers=4
            )
            daily_job.run_daily_job(job_id)
            result = daily_job.get_job_result(job_id)

        self.assertEqual(result["status"], "completed")
        # 第一轮 [0,5) [5,10) [10,15) [15,20) 中 [15,20) 失败；
        # 第二轮必须仍是 5 秒基础窗口，而不是延长后的 10 秒。
        self.assertEqual(sorted(seen_windows)[3], (20, 25))
        self.assertEqual(sorted(seen_windows)[4], (25, 30))

    def test_completed_job_not_flipped_to_failed_by_final_read_error(self):
        # 完成写入后的 get_job_result 瞬时失败不能把任务翻回 failed，
        # 否则结果永久不可读，用户被告知整段检测失败。
        frames = self.frame_files(6)
        reading_id = behavior_store.get_enabled_behavior_ids()[0]
        real_get_job_result = daily_job.get_job_result
        job_id = daily_job.submit_daily_detection(
            self.video_path(), None, "Asia/Shanghai", "test", workers=2
        )
        with (
            patch("video_checker.daily_job.extract_frames", return_value=frames),
            patch(
                "video_checker.timeline_service.analyze_multi_segment",
                side_effect=self.fake_analysis(reading_id),
            ),
            patch(
                "video_checker.daily_job.get_job_result",
                side_effect=RuntimeError("结果读取瞬时失败"),
            ),
        ):
            self.assertIsNone(daily_job.run_daily_job(job_id))
        self.assertEqual(daily_job.get_job_status(job_id)["status"], "completed")
        result = real_get_job_result(job_id)
        self.assertEqual(result["status"], "completed")
        self.assertEqual(len(result["activities"]), 1)
        session_id = self.session_id_for_job(job_id)
        self.assertEqual(timeline_service.get_session(session_id)["status"], "completed")

    def test_round_loop_reuses_record_segment_snapshots(self):
        # 每轮整会话重载已移除：record_segment 返回的快照合并即可，
        # 长会话不再 O(n²)；只保留开始读参数与收尾汇总两次 get_session。
        frames = self.frame_files(100)
        ids = behavior_store.get_enabled_behavior_ids()
        snapshots = behavior_store.load_behavior_snapshots(ids)
        reading_id = next(item["id"] for item in snapshots if item["kind"] == "continuous")
        calls = []
        real_get_session = daily_job.get_session

        def counting_get_session(session_id):
            calls.append(session_id)
            return real_get_session(session_id)

        job_id = daily_job.submit_daily_detection(
            self.video_path(), None, "Asia/Shanghai", "test", workers=4
        )
        with (
            patch("video_checker.daily_job.extract_frames", return_value=frames),
            patch("video_checker.daily_job.get_session", side_effect=counting_get_session),
            patch(
                "video_checker.timeline_service.analyze_multi_segment",
                side_effect=self.fake_analysis(reading_id),
            ),
        ):
            daily_job.run_daily_job(job_id)
        self.assertEqual(daily_job.get_job_status(job_id)["status"], "completed")
        self.assertEqual(len(calls), 2)

    def test_heartbeat_keeper_survives_transient_errors(self):
        calls = []
        finished = threading.Event()

        def beat(*args):
            calls.append(args)
            if len(calls) == 1:
                raise RuntimeError("database is locked")
            if len(calls) >= 3:
                finished.set()

        with (
            patch("video_checker.timeline_service.HEARTBEAT_INTERVAL_SECONDS", 0.01),
            patch("video_checker.timeline_service.heartbeat", side_effect=beat),
        ):
            stop_event, thread = daily_job._start_heartbeat_keeper(
                "session-x", {"last_allocated_end": 1.0, "captured_count": 2.0}
            )
            self.assertTrue(finished.wait(2))
            stop_event.set()
            thread.join(timeout=2)
        self.assertGreaterEqual(len(calls), 3)
        self.assertFalse(thread.is_alive())

    def test_submit_rejects_when_all_daily_behaviors_disabled(self):
        for behavior_id in behavior_store.get_enabled_behavior_ids():
            behavior_store.disable_behavior(behavior_id)
        with self.assertRaises(ValueError):
            daily_job.submit_daily_detection(
                self.video_path(), None, "Asia/Shanghai", "test", workers=1
            )

    def test_failed_job_error_detail_starts_with_friendly_message(self):
        with patch(
            "video_checker.daily_job.extract_frames",
            side_effect=VideoProcessingError("视频损坏"),
        ):
            job_id = daily_job.submit_daily_detection(
                self.video_path(), None, "Asia/Shanghai", "test", workers=1
            )
            daily_job.run_daily_job(job_id)
        status = daily_job.get_job_status(job_id)
        self.assertTrue(
            status["error_detail"].startswith("检测任务失败：视频损坏"),
            status["error_detail"][:200],
        )

    def test_fail_orphaned_jobs(self):
        job_id = daily_job.submit_daily_detection(
            self.video_path(), None, "Asia/Shanghai", "test", workers=1
        )
        self.assertEqual(daily_job.fail_orphaned_jobs(), 1)
        status = daily_job.get_job_status(job_id)
        self.assertEqual(status["status"], "failed")
        self.assertIn("服务重启导致任务中断", status["error_detail"])
        session_id = self.session_id_for_job(job_id)
        self.assertEqual(timeline_service.get_session(session_id)["status"], "interrupted")

    def test_fail_orphaned_jobs_interrupts_only_linked_sessions(self):
        job_id = daily_job.submit_daily_detection(
            self.video_path(), None, "Asia/Shanghai", "test", workers=1
        )
        job_session_id = self.session_id_for_job(job_id)
        camera = timeline_service.create_session(
            behavior_store.get_enabled_behavior_ids(), 5, 1, 1, "Asia/Shanghai",
        )

        self.assertEqual(daily_job.fail_orphaned_jobs(), 1)
        self.assertEqual(timeline_service.get_session(job_session_id)["status"], "interrupted")
        self.assertEqual(timeline_service.get_session(camera["id"])["status"], "running")

    def test_result_items_expose_clock_times(self):
        frames = self.frame_files(6)
        reading_id = behavior_store.get_enabled_behavior_ids()[0]
        started_at = datetime(2026, 12, 8, 1, 0, 0, tzinfo=dt_timezone.utc)
        with (
            patch("video_checker.daily_job.extract_frames", return_value=frames),
            patch(
                "video_checker.timeline_service.analyze_multi_segment",
                side_effect=self.fake_analysis(reading_id),
            ),
        ):
            job_id = daily_job.submit_daily_detection(
                self.video_path(), started_at, "Asia/Shanghai", "test", workers=1
            )
            daily_job.run_daily_job(job_id)
            result = daily_job.get_job_result(job_id)

        item = result["activities"][0]
        # 09:00 Asia/Shanghai 起录；窗口 [0,5) 与 [5,10) 合并为一个事件。
        self.assertEqual(item["start"], "09:00:00")
        self.assertEqual(item["end"], "09:00:10")
        self.assertEqual(item["start_offset"], 0)
        self.assertEqual(item["end_offset"], 10)

    def test_unknown_intervals_expose_clock_times(self):
        frames = self.frame_files(6)
        started_at = datetime(2026, 12, 8, 1, 0, 0, tzinfo=dt_timezone.utc)
        with (
            patch("video_checker.daily_job.extract_frames", return_value=frames),
            patch(
                "video_checker.timeline_service.analyze_multi_segment",
                side_effect=self.fake_analysis(None),
            ),
        ):
            job_id = daily_job.submit_daily_detection(
                self.video_path(), started_at, "Asia/Shanghai", "test", workers=1
            )
            daily_job.run_daily_job(job_id)
            result = daily_job.get_job_result(job_id)

        item = result["unknown_intervals"][0]
        self.assertEqual((item["start"], item["end"]), ("09:00:00", "09:00:05"))
        self.assertEqual((item["start_offset"], item["end_offset"]), (0, 5))
        self.assertEqual(item["start_at"], "2026-12-08T01:00:00+00:00")
        self.assertEqual(item["end_at"], "2026-12-08T01:00:05+00:00")

    def test_result_evidence_refs_are_safe(self):
        frames = self.frame_files(6)
        reading_id = behavior_store.get_enabled_behavior_ids()[0]
        with (
            patch("video_checker.daily_job.extract_frames", return_value=frames),
            patch(
                "video_checker.timeline_service.analyze_multi_segment",
                side_effect=self.fake_analysis(reading_id),
            ),
        ):
            job_id = daily_job.submit_daily_detection(
                self.video_path(), None, "Asia/Shanghai", "test", workers=1
            )
            daily_job.run_daily_job(job_id)
            result = daily_job.get_job_result(job_id)

        self.assertTrue(result["evidence"])
        for row in result["evidence"]:
            self.assertIn("id", row)
            self.assertIn("event_id", row)
            self.assertIn("captured_offset", row)
            self.assertEqual(row["time_precision"], "estimated")
            self.assertNotIn("storage_path", row)


if __name__ == "__main__":
    unittest.main()
