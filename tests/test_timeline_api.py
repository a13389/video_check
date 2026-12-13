import json
import os
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo
from unittest.mock import patch

from fastapi.testclient import TestClient

from video_checker import behavior_store, daily_job, timeline_service
from video_checker.api import app
from video_checker.behaviors import template_id


def behavior_payload(name="作业", enabled=True):
    return {
        "name": name, "kind": "continuous", "evidence_prompt": "正在书写",
        "exclusions": "仅坐着不算", "enabled": enabled, "include_daily_summary": True,
        "merge_gap_seconds": 30, "pair_window_seconds": 60, "group_gap_seconds": 120,
    }


def analysis_result(behavior_id, start=0, end=15, found=True, error=False):
    return {
        "start": start, "end": end, "status": "error" if error else "success",
        "assessments": {behavior_id: {
            "found": False if error else found,
            "confidence": "error" if error else "high",
            "evidence": "模型失败" if error else "正在书写",
        }},
        "error_type": "network" if error else "",
        "error_detail": "模型失败" if error else "",
        "used_frame_indices": [0],
    }


def multi_analysis_result(hit_behavior_id):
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


class TimelineApiTests(unittest.TestCase):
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
        self.env = patch.dict(os.environ, {"DASHSCOPE_API_KEY": "test-key"}, clear=False)
        self.env.start()
        self.addCleanup(self.env.stop)
        self.client = TestClient(app)
        self.behavior = behavior_store.create_behavior(behavior_payload())
        # 全天流程要求启用行为不超过 8 个：自定义行为顶替一个内置行为，
        # 保持夹具启用数为 8（默认 8 个内置 + 1 个自定义会触发超限报错）。
        behavior_store.initialize_default_behaviors()
        behavior_store.disable_behavior(template_id("delivery"))

    def create_session(self, behavior_ids=None, timezone="Asia/Shanghai"):
        return self.client.post("/timeline/sessions", json={
            "behavior_ids": [self.behavior["id"]] if behavior_ids is None else behavior_ids,
            "segment": 15, "fps": 1, "workers": 1, "timezone": timezone,
        })

    def post_frame(self, session_id, window_id="w0", offsets=None, content=b"\xff\xd8\xffimage"):
        data = {"window_id": window_id, "start": "0", "end": "15"}
        if offsets is not None:
            data["frame_offsets"] = json.dumps(offsets)
        return self.client.post(
            f"/timeline/sessions/{session_id}/segments", data=data,
            files=[("frames", ("frame.jpg", content, "image/jpeg"))],
        )

    def test_segment_upload_reads_session_only_once(self):
        # 上传窗口只允许一次整会话读取（record_segment 的响应）；
        # 偏移换算走 get_session_fps 轻量标量，不再重复整会话重解析。
        session = self.create_session().json()
        calls = []
        real_get_session = timeline_service.get_session

        def counting_get_session(session_id):
            calls.append(session_id)
            return real_get_session(session_id)

        with (
            patch("video_checker.timeline_service.get_session", side_effect=counting_get_session),
            patch(
                "video_checker.timeline_service.analyze_multi_segment",
                return_value=analysis_result(self.behavior["id"]),
            ),
        ):
            response = self.post_frame(session["id"], offsets=[0.25])
        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(calls), 1)

    def test_behavior_crud_validation_and_conflicts(self):
        response = self.client.post("/behaviors", json=behavior_payload("自定义"))
        self.assertEqual(response.status_code, 201)
        created = response.json()
        self.assertEqual(created["version"], 1)
        response = self.client.put(
            f"/behaviors/{created['id']}", json=behavior_payload("新名称")
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["version"], 2)
        copied = self.client.post(f"/behaviors/{created['id']}/copy")
        self.assertEqual(copied.status_code, 201)
        disabled = self.client.post(f"/behaviors/{created['id']}/disable")
        self.assertEqual(disabled.json()["enabled"], False)
        enabled = self.client.post(f"/behaviors/{created['id']}/enable")
        self.assertEqual(enabled.status_code, 200)
        self.assertEqual(enabled.json()["enabled"], True)
        self.assertEqual(enabled.json()["default_selected"], False)
        self.assertEqual(enabled.json()["version"], 2)
        missing = self.client.post("/behaviors/missing/enable")
        self.assertEqual(missing.status_code, 404)
        self.assertEqual(missing.json()["detail"], "行为不存在")
        self.assertEqual(self.client.delete(f"/behaviors/{created['id']}").status_code, 204)
        self.assertEqual(self.client.delete(f"/behaviors/{created['id']}").status_code, 404)
        self.assertEqual(self.client.post("/behaviors", json=behavior_payload("")).status_code, 422)
        self.assertEqual(self.client.put("/behaviors/missing", json=behavior_payload()).status_code, 404)

    def test_session_count_enabled_and_timezone_validation(self):
        self.assertEqual(self.create_session([]).status_code, 422)
        self.assertEqual(self.create_session([self.behavior["id"]] * 9).status_code, 422)
        self.assertEqual(self.create_session(timezone="Invalid/Nowhere").status_code, 422)
        disabled = behavior_store.create_behavior(behavior_payload("停用", False))
        self.assertEqual(self.create_session([disabled["id"]]).status_code, 422)
        response = self.create_session()
        self.assertEqual(response.status_code, 201)
        self.assertEqual(response.json()["status"], "running")
        self.assertIn("started_at", response.json())

    def test_offsets_estimation_validation_idempotency_and_evidence_response(self):
        session = self.create_session().json()
        with patch(
            "video_checker.timeline_service.analyze_multi_segment",
            return_value=analysis_result(self.behavior["id"]),
        ) as analyze:
            first = self.post_frame(session["id"], offsets=[0.25])
            self.assertEqual(first.status_code, 200)
            evidence = first.json()["evidence"][0]
            self.assertEqual(evidence["captured_offset"], 0.25)
            self.assertEqual(evidence["time_precision"], "captured")
            duplicate = self.post_frame(session["id"], offsets=[0.25])
            self.assertEqual(duplicate.status_code, 200)
            self.assertEqual(analyze.call_count, 1)
            conflict = self.post_frame(session["id"], offsets=[0.5])
            self.assertEqual(conflict.status_code, 409)
        image = self.client.get(f"/evidence/{evidence['id']}")
        self.assertEqual(image.status_code, 200)
        self.assertEqual(image.headers["content-type"], "image/jpeg")
        self.assertEqual(image.headers["cache-control"], "private, no-store")
        self.assertEqual(image.headers["x-content-type-options"], "nosniff")
        self.assertEqual(self.client.get("/evidence/not-a-uuid").status_code, 404)

        second = self.create_session().json()
        for offsets in ([0, 1], [float("nan")], [1, 0.5], [15]):
            with self.subTest(offsets=offsets):
                response = self.post_frame(second["id"], offsets=offsets)
                self.assertEqual(response.status_code, 422)
        with patch(
            "video_checker.timeline_service.analyze_multi_segment",
            return_value=analysis_result(self.behavior["id"]),
        ):
            estimated = self.post_frame(second["id"])
        self.assertEqual(estimated.status_code, 200)
        self.assertEqual(estimated.json()["evidence"][0]["time_precision"], "estimated")
        self.assertEqual(estimated.json()["evidence"][0]["captured_offset"], 0)

    def test_processing_duplicate_segment_returns_409(self):
        session = self.create_session().json()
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
            return analysis_result(self.behavior["id"])

        with patch(
            "video_checker.timeline_service.analyze_multi_segment",
            side_effect=blocked_analysis,
        ) as analyze:
            with ThreadPoolExecutor(max_workers=1) as executor:
                first = executor.submit(self.post_frame, session["id"], offsets=[0.25])
                self.assertTrue(model_entered.wait(5))
                try:
                    duplicate = self.post_frame(session["id"], offsets=[0.25])
                    self.assertEqual(duplicate.status_code, 409)
                finally:
                    release_model.set()
                response = first.result(timeout=10)

        self.assertEqual(response.status_code, 200)
        self.assertEqual(analyze.call_count, 1)
        self.assertEqual(len(response.json()["observations"]), 1)

    def test_model_failure_and_missing_key_are_distinct(self):
        session = self.create_session().json()
        with patch(
            "video_checker.timeline_service.analyze_multi_segment",
            return_value=analysis_result(self.behavior["id"], error=True),
        ):
            response = self.post_frame(session["id"])
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["observations"][0]["status"], "error")
        with patch.dict(os.environ, {}, clear=True):
            response = self.post_frame(session["id"], "other")
        self.assertEqual(response.status_code, 503)

    def test_skipped_heartbeat_stop_finish_and_history(self):
        session = self.create_session().json()
        session_id = session["id"]
        response = self.client.post(
            f"/timeline/sessions/{session_id}/skipped",
            json={"window_id": "w0", "start": 0, "end": 15, "reason_type": "queue_full", "reason": "队列已满"},
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.client.post(
            f"/timeline/sessions/{session_id}/heartbeat",
            json={"last_allocated_end": 15, "captured_count": 1},
        ).status_code, 200)
        self.assertEqual(self.client.post(
            f"/timeline/sessions/{session_id}/stop",
            json={"end_offset": 15, "last_allocated_end": 15},
        ).json()["status"], "stopping")
        completed = self.client.post(f"/timeline/sessions/{session_id}/finish")
        self.assertEqual(completed.json()["status"], "completed")
        self.assertEqual(completed.json()["observations"][0]["status"], "skipped")
        self.assertEqual(self.client.post(
            f"/timeline/sessions/{session_id}/heartbeat",
            json={"last_allocated_end": 15, "captured_count": 1},
        ).status_code, 409)
        history = self.client.get("/timeline/sessions")
        self.assertEqual(history.status_code, 200)
        self.assertEqual(history.json()["total"], 1)
        self.assertEqual(self.client.get(f"/timeline/sessions/{session_id}").status_code, 200)

    def test_duplicate_skipped_submission_returns_200_and_one_observation(self):
        session = self.create_session().json()
        payload = {
            "window_id": "w0", "start": 0, "end": 15,
            "reason_type": "queue_full", "reason": "队列已满",
        }
        first = self.client.post(f"/timeline/sessions/{session['id']}/skipped", json=payload)
        retry = self.client.post(f"/timeline/sessions/{session['id']}/skipped", json=payload)

        self.assertEqual(first.status_code, 200)
        self.assertEqual(retry.status_code, 200)
        self.assertEqual(len(retry.json()["observations"]), 1)
        self.assertEqual(retry.json()["observations"][0]["window_id"], "w0")

    def test_active_session_event_delete_returns_409(self):
        session = self.create_session().json()
        with patch(
            "video_checker.timeline_service.analyze_multi_segment",
            side_effect=lambda _p, _k, _b, start, end, _f: analysis_result(
                self.behavior["id"], start=start, end=end
            ),
        ):
            first = self.post_frame(session["id"])
            self.assertEqual(first.status_code, 200)
            event_id = first.json()["events"][0]["event_id"]
            response = self.client.delete(f"/timeline/events/{event_id}")
            self.assertEqual(response.status_code, 409)
            self.assertEqual(response.json()["detail"], "活动会话结束后才能删除事件")

            second = self.client.post(
                f"/timeline/sessions/{session['id']}/segments",
                data={"window_id": "w1", "start": "15", "end": "30"},
                files=[("frames", ("frame-1.jpg", b"\xff\xd8\xffimage-1", "image/jpeg"))],
            )
            self.assertEqual(second.status_code, 200)

        current = self.client.get(f"/timeline/sessions/{session['id']}").json()
        self.assertEqual(len(current["events"]), 1)
        current_event_id = current["events"][0]["event_id"]
        response = self.client.delete(f"/timeline/events/{current_event_id}")
        self.assertEqual(response.status_code, 409)
        self.assertEqual(response.json()["detail"], "活动会话结束后才能删除事件")
        unchanged = self.client.get(f"/timeline/sessions/{session['id']}").json()
        self.assertIn(current_event_id, {item["event_id"] for item in unchanged["events"]})
        self.assertTrue(unchanged["evidence"])

    def test_preferences_daily_export_and_delete_routes(self):
        session = self.create_session().json()
        session_id = session["id"]
        self.client.post(
            f"/timeline/sessions/{session_id}/skipped",
            json={"window_id": "w0", "start": 0, "end": 15, "reason_type": "no_frames", "reason": "无帧"},
        )
        self.client.post(
            f"/timeline/sessions/{session_id}/stop",
            json={"end_offset": 15, "last_allocated_end": 15},
        )
        self.client.post(f"/timeline/sessions/{session_id}/finish")
        preferences = self.client.get("/timeline/preferences").json()
        self.assertEqual(preferences["retention_days"], 30)
        self.assertEqual(preferences["limit_bytes"], 2 * 1024 ** 3)
        updated = self.client.put(
            "/timeline/preferences", json={"retention_days": 7, "evidence_limit_gib": 1}
        )
        self.assertEqual(updated.status_code, 200)
        self.assertEqual(updated.json()["limit_bytes"], 1024 ** 3)
        self.assertEqual(self.client.put("/timeline/preferences", json={"retention_days": 14, "evidence_limit_gib": 2}).status_code, 422)
        daily_date = datetime.fromisoformat(session["started_at"]).astimezone(ZoneInfo("Asia/Shanghai")).date().isoformat()
        daily = self.client.get(f"/timeline/daily?date={daily_date}&timezone=Asia%2FShanghai")
        self.assertEqual(daily.status_code, 200)
        self.assertIn(self.behavior["id"], daily.json())
        for format in ("json", "csv", "zip"):
            with self.subTest(format=format):
                response = self.client.get(f"/timeline/sessions/{session_id}/export?format={format}")
                self.assertEqual(response.status_code, 200)
        self.assertEqual(self.client.delete("/timeline/sessions?confirm=wrong").status_code, 422)
        self.assertEqual(self.client.delete("/timeline/sessions?confirm=delete_all").status_code, 200)
        self.assertEqual(self.client.get("/timeline/sessions").json()["total"], 0)

    def daily_frame_files(self):
        frames = []
        for index in range(6):
            path = Path(self.temp_dir.name, f"daily_frame_{index:09d}.jpg")
            path.write_bytes(b"frame-data")
            frames.append((float(index), str(path)))
        return frames

    def test_behavior_accepts_open_catchall_sampling_policy(self):
        response = self.client.post("/behaviors", json={
            "name": "其他", "kind": "open_catchall",
            "evidence_prompt": "描述未列出的画面活动", "exclusions": "",
            "enabled": True, "include_daily_summary": True,
            "merge_gap_seconds": 300, "pair_window_seconds": 60, "group_gap_seconds": 120,
            "sampling_policy": {"segment_seconds": 15, "fps": 1, "max_segment_seconds": 300},
            "display_label": "其他活动",
        })
        self.assertEqual(response.status_code, 201)
        created = response.json()
        self.assertEqual(created["kind"], "open_catchall")
        self.assertEqual(created["sampling_policy"]["max_segment_seconds"], 300)
        self.assertEqual(created["display_label"], "其他活动")

    def test_daily_detect_returns_job_id(self):
        with patch("video_checker.daily_job.run_daily_job") as runner:
            response = self.client.post(
                "/timeline/daily/detect",
                files={"video": ("test.mp4", b"video-bytes", "video/mp4")},
            )
        self.assertEqual(response.status_code, 202)
        body = response.json()
        self.assertIn("job_id", body)
        self.assertEqual(body["status"], "queued")
        self.assertTrue(body["created_at"])
        runner.assert_called_once_with(body["job_id"])

    def test_daily_detect_rejects_oversized_upload(self):
        with (
            patch("video_checker.config.MAX_VIDEO_UPLOAD_BYTES", 128),
            patch("video_checker.daily_job.run_daily_job") as runner,
        ):
            response = self.client.post(
                "/timeline/daily/detect",
                files={"video": ("large.mp4", b"x" * 256, "video/mp4")},
            )
        self.assertEqual(response.status_code, 413)
        self.assertEqual(
            response.json(), {"detail": "上传视频请求超过 1 GiB 上限"}
        )
        runner.assert_not_called()

    def test_daily_detect_rejects_overlong_session_label(self):
        with patch("video_checker.daily_job.run_daily_job") as runner:
            response = self.client.post(
                "/timeline/daily/detect",
                data={"session_label": "标" * 101},
                files={"video": ("test.mp4", b"video-bytes", "video/mp4")},
            )
        self.assertEqual(response.status_code, 422)
        self.assertIn("session_label", response.json()["detail"])
        runner.assert_not_called()

    def test_daily_detect_sanitizes_filename_suffix(self):
        captured = {}

        def fake_submit(video_path, *args, **kwargs):
            captured["video_path"] = video_path
            return "job-1"

        with (
            patch("video_checker.daily_job.submit_daily_detection", side_effect=fake_submit),
            patch(
                "video_checker.daily_job.get_job_status",
                return_value={"created_at": "2026-12-08T00:00:00+00:00"},
            ),
            patch("video_checker.daily_job.run_daily_job"),
        ):
            response = self.client.post(
                "/timeline/daily/detect",
                files={"video": ("clip.weird;name", b"video-bytes", "video/mp4")},
            )
        self.assertEqual(response.status_code, 202)
        video_path = Path(captured["video_path"])
        self.addCleanup(lambda: video_path.unlink(missing_ok=True))
        self.assertEqual(video_path.suffix, ".mp4")

    def test_daily_job_status_404_and_pending_result_409(self):
        self.assertEqual(self.client.get("/timeline/daily/jobs/nope").status_code, 404)
        with patch("video_checker.daily_job.run_daily_job"):
            job_id = self.client.post(
                "/timeline/daily/detect",
                files={"video": ("test.mp4", b"video-bytes", "video/mp4")},
            ).json()["job_id"]
        status = self.client.get(f"/timeline/daily/jobs/{job_id}")
        self.assertEqual(status.status_code, 200)
        self.assertEqual(status.json()["status"], "queued")
        self.assertEqual(status.json()["progress"], {"processed": 0, "total": 0})
        self.assertEqual(
            self.client.get(f"/timeline/daily/jobs/{job_id}/result").status_code, 409
        )

    def test_daily_job_completed_result(self):
        frames = self.daily_frame_files()
        reading_id = template_id("homework")
        with patch("video_checker.daily_job.run_daily_job"):
            job_id = self.client.post(
                "/timeline/daily/detect",
                files={"video": ("test.mp4", b"video-bytes", "video/mp4")},
            ).json()["job_id"]
        with (
            patch("video_checker.daily_job.extract_frames", return_value=frames),
            patch(
                "video_checker.timeline_service.analyze_multi_segment",
                side_effect=multi_analysis_result(reading_id),
            ),
        ):
            daily_job.run_daily_job(job_id)
        result = self.client.get(f"/timeline/daily/jobs/{job_id}/result")
        self.assertEqual(result.status_code, 200)
        body = result.json()
        self.assertEqual(body["status"], "completed")
        self.assertEqual(len(body["activities"]), 1)
        self.assertEqual(body["activities"][0]["activity"], "在桌子前看书/写作业")

    def test_daily_camera_segment(self):
        session = self.client.post("/timeline/sessions", json={
            "behavior_ids": behavior_store.get_enabled_behavior_ids(),
            "segment": 5, "fps": 1, "workers": 1, "timezone": "Asia/Shanghai",
        }).json()
        reading_id = behavior_store.get_enabled_behavior_ids()[0]
        with patch(
            "video_checker.timeline_service.analyze_multi_segment",
            side_effect=multi_analysis_result(reading_id),
        ):
            response = self.client.post(
                "/timeline/daily/camera/segment",
                data={"session_id": session["id"], "window_id": "w1", "start": "0", "end": "5"},
                files=[("frames", ("frame.jpg", b"\xff\xd8\xffimage", "image/jpeg"))],
            )
        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertEqual(body["id"], session["id"])
        self.assertEqual(body["session_id"], session["id"])
        self.assertIn("next_window", body)
        self.assertEqual(
            set(body["next_window"]), {"segment_seconds", "fps"}
        )
        self.assertIn("activities", body)
        self.assertIn("pending_candidates", body)
        self.assertIn("unknown_intervals", body)
        self.assertTrue(body["evidence"])
        self.assertIn("id", body["evidence"][0])
        self.assertNotIn("storage_path", body["evidence"][0])

    def test_daily_camera_segment_merges_unknown_intervals_per_window(self):
        session = self.client.post("/timeline/sessions", json={
            "behavior_ids": behavior_store.get_enabled_behavior_ids(),
            "segment": 5, "fps": 1, "workers": 1, "timezone": "Asia/Shanghai",
        }).json()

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

        with patch(
            "video_checker.timeline_service.analyze_multi_segment",
            side_effect=error_analysis,
        ):
            response = self.client.post(
                "/timeline/daily/camera/segment",
                data={"session_id": session["id"], "window_id": "w1", "start": "0", "end": "5"},
                files=[("frames", ("frame.jpg", b"\xff\xd8\xffimage", "image/jpeg"))],
            )
        self.assertEqual(response.status_code, 200)
        unknowns = response.json()["unknown_intervals"]
        self.assertEqual(len(unknowns), 1)
        self.assertEqual(unknowns[0]["start_offset"], 0)
        self.assertEqual(unknowns[0]["end_offset"], 5)
        self.assertEqual(unknowns[0]["error_detail"], "模型调用失败")
        self.assertEqual(
            set(unknowns[0]["behavior_ids"]),
            set(behavior_store.get_enabled_behavior_ids()),
        )

    def test_daily_camera_summary_after_skipped_and_finish(self):
        created = self.client.post("/timeline/sessions", json={
            "behavior_ids": behavior_store.get_enabled_behavior_ids(),
            "segment": 5, "fps": 1, "workers": 1, "timezone": "Asia/Shanghai",
        })
        session_id = created.json()["id"]
        skipped = self.client.post(f"/timeline/sessions/{session_id}/skipped", json={
            "window_id": "window-skipped", "start": 0, "end": 5,
            "reason_type": "no_frames", "reason": "没有有效帧",
        })
        self.assertEqual(skipped.status_code, 200)
        self.client.post(f"/timeline/sessions/{session_id}/stop", json={
            "end_offset": 7, "last_allocated_end": 7,
        })
        finished = self.client.post(f"/timeline/sessions/{session_id}/finish")
        self.assertEqual(finished.status_code, 200)

        response = self.client.get(f"/timeline/daily/sessions/{session_id}")
        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertEqual(payload["status"], "completed")
        self.assertEqual(payload["next_window"], {"segment_seconds": 5, "fps": 1})
        self.assertEqual(len(payload["unknown_intervals"]), 2)
        self.assertEqual(
            {item["error_type"] for item in payload["unknown_intervals"]},
            {"no_frames", "not_returned"},
        )

    def test_startup_runs_timeline_maintenance_once(self):
        with (
            patch("video_checker.timeline_service.run_maintenance") as maintenance,
            patch("video_checker.daily_job.fail_orphaned_jobs") as fail_orphans,
        ):
            with TestClient(app):
                pass
        maintenance.assert_called_once_with()
        fail_orphans.assert_called_once_with()

    def test_openapi_contains_timeline_and_legacy_routes(self):
        schema = self.client.get("/openapi.json").json()
        self.assertIn("/timeline/sessions", schema["paths"])
        self.assertIn("/detect", schema["paths"])
        self.assertIn("/detect/camera/segment", schema["paths"])
        self.assertIn("/timeline/daily/detect", schema["paths"])
        self.assertIn("/timeline/daily/jobs/{job_id}", schema["paths"])
        self.assertIn("/timeline/daily/jobs/{job_id}/result", schema["paths"])
        self.assertIn("/timeline/daily/camera/segment", schema["paths"])


    def test_list_sessions_source_filter(self):
        """list_sessions(source=) 精确过滤 source 列；rtsp 同 source 新会话替代旧运行会话。"""
        first = timeline_service.create_session(
            [self.behavior["id"]], 15, 1, 1, "Asia/Shanghai", source="rtsp_camera"
        )
        browser = timeline_service.create_session(
            [self.behavior["id"]], 15, 1, 1, "Asia/Shanghai", source="browser_camera"
        )
        second = timeline_service.create_session(
            [self.behavior["id"]], 15, 1, 1, "Asia/Shanghai", source="rtsp_camera"
        )
        self.assertEqual(timeline_service.get_session(first["id"])["status"], "interrupted")
        self.assertEqual(timeline_service.get_session(second["id"])["status"], "running")
        self.assertEqual(timeline_service.get_session(browser["id"])["status"], "running")
        # rtsp_* 来源附 rtsp_status（无 runner 为 None），其它来源无此键。
        self.assertIsNone(timeline_service.get_session(first["id"])["rtsp_status"])
        self.assertIn("rtsp_status", timeline_service.get_session(second["id"]))
        self.assertNotIn("rtsp_status", timeline_service.get_session(browser["id"]))
        filtered = timeline_service.list_sessions(source="rtsp_camera")
        self.assertEqual(filtered["total"], 2)
        self.assertEqual(
            {item["id"] for item in filtered["items"]}, {first["id"], second["id"]}
        )
        self.assertTrue(all(item["source"] == "rtsp_camera" for item in filtered["items"]))
        self.assertEqual(timeline_service.list_sessions(source="browser_camera")["total"], 1)
        self.assertEqual(timeline_service.list_sessions(source="daily_job")["total"], 0)
        self.assertEqual(timeline_service.list_sessions()["total"], 3)

    def test_browser_stop_requires_offsets(self):
        """浏览器来源会话 POST stop 缺 end_offset 422；带偏移 200 语义不变。"""
        session = self.create_session().json()
        missing = self.client.post(
            f"/timeline/sessions/{session['id']}/stop",
            json={"last_allocated_end": 15},
        )
        self.assertEqual(missing.status_code, 422)
        ok = self.client.post(
            f"/timeline/sessions/{session['id']}/stop",
            json={"end_offset": 15, "last_allocated_end": 15},
        )
        self.assertEqual(ok.status_code, 200)
        self.assertEqual(ok.json()["status"], "stopping")


if __name__ == "__main__":
    unittest.main()
