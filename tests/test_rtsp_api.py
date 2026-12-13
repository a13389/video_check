"""RTSP 源 API 路由（读取/保存/连通性测试）与 RTSP 会话路由的测试。

沿用 tests/test_timeline_api.py 的模式：patch 临时数据库与证据目录、TestClient。
连通性探测在路由层 mock（patch video_checker.timeline_api.probe_rtsp_stream），
不运行真实 ffmpeg；rtsp_capture 的 URL 拼装与探测本体另行 mock subprocess 验证。
会话路由（启动/停止/收尾/列表过滤）mock 编排函数 start_rtsp_session/stop_rtsp_session
（patch video_checker.timeline_api.<name>），生命周期已由 rtsp_capture 测试覆盖。
"""

import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

from video_checker import behavior_store, timeline_service
from video_checker.api import app
from video_checker.config import ProviderConfigError
from video_checker.rtsp_capture import (
    RtspCaptureError,
    build_input_url,
    probe_rtsp_stream,
)
from video_checker.rtsp_source import RtspSourceError
from video_checker.timeline_service import SessionValidationError


class RtspSourceApiTests(unittest.TestCase):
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
        self.client = TestClient(app)

    def test_get_unconfigured(self):
        response = self.client.get("/timeline/rtsp/source")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            response.json(),
            {
                "configured": False,
                "url": "",
                "username_masked": None,
                "has_password": False,
                "password_masked": None,
                "note": None,
            },
        )

    def test_put_then_get_masks(self):
        response = self.client.put(
            "/timeline/rtsp/source",
            json={
                "url": "rtsp://alice:s3cret@192.168.1.10:554/stream",
                "note": "客厅摄像头",
            },
        )
        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertTrue(body["configured"])
        self.assertEqual(body["url"], "rtsp://192.168.1.10:554/stream")
        self.assertEqual(body["username_masked"], "a***")
        self.assertTrue(body["has_password"])
        self.assertEqual(body["password_masked"], "********")
        self.assertEqual(body["note"], "客厅摄像头")
        self.assertNotIn("s3cret", response.text)
        self.assertNotIn("alice", response.text)
        fetched = self.client.get("/timeline/rtsp/source")
        self.assertEqual(fetched.status_code, 200)
        self.assertEqual(fetched.json(), body)
        self.assertNotIn("s3cret", fetched.text)
        self.assertNotIn("@", fetched.json()["url"])

    def test_put_conflict_422(self):
        # 显式密码与 URL 内嵌密码不一致。
        conflict = self.client.put(
            "/timeline/rtsp/source",
            json={"url": "rtsp://alice:s3cret@host/stream", "password": "other"},
        )
        self.assertEqual(conflict.status_code, 422)
        self.assertNotIn("s3cret", conflict.text)
        self.assertNotIn("other", conflict.text)
        # 清除密码必须使用不含 userinfo 的 URL，否则同样触发不一致。
        cleared = self.client.put(
            "/timeline/rtsp/source",
            json={"url": "rtsp://alice:s3cret@host/stream", "password": ""},
        )
        self.assertEqual(cleared.status_code, 422)
        self.assertNotIn("s3cret", cleared.text)

    def test_put_bad_scheme_422(self):
        response = self.client.put(
            "/timeline/rtsp/source", json={"url": "http://host/stream"}
        )
        self.assertEqual(response.status_code, 422)
        self.assertIn("rtsp://", response.json()["detail"])

    def test_put_malformed_userinfo_is_generic_422_without_password(self):
        password = "s3cret"
        client = TestClient(app, raise_server_exceptions=False)
        response = client.put(
            "/timeline/rtsp/source",
            json={"url": f"rtsp://alice:{password}@host／path"},
        )
        self.assertEqual(response.status_code, 422)
        self.assertEqual(response.json()["detail"], "RTSP 地址格式无效")
        self.assertNotIn(password, response.text)

    def test_probe_unconfigured_404(self):
        response = self.client.post("/timeline/rtsp/source/test")
        self.assertEqual(response.status_code, 404)
        self.assertEqual(response.json()["detail"], "尚未配置 RTSP 视频源")

    def test_probe_ok_and_fail_200(self):
        saved = self.client.put(
            "/timeline/rtsp/source",
            json={"url": "rtsp://alice:s3cret@192.168.1.10:554/stream"},
        )
        self.assertEqual(saved.status_code, 200)
        with patch(
            "video_checker.timeline_api.probe_rtsp_stream", return_value=(True, "ok")
        ) as probe:
            ok_response = self.client.post("/timeline/rtsp/source/test")
        self.assertEqual(ok_response.status_code, 200)
        self.assertEqual(ok_response.json(), {"ok": True, "message": "ok"})
        probe.assert_called_once_with(
            "rtsp://192.168.1.10:554/stream", "alice", "s3cret"
        )
        with patch(
            "video_checker.timeline_api.probe_rtsp_stream",
            return_value=(False, "连接超时"),
        ):
            fail_response = self.client.post("/timeline/rtsp/source/test")
        self.assertEqual(fail_response.status_code, 200)
        self.assertEqual(fail_response.json(), {"ok": False, "message": "连接超时"})

    def test_probe_ffmpeg_unavailable_503(self):
        saved = self.client.put(
            "/timeline/rtsp/source",
            json={"url": "rtsp://192.168.1.10:554/stream"},
        )
        self.assertEqual(saved.status_code, 200)
        # ffmpeg 不可用（FileNotFoundError/OSError）按既有约定转 503。
        for error in (FileNotFoundError("ffmpeg"), OSError("ffmpeg")):
            with patch(
                "video_checker.timeline_api.probe_rtsp_stream", side_effect=error
            ):
                response = self.client.post("/timeline/rtsp/source/test")
            self.assertEqual(response.status_code, 503)
            self.assertIn("ffmpeg 不可用", response.json()["detail"])


class RtspSessionApiTests(unittest.TestCase):
    """RTSP 会话路由（家庭启动/停止/收尾/列表过滤）的测试。

    编排函数 start_rtsp_session/stop_rtsp_session 在路由层 mock（生命周期由
    rtsp_capture 测试覆盖）；会话行用 timeline_service 真实创建以驱动来源分支。
    """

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
        self.behavior = behavior_store.create_behavior({
            "name": "作业", "kind": "continuous", "evidence_prompt": "正在书写",
            "exclusions": "", "enabled": True, "include_daily_summary": True,
            "merge_gap_seconds": 30, "pair_window_seconds": 60, "group_gap_seconds": 120,
        })

    def create_rtsp_session(self):
        return timeline_service.create_session(
            [self.behavior["id"]], 15, 1, 1, "Asia/Shanghai", source="rtsp_camera"
        )

    def test_start_rtsp_session_201_and_validation(self):
        session_dict = {"id": "sess-rtsp", "source": "rtsp_camera", "status": "running"}
        payload = {
            "behavior_ids": [self.behavior["id"]], "segment": 15, "fps": 1,
            "workers": 2, "timezone": "Asia/Shanghai",
        }
        with patch(
            "video_checker.timeline_api.start_rtsp_session", return_value=session_dict
        ) as start:
            response = self.client.post("/timeline/sessions/rtsp", json=payload)
        self.assertEqual(response.status_code, 201)
        self.assertEqual(response.json(), session_dict)
        start.assert_called_once_with(
            [self.behavior["id"]], 15, 1, 2, "Asia/Shanghai", daily=False
        )
        # behavior_ids=[] 触发输入校验 422。
        empty = self.client.post(
            "/timeline/sessions/rtsp", json={**payload, "behavior_ids": []}
        )
        self.assertEqual(empty.status_code, 422)
        # 探测失败：422 且 detail 为“无法连接 RTSP 流：{探测原文}”。
        with patch(
            "video_checker.timeline_api.start_rtsp_session",
            side_effect=RtspCaptureError("Connection refused"),
        ):
            capture = self.client.post("/timeline/sessions/rtsp", json=payload)
        self.assertEqual(capture.status_code, 422)
        self.assertEqual(capture.json()["detail"], "无法连接 RTSP 流：Connection refused")
        # spawn ffmpeg 失败（FileNotFoundError/OSError）：503。
        for error in (FileNotFoundError("ffmpeg"), OSError("ffmpeg")):
            with patch(
                "video_checker.timeline_api.start_rtsp_session", side_effect=error
            ):
                unavailable = self.client.post("/timeline/sessions/rtsp", json=payload)
            self.assertEqual(unavailable.status_code, 503)
            self.assertIn("ffmpeg 不可用", unavailable.json()["detail"])
        # 参数校验失败/未配置 RTSP 源：422。
        for error in (
            SessionValidationError("时区名称无效"),
            RtspSourceError("尚未配置 RTSP 视频源"),
        ):
            with patch(
                "video_checker.timeline_api.start_rtsp_session", side_effect=error
            ):
                rejected = self.client.post("/timeline/sessions/rtsp", json=payload)
            self.assertEqual(rejected.status_code, 422)
            self.assertEqual(rejected.json()["detail"], str(error))
        # 缺模型密钥：503。
        with patch(
            "video_checker.timeline_api.start_rtsp_session",
            side_effect=ProviderConfigError("请先设置环境变量 DASHSCOPE_API_KEY"),
        ):
            no_key = self.client.post("/timeline/sessions/rtsp", json=payload)
        self.assertEqual(no_key.status_code, 503)

    def test_rtsp_sampling_limits_are_rejected_before_start_or_probe(self):
        payload = {
            "behavior_ids": [self.behavior["id"]], "segment": 15, "fps": 1,
            "workers": 2, "timezone": "Asia/Shanghai",
        }
        invalid_cases = [
            ({"segment": 0.09, "fps": 1}, "segment 必须大于等于 0.1"),
            ({"segment": 300, "fps": 1}, "segment × fps 不能超过 256"),
            ({"segment": 0.1, "fps": 2561}, "segment × fps 不能超过 256"),
        ]
        client = TestClient(app, raise_server_exceptions=False)
        for route in ("/timeline/sessions/rtsp", "/timeline/daily/rtsp"):
            for overrides, detail in invalid_cases:
                with self.subTest(route=route, **overrides):
                    with patch("video_checker.timeline_api.start_rtsp_session") as start:
                        response = client.post(route, json={**payload, **overrides})
                    self.assertEqual(response.status_code, 422)
                    self.assertEqual(response.json()["detail"], detail)
                    start.assert_not_called()

    def test_stop_rtsp_calls_orchestrator(self):
        session = self.create_rtsp_session()
        final = {**session, "status": "completed"}
        # rtsp 会话 stop 不带偏移 → 200，且走服务端停止编排。
        with patch(
            "video_checker.timeline_api.stop_rtsp_session", return_value=final
        ) as stop:
            response = self.client.post(f"/timeline/sessions/{session['id']}/stop", json={})
        self.assertEqual(response.status_code, 200)
        stop.assert_called_once_with(session["id"])
        self.assertEqual(response.json()["status"], "completed")
        # 偏移被忽略：提交偏移仍走编排，不调用 timeline_service.stop_session。
        with patch(
            "video_checker.timeline_api.stop_rtsp_session", return_value=final
        ) as stop_again:
            ignored = self.client.post(
                f"/timeline/sessions/{session['id']}/stop",
                json={"end_offset": 3, "last_allocated_end": 3},
            )
        self.assertEqual(ignored.status_code, 200)
        stop_again.assert_called_once_with(session["id"])
        # finish 对 rtsp 来源 409：服务端收尾，前端不调用。
        finished = self.client.post(f"/timeline/sessions/{session['id']}/finish")
        self.assertEqual(finished.status_code, 409)
        # GET /timeline/sessions?source= 按来源列精确过滤。
        timeline_service.create_session(
            [self.behavior["id"]], 15, 1, 1, "Asia/Shanghai", source="browser_camera"
        )
        filtered = self.client.get("/timeline/sessions", params={"source": "rtsp_camera"})
        self.assertEqual(filtered.status_code, 200)
        self.assertEqual(filtered.json()["total"], 1)
        self.assertEqual(
            [item["id"] for item in filtered.json()["items"]], [session["id"]]
        )
        self.assertEqual(self.client.get("/timeline/sessions").json()["total"], 2)

    def test_stop_browser_requires_offsets(self):
        """浏览器来源 stop 缺任一偏移 422；两个偏移都提供时语义不变（200 stopping）。"""
        session = timeline_service.create_session(
            [self.behavior["id"]], 15, 1, 1, "Asia/Shanghai"
        )
        for body in ({}, {"end_offset": 15}, {"last_allocated_end": 15}):
            response = self.client.post(
                f"/timeline/sessions/{session['id']}/stop", json=body
            )
            self.assertEqual(response.status_code, 422, body)
        ok = self.client.post(
            f"/timeline/sessions/{session['id']}/stop",
            json={"end_offset": 15, "last_allocated_end": 15},
        )
        self.assertEqual(ok.status_code, 200)
        self.assertEqual(ok.json()["status"], "stopping")

    def test_daily_rtsp_route_validation(self):
        """POST /timeline/daily/rtsp 合法 201（含初始摘要）；RtspCaptureError → 422。"""
        session = timeline_service.create_session(
            [self.behavior["id"]], 15, 1, 2, "Asia/Shanghai", source="daily_rtsp_camera"
        )
        payload = {
            "behavior_ids": [self.behavior["id"]], "segment": 15, "fps": 1,
            "workers": 2, "timezone": "Asia/Shanghai",
        }
        with patch(
            "video_checker.timeline_api.start_rtsp_session", return_value=session
        ) as start:
            response = self.client.post("/timeline/daily/rtsp", json=payload)
        self.assertEqual(response.status_code, 201)
        start.assert_called_once_with(
            [self.behavior["id"]], 15, 1, 2, "Asia/Shanghai", daily=True
        )
        body = response.json()
        self.assertEqual(body["session_id"], session["id"])
        self.assertEqual(body["status"], "running")
        for key in ("activities", "pending_candidates", "unknown_intervals", "next_window"):
            self.assertIn(key, body)
        # 探测失败：422 且 detail 为“无法连接 RTSP 流：{探测原文}”。
        with patch(
            "video_checker.timeline_api.start_rtsp_session",
            side_effect=RtspCaptureError("Connection refused"),
        ):
            capture = self.client.post("/timeline/daily/rtsp", json=payload)
        self.assertEqual(capture.status_code, 422)
        self.assertEqual(capture.json()["detail"], "无法连接 RTSP 流：Connection refused")
        # behavior_ids=[] 触发输入校验 422。
        empty = self.client.post(
            "/timeline/daily/rtsp", json={**payload, "behavior_ids": []}
        )
        self.assertEqual(empty.status_code, 422)
        # 参数校验失败/未配置 RTSP 源：422；缺模型密钥或 ffmpeg 不可用：503。
        for error in (
            SessionValidationError("时区名称无效"),
            RtspSourceError("尚未配置 RTSP 视频源"),
        ):
            with patch(
                "video_checker.timeline_api.start_rtsp_session", side_effect=error
            ):
                rejected = self.client.post("/timeline/daily/rtsp", json=payload)
            self.assertEqual(rejected.status_code, 422)
            self.assertEqual(rejected.json()["detail"], str(error))
        for error in (
            ProviderConfigError("请先设置环境变量 DASHSCOPE_API_KEY"),
            FileNotFoundError("ffmpeg"), OSError("ffmpeg"),
        ):
            with patch(
                "video_checker.timeline_api.start_rtsp_session", side_effect=error
            ):
                unavailable = self.client.post("/timeline/daily/rtsp", json=payload)
            self.assertEqual(unavailable.status_code, 503)
        with patch(
            "video_checker.timeline_api.start_rtsp_session", side_effect=OSError("ffmpeg")
        ):
            unavailable = self.client.post("/timeline/daily/rtsp", json=payload)
        self.assertIn("ffmpeg 不可用", unavailable.json()["detail"])


class RtspCaptureHelperTests(unittest.TestCase):
    """rtsp_capture 的 URL 拼装与探测本体；subprocess 全部 mock，不运行真实 ffmpeg。"""

    def test_build_input_url_embeds_credentials(self):
        self.assertEqual(
            build_input_url("rtsp://192.168.1.10:554/stream", "alice", "s3cret"),
            "rtsp://alice:s3cret@192.168.1.10:554/stream",
        )
        self.assertEqual(
            build_input_url("rtsp://host/stream", "alice", None),
            "rtsp://alice@host/stream",
        )
        self.assertEqual(
            build_input_url("rtsp://host/stream", None, None), "rtsp://host/stream"
        )
        # 特殊字符必须百分号编码，URL 内已有 userinfo 按传入字段整体替换。
        self.assertEqual(
            build_input_url("rtsp://old:pass@host/stream", "a@b", "p:/x"),
            "rtsp://a%40b:p%3A%2Fx@host/stream",
        )

    def test_probe_ok_and_failure_message_is_sanitized(self):
        with patch(
            "video_checker.rtsp_capture.subprocess.run",
            return_value=subprocess.CompletedProcess([], 0, b"", b""),
        ):
            ok, message = probe_rtsp_stream("rtsp://host/stream", None, None)
        self.assertTrue(ok)
        self.assertIn("首帧", message)
        with patch(
            "video_checker.rtsp_capture.subprocess.run",
            return_value=subprocess.CompletedProcess(
                [], 1, b"", b"rtsp://alice:s3cret@host/stream: Connection refused\n"
            ),
        ):
            ok, message = probe_rtsp_stream("rtsp://host/stream", "alice", "s3cret")
        self.assertFalse(ok)
        self.assertIn("Connection refused", message)
        self.assertNotIn("s3cret", message)
        self.assertNotIn("alice", message)

    def test_probe_timeout_false_and_missing_binary_raises(self):
        with patch(
            "video_checker.rtsp_capture.subprocess.run",
            side_effect=subprocess.TimeoutExpired(cmd="ffmpeg", timeout=10.0),
        ):
            self.assertEqual(
                probe_rtsp_stream("rtsp://host/stream", None, None), (False, "连接超时")
            )
        with patch(
            "video_checker.rtsp_capture.subprocess.run",
            side_effect=FileNotFoundError("ffmpeg"),
        ):
            with self.assertRaises(FileNotFoundError):
                probe_rtsp_stream("rtsp://host/stream", None, None)


if __name__ == "__main__":
    unittest.main()
