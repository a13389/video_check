import os
import sqlite3
import subprocess
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

from video_checker.api import app
from video_checker.config import PROVIDERS
from video_checker.settings import load_settings


class ApiTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp_dir.cleanup)
        database_patch = patch(
            "video_checker.settings.DATABASE_PATH",
            Path(self.temp_dir.name, "test-settings.db"),
        )
        database_patch.start()
        self.addCleanup(database_patch.stop)
        self.client = TestClient(app)

    def test_health(self):
        response = self.client.get("/health")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {"status": "ok"})

    def test_settings_save_sqlite_without_returning_api_key(self):
        response = self.client.put(
            "/settings",
            json={
                "provider": "dashscope",
                "model": "qwen-vl-test",
                "api_key": "super-secret-key",
            },
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["provider"], "dashscope")
        self.assertEqual(response.json()["model"], "qwen-vl-test")
        self.assertTrue(response.json()["has_api_key"])
        self.assertEqual(response.json()["api_key_masked"], "supe****-key")
        self.assertEqual(
            response.json()["providers"]["dashscope"]["api_key_masked"],
            "supe****-key",
        )
        self.assertNotIn("super-secret-key", response.text)

        active_provider, stored = load_settings()
        self.assertEqual(active_provider, "dashscope")
        self.assertEqual(stored["dashscope"]["api_key"], "super-secret-key")

        response = self.client.get("/settings")
        self.assertEqual(response.status_code, 200)
        self.assertNotIn("super-secret-key", response.text)
        self.assertNotIn('"api_key":', response.text)

    def test_settings_retain_key_on_blank_update_and_support_clearing(self):
        self.client.put(
            "/settings",
            json={
                "provider": "dashscope",
                "model": "first-model",
                "api_key": "saved-key",
            },
        )
        response = self.client.put(
            "/settings",
            json={"provider": "dashscope", "model": "second-model"},
        )
        self.assertTrue(response.json()["has_api_key"])

        response = self.client.put(
            "/settings",
            json={
                "provider": "dashscope",
                "model": "second-model",
                "clear_api_key": True,
            },
        )
        self.assertFalse(response.json()["has_api_key"])
        self.assertEqual(response.json()["api_key_masked"], "")
        self.assertNotIn("saved-key", response.text)

    def test_settings_keep_provider_configurations_separate(self):
        self.client.put(
            "/settings",
            json={
                "provider": "dashscope",
                "model": "dashscope-model",
                "api_key": "dashscope-key",
            },
        )
        response = self.client.put(
            "/settings",
            json={
                "provider": "gemini",
                "model": "gemini-model",
                "api_key": "gemini-key",
            },
        )
        payload = response.json()
        self.assertEqual(payload["provider"], "gemini")
        self.assertEqual(payload["providers"]["dashscope"]["model"], "dashscope-model")
        self.assertTrue(payload["providers"]["dashscope"]["has_api_key"])
        self.assertEqual(payload["providers"]["gemini"]["model"], "gemini-model")

    def test_settings_support_multiple_models_per_provider_and_activation(self):
        first = self.client.post(
            "/settings/configurations",
            json={
                "provider": "dashscope",
                "model": "qwen-vl-one",
                "api_key": "first-secret",
            },
        )
        second = self.client.post(
            "/settings/configurations",
            json={
                "provider": "dashscope",
                "model": "qwen-vl-two",
                "api_key": "second-secret",
            },
        )
        self.assertEqual(first.status_code, 200)
        self.assertEqual(second.status_code, 200)
        configurations = second.json()["configurations"]
        self.assertEqual(len(configurations), 2)
        self.assertNotEqual(configurations[0]["id"], configurations[1]["id"])
        self.assertFalse(configurations[0]["is_active"])
        self.assertTrue(configurations[1]["is_active"])
        self.assertEqual(configurations[0]["api_key_masked"], "firs****cret")
        self.assertNotIn("first-secret", second.text)
        self.assertNotIn("second-secret", second.text)

        activated = self.client.put(
            f"/settings/configurations/{configurations[0]['id']}/activate"
        )
        self.assertEqual(activated.status_code, 200)
        self.assertEqual(activated.json()["model"], "qwen-vl-one")
        self.assertEqual(activated.json()["api_key_masked"], "firs****cret")
        self.assertTrue(activated.json()["configurations"][0]["is_active"])

        updated = self.client.put(
            f"/settings/configurations/{configurations[0]['id']}",
            json={"provider": "dashscope", "model": "qwen-vl-renamed"},
        )
        self.assertEqual(updated.status_code, 200)
        self.assertEqual(updated.json()["model"], "qwen-vl-renamed")
        self.assertTrue(updated.json()["has_api_key"])
        self.assertNotIn("first-secret", updated.text)

        missing = self.client.put("/settings/configurations/9999/activate")
        self.assertEqual(missing.status_code, 404)

    def test_settings_migrate_legacy_provider_rows(self):
        database = Path(self.temp_dir.name, "test-settings.db")
        with closing(sqlite3.connect(database)) as connection:
            with connection:
                connection.executescript(
                    """
                    CREATE TABLE provider_settings (
                        provider TEXT PRIMARY KEY,
                        model TEXT NOT NULL,
                        api_key TEXT NOT NULL DEFAULT ''
                    );
                    CREATE TABLE app_state (key TEXT PRIMARY KEY, value TEXT NOT NULL);
                    INSERT INTO provider_settings VALUES
                        ('dashscope', 'legacy-model', 'legacy-secret');
                    INSERT INTO app_state VALUES ('active_provider', 'dashscope');
                    """
                )

        response = self.client.get("/settings")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["model"], "legacy-model")
        self.assertTrue(response.json()["configurations"][0]["is_active"])
        self.assertEqual(
            response.json()["configurations"][0]["api_key_masked"], "lega****cret"
        )
        self.assertNotIn("legacy-secret", response.text)

    def test_settings_reject_blank_model(self):
        response = self.client.put(
            "/settings",
            json={"provider": "dashscope", "model": "   ", "api_key": "key"},
        )
        self.assertEqual(response.status_code, 422)

    def test_configuration_test_returns_ok_and_uses_saved_key(self):
        created = self.client.post(
            "/settings/configurations",
            json={
                "provider": "dashscope",
                "model": "qwen-vl-custom",
                "api_key": "saved-secret",
            },
        )
        self.assertEqual(created.status_code, 200)
        configuration_id = created.json()["configurations"][-1]["id"]

        with patch(
            "video_checker.api.test_provider_connection",
            return_value=(True, "连接正常，该配置可用。"),
        ) as test_connection:
            response = self.client.post(
                f"/settings/configurations/{configuration_id}/test"
            )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            response.json(),
            {"ok": True, "message": "连接正常，该配置可用。"},
        )
        provider_cfg, api_key = test_connection.call_args.args
        self.assertEqual(api_key, "saved-secret")
        self.assertEqual(provider_cfg["model"], "qwen-vl-custom")
        self.assertEqual(provider_cfg["base_url"], PROVIDERS["dashscope"]["base_url"])
        self.assertNotIn("saved-secret", response.text)

    def test_configuration_test_reports_failure(self):
        created = self.client.post(
            "/settings/configurations",
            json={
                "provider": "gemini",
                "model": "gemini-flash-latest",
                "api_key": "bad-secret",
            },
        )
        configuration_id = created.json()["configurations"][-1]["id"]

        with patch(
            "video_checker.api.test_provider_connection",
            return_value=(False, "API Key 无效或已被拒绝"),
        ):
            response = self.client.post(
                f"/settings/configurations/{configuration_id}/test"
            )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            response.json(),
            {"ok": False, "message": "API Key 无效或已被拒绝"},
        )
        self.assertNotIn("bad-secret", response.text)

    def test_configuration_test_rejects_missing_key(self):
        created = self.client.post(
            "/settings/configurations",
            json={
                "provider": "dashscope",
                "model": "qwen-vl-custom",
                "api_key": "saved-secret",
            },
        )
        configuration_id = created.json()["configurations"][-1]["id"]
        cleared = self.client.put(
            f"/settings/configurations/{configuration_id}",
            json={
                "provider": "dashscope",
                "model": "qwen-vl-custom",
                "clear_api_key": True,
            },
        )
        self.assertEqual(cleared.status_code, 200)

        with patch("video_checker.api.test_provider_connection") as test_connection:
            response = self.client.post(
                f"/settings/configurations/{configuration_id}/test"
            )

        self.assertEqual(response.status_code, 422)
        self.assertEqual(response.json()["detail"], "该配置尚未保存 API Key")
        test_connection.assert_not_called()

    def test_configuration_test_returns_404_for_unknown_id(self):
        with patch("video_checker.api.test_provider_connection") as test_connection:
            response = self.client.post("/settings/configurations/9999/test")

        self.assertEqual(response.status_code, 404)
        test_connection.assert_not_called()

    def test_detect_rejects_oversized_content_length_before_processing(self):
        with (
            patch("video_checker.config.MAX_VIDEO_UPLOAD_BYTES", 128),
            patch("video_checker.api.detect_video") as detect,
        ):
            response = self.client.post(
                "/detect",
                data={"behavior": "有人摔倒"},
                files={"video": ("large.mp4", b"x" * 256, "video/mp4")},
            )

        self.assertEqual(response.status_code, 413)
        self.assertEqual(
            response.json(), {"detail": "上传视频请求超过 1 GiB 上限"}
        )
        detect.assert_not_called()

    def test_detect_uploads_file_and_returns_original_report_schema(self):
        report = {
            "video": "测试.mp4",
            "behavior": "有人摔倒",
            "provider": "gemini",
            "model": "test-model",
            "total_segments": 0,
            "hits": [],
            "hit_time_ranges": [],
            "all_segments": [],
        }
        captured = {}

        def fake_detect(*args, **kwargs):
            captured.update(kwargs)
            captured["temp_video"] = args[2]
            self.assertEqual(Path(args[2]).read_bytes(), b"fake-video")
            return report

        with (
            patch.dict(os.environ, {"GEMINI_API_KEY": "test-key"}, clear=False),
            patch("video_checker.api.detect_video", side_effect=fake_detect),
        ):
            response = self.client.post(
                "/detect",
                data={
                    "behavior": "有人摔倒",
                    "provider": "gemini",
                    "model": "test-model",
                    "segment": "10",
                    "fps": "2",
                    "workers": "3",
                },
                files={"video": ("测试.mp4", b"fake-video", "video/mp4")},
            )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), report)
        self.assertEqual(captured["segment"], 10)
        self.assertEqual(captured["fps"], 2)
        self.assertEqual(captured["workers"], 3)
        self.assertEqual(captured["video_name"], "测试.mp4")
        self.assertFalse(Path(captured["temp_video"]).exists())

    def test_detect_uses_active_model_and_key_from_sqlite(self):
        saved = self.client.put(
            "/settings",
            json={
                "provider": "gemini",
                "model": "stored-gemini-model",
                "api_key": "stored-secret",
            },
        )
        configuration_id = saved.json()["configurations"][0]["id"]
        self.client.post(
            "/settings/configurations",
            json={
                "provider": "gemini",
                "model": "another-gemini-model",
                "api_key": "another-secret",
            },
        )
        self.client.put(f"/settings/configurations/{configuration_id}/activate")
        report = {
            "video": "stored.mp4",
            "behavior": "有人摔倒",
            "provider": "gemini",
            "model": "stored-gemini-model",
            "total_segments": 0,
            "hits": [],
            "hit_time_ranges": [],
            "all_segments": [],
        }
        captured = {}

        def fake_detect(*args, **kwargs):
            captured["args"] = args
            return report

        with (
            patch.dict(os.environ, {}, clear=True),
            patch("video_checker.api.detect_video", side_effect=fake_detect),
        ):
            response = self.client.post(
                "/detect",
                data={"behavior": "有人摔倒"},
                files={"video": ("stored.mp4", b"fake-video", "video/mp4")},
            )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), report)
        self.assertEqual(captured["args"][0]["model"], "stored-gemini-model")
        self.assertEqual(captured["args"][1], "stored-secret")
        self.assertEqual(captured["args"][4], "gemini")

    def test_detect_returns_service_unavailable_when_key_is_missing(self):
        with patch.dict(os.environ, {}, clear=True):
            response = self.client.post(
                "/detect",
                data={"behavior": "有人摔倒"},
                files={"video": ("test.mp4", b"fake-video", "video/mp4")},
            )
        self.assertEqual(response.status_code, 503)
        self.assertIn("DASHSCOPE_API_KEY", response.json()["detail"])

    def test_detect_rejects_non_positive_fps(self):
        response = self.client.post(
            "/detect",
            data={"behavior": "有人摔倒", "fps": "0"},
            files={"video": ("test.mp4", b"fake-video", "video/mp4")},
        )
        self.assertEqual(response.status_code, 422)

    @patch.dict(os.environ, {"DASHSCOPE_API_KEY": "test-key"}, clear=False)
    def test_detect_maps_invalid_video_to_unprocessable_entity(self):
        with patch(
            "video_checker.api.detect_video",
            side_effect=subprocess.CalledProcessError(1, "ffprobe"),
        ):
            response = self.client.post(
                "/detect",
                data={"behavior": "有人摔倒"},
                files={"video": ("bad.mp4", b"not-a-video", "video/mp4")},
            )
        self.assertEqual(response.status_code, 422)
        self.assertIn("无法读取或处理视频", response.json()["detail"])

    def test_detect_rejects_non_finite_segment_and_fps(self):
        with patch("video_checker.api.detect_video") as detect:
            for field in ("segment", "fps"):
                for value in ("inf", "-inf", "nan"):
                    with self.subTest(field=field, value=value):
                        response = self.client.post(
                            "/detect",
                            data={"behavior": "有人摔倒", field: value},
                            files={"video": ("test.mp4", b"fake-video", "video/mp4")},
                        )
                        self.assertEqual(response.status_code, 422)
        detect.assert_not_called()

    @patch.dict(os.environ, {"DASHSCOPE_API_KEY": "test-key"}, clear=False)
    def test_detect_maps_video_processing_errors_to_unprocessable_entity(self):
        from video_checker.media import VideoProcessingError

        with patch(
            "video_checker.api.detect_video",
            side_effect=VideoProcessingError("无法解析 ffprobe 返回的视频时长"),
        ):
            response = self.client.post(
                "/detect",
                data={"behavior": "有人摔倒"},
                files={"video": ("bad.mp4", b"fake-video", "video/mp4")},
            )
        self.assertEqual(response.status_code, 422)
        self.assertIn("无法解析", response.json()["detail"])

    @patch.dict(os.environ, {"DASHSCOPE_API_KEY": "test-key"}, clear=False)
    def test_detect_rejects_video_that_produces_zero_frames(self):
        with (
            patch("video_checker.detector.probe_duration", return_value=12),
            patch("video_checker.detector.extract_frames", return_value=[]),
            patch("video_checker.detector.analyze_segments") as analyze,
        ):
            response = self.client.post(
                "/detect",
                data={"behavior": "有人摔倒"},
                files={"video": ("audio.mp4", b"fake-audio", "video/mp4")},
            )
        self.assertEqual(response.status_code, 422)
        self.assertIn("没有可分析", response.json()["detail"])
        analyze.assert_not_called()

    def test_camera_segment_uses_active_configuration_and_cleans_ordered_frames(self):
        self.client.put(
            "/settings",
            json={
                "provider": "gemini",
                "model": "camera-model",
                "api_key": "camera-secret",
            },
        )
        report = {
            "video": "本机摄像头",
            "behavior": "有人摔倒",
            "provider": "gemini",
            "model": "camera-model",
            "total_segments": 1,
            "hits": [],
            "hit_time_ranges": [],
            "all_segments": [
                {
                    "start": 2.5,
                    "end": 7.5,
                    "found": False,
                    "confidence": "low",
                    "evidence": "未见目标行为",
                }
            ],
        }
        captured = {}

        def fake_detect(*args):
            captured["args"] = args
            captured["contents"] = [Path(path).read_bytes() for path in args[2]]
            captured["tmp_dir"] = Path(args[2][0]).parent
            return report

        files = [
            ("frames", ("../../first.jpg", b"\xff\xd8\xfffirst", "image/jpeg")),
            ("frames", ("second.jpg", b"\xff\xd8\xffsecond", "image/jpeg")),
        ]
        with (
            patch.dict(os.environ, {}, clear=True),
            patch("video_checker.api.detect_camera_segment", side_effect=fake_detect),
        ):
            response = self.client.post(
                "/detect/camera/segment",
                data={"behavior": "有人摔倒", "start": "2.5", "end": "7.5"},
                files=files,
            )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), report)
        args = captured["args"]
        self.assertEqual(args[0]["model"], "camera-model")
        self.assertEqual(args[1], "camera-secret")
        self.assertEqual(args[3:], ("有人摔倒", 2.5, 7.5, "gemini"))
        self.assertEqual(
            [Path(path).name for path in args[2]],
            ["frame_000000001.jpg", "frame_000000002.jpg"],
        )
        self.assertEqual(captured["contents"], [b"\xff\xd8\xfffirst", b"\xff\xd8\xffsecond"])
        self.assertFalse(captured["tmp_dir"].exists())

    def test_camera_segment_rejects_invalid_parameters_and_jpeg_uploads(self):
        valid_file = [("frames", ("frame.jpg", b"\xff\xd8\xffimage", "image/jpeg"))]
        invalid_data = [
            {"behavior": "   ", "start": "0", "end": "5"},
            {"behavior": "行为", "start": "-1", "end": "5"},
            {"behavior": "行为", "start": "5", "end": "5"},
            {"behavior": "行为", "start": "6", "end": "5"},
            {"behavior": "行为", "start": "inf", "end": "5"},
            {"behavior": "行为", "start": "0", "end": "nan"},
        ]
        invalid_files = [
            [("frames", ("frame.png", b"\xff\xd8\xffimage", "image/png"))],
            [("frames", ("frame.jpg", b"not-a-jpeg", "image/jpeg"))],
            [("frames", ("frame.jpg", b"", "image/jpeg"))],
        ]
        with (
            patch.dict(os.environ, {"DASHSCOPE_API_KEY": "test-key"}, clear=False),
            patch("video_checker.api.detect_camera_segment") as detect,
        ):
            for data in invalid_data:
                with self.subTest(data=data):
                    response = self.client.post(
                        "/detect/camera/segment", data=data, files=valid_file
                    )
                    self.assertEqual(response.status_code, 422)

            for files in invalid_files:
                with self.subTest(files=files):
                    response = self.client.post(
                        "/detect/camera/segment",
                        data={"behavior": "行为", "start": "0", "end": "5"},
                        files=files,
                    )
                    self.assertEqual(response.status_code, 422)

            response = self.client.post(
                "/detect/camera/segment",
                data={"behavior": "行为", "start": "0", "end": "5"},
                files=[],
            )
            self.assertEqual(response.status_code, 422)

        detect.assert_not_called()

    def test_camera_segment_enforces_frame_count_and_size_limits(self):
        files = [
            ("frames", (f"{index}.jpg", b"\xff\xd8\xffx", "image/jpeg"))
            for index in range(3)
        ]
        with (
            patch.dict(os.environ, {"DASHSCOPE_API_KEY": "test-key"}, clear=False),
            patch("video_checker.api.detect_camera_segment") as detect,
            patch("video_checker.api.MAX_CAMERA_FRAMES_PER_SEGMENT", 2),
        ):
            response = self.client.post(
                "/detect/camera/segment",
                data={"behavior": "行为", "start": "0", "end": "5"},
                files=files,
            )
            self.assertEqual(response.status_code, 422)
            self.assertIn("最多上传", response.json()["detail"])

        with (
            patch.dict(os.environ, {"DASHSCOPE_API_KEY": "test-key"}, clear=False),
            patch("video_checker.api.MAX_CAMERA_FRAME_BYTES", 4),
        ):
            response = self.client.post(
                "/detect/camera/segment",
                data={"behavior": "行为", "start": "0", "end": "5"},
                files=[("frames", ("large.jpg", b"\xff\xd8\xffxx", "image/jpeg"))],
            )
            self.assertEqual(response.status_code, 422)
            self.assertIn("大小限制", response.json()["detail"])

        with (
            patch.dict(os.environ, {"DASHSCOPE_API_KEY": "test-key"}, clear=False),
            patch("video_checker.api.MAX_CAMERA_REQUEST_BYTES", 5),
        ):
            response = self.client.post(
                "/detect/camera/segment",
                data={"behavior": "行为", "start": "0", "end": "5"},
                files=files[:2],
            )
            self.assertEqual(response.status_code, 422)
            self.assertIn("总大小", response.json()["detail"])

        detect.assert_not_called()

    def test_camera_segment_returns_service_unavailable_when_key_is_missing(self):
        with (
            patch.dict(os.environ, {}, clear=True),
            patch("video_checker.api.detect_camera_segment") as detect,
        ):
            response = self.client.post(
                "/detect/camera/segment",
                data={"behavior": "行为", "start": "0", "end": "5"},
                files=[("frames", ("frame.jpg", b"\xff\xd8\xffimage", "image/jpeg"))],
            )

        self.assertEqual(response.status_code, 503)
        self.assertIn("DASHSCOPE_API_KEY", response.json()["detail"])
        detect.assert_not_called()

    def test_camera_segment_model_failure_is_an_error_result_not_http_failure(self):
        failed_segment = {
            "start": 0,
            "end": 5,
            "found": False,
            "confidence": "error",
            "evidence": "调用失败: timeout",
        }
        with (
            patch.dict(os.environ, {"DASHSCOPE_API_KEY": "test-key"}, clear=False),
            patch("video_checker.detector.analyze_segments", return_value=[failed_segment]),
        ):
            response = self.client.post(
                "/detect/camera/segment",
                data={"behavior": "行为", "start": "0", "end": "5"},
                files=[("frames", ("frame.jpg", b"\xff\xd8\xffimage", "image/jpeg"))],
            )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["all_segments"], [failed_segment])
        self.assertEqual(response.json()["hits"], [])
        self.assertEqual(response.json()["video"], "本机摄像头")

    def test_create_configuration_honors_clear_api_key_when_key_is_present(self):
        response = self.client.post(
            "/settings/configurations",
            json={
                "provider": "dashscope",
                "model": "without-key",
                "api_key": "must-not-be-saved",
                "clear_api_key": True,
            },
        )
        self.assertEqual(response.status_code, 200)
        self.assertFalse(response.json()["has_api_key"])
        self.assertNotIn("must-not-be-saved", response.text)

        from video_checker.settings import load_configurations

        _, configurations = load_configurations()
        self.assertEqual(configurations[0]["api_key"], "")

    def test_provider_change_with_blank_key_is_rejected_without_modifying_record(self):
        created = self.client.post(
            "/settings/configurations",
            json={
                "provider": "dashscope",
                "model": "original-model",
                "api_key": "dashscope-secret",
            },
        )
        configuration_id = created.json()["configurations"][0]["id"]
        response = self.client.put(
            f"/settings/configurations/{configuration_id}",
            json={"provider": "gemini", "model": "gemini-model"},
        )
        self.assertEqual(response.status_code, 422)
        self.assertIn("更换服务商", response.json()["detail"])

        from video_checker.settings import load_configurations

        active_id, configurations = load_configurations()
        self.assertEqual(active_id, configuration_id)
        self.assertEqual(configurations[0]["provider"], "dashscope")
        self.assertEqual(configurations[0]["model"], "original-model")
        self.assertEqual(configurations[0]["api_key"], "dashscope-secret")

    def test_provider_change_accepts_new_key(self):
        created = self.client.post(
            "/settings/configurations",
            json={
                "provider": "dashscope",
                "model": "original-model",
                "api_key": "dashscope-secret",
            },
        )
        configuration_id = created.json()["configurations"][0]["id"]
        response = self.client.put(
            f"/settings/configurations/{configuration_id}",
            json={
                "provider": "gemini",
                "model": "gemini-model",
                "api_key": "gemini-secret",
            },
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["provider"], "gemini")
        self.assertNotIn("dashscope-secret", response.text)
        self.assertNotIn("gemini-secret", response.text)

        from video_checker.settings import load_configurations

        _, configurations = load_configurations()
        self.assertEqual(configurations[0]["api_key"], "gemini-secret")

    def test_provider_change_allows_explicit_key_clearing(self):
        created = self.client.post(
            "/settings/configurations",
            json={
                "provider": "dashscope",
                "model": "original-model",
                "api_key": "dashscope-secret",
            },
        )
        configuration_id = created.json()["configurations"][0]["id"]
        response = self.client.put(
            f"/settings/configurations/{configuration_id}",
            json={
                "provider": "gemini",
                "model": "gemini-model",
                "clear_api_key": True,
            },
        )
        self.assertEqual(response.status_code, 200)
        self.assertFalse(response.json()["has_api_key"])

        from video_checker.settings import load_configurations

        _, configurations = load_configurations()
        self.assertEqual(configurations[0]["provider"], "gemini")
        self.assertEqual(configurations[0]["api_key"], "")


if __name__ == "__main__":
    unittest.main()
