import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

import httpx
import openai

from video_checker.analysis import (
    call_segment,
    sample_frames,
    sample_indices,
    test_provider_connection,
)
from video_checker.config import PROVIDERS


def model_response(text):
    return SimpleNamespace(
        choices=[SimpleNamespace(message=SimpleNamespace(content=text))]
    )


class SampleFramesTests(unittest.TestCase):
    def test_sample_indices_use_the_same_even_distribution(self):
        self.assertEqual(sample_indices(10, max_n=4), [0, 2, 5, 7])
        self.assertEqual(sample_indices(2, max_n=4), [0, 1])

    def test_returns_original_list_when_within_limit(self):
        paths = ["0.jpg", "1.jpg"]
        self.assertIs(sample_frames(paths, max_n=2), paths)

    def test_samples_evenly_across_the_whole_segment(self):
        paths = [f"{index}.jpg" for index in range(10)]
        self.assertEqual(
            sample_frames(paths, max_n=4),
            ["0.jpg", "2.jpg", "5.jpg", "7.jpg"],
        )


class CallSegmentTests(unittest.TestCase):
    def test_parses_json_and_adds_real_segment_times(self):
        client = Mock()
        client.chat.completions.create.return_value = model_response(
            '```json\n{"found": true, "confidence": "high", "evidence": "有人倒地"}\n```'
        )

        with (
            patch("openai.OpenAI", return_value=client) as openai_cls,
            patch("video_checker.analysis.encode_image", return_value="encoded"),
        ):
            result = call_segment(
                PROVIDERS["dashscope"], "test-key", "有人摔倒", 0, 15, ["0.jpg"]
            )

        self.assertEqual(
            result,
            {
                "start": 0,
                "end": 15,
                "found": True,
                "confidence": "high",
                "evidence": "有人倒地",
            },
        )
        openai_cls.assert_called_once_with(
            base_url=PROVIDERS["dashscope"]["base_url"],
            api_key="test-key",
            timeout=120,
        )
        request = client.chat.completions.create.call_args.kwargs
        self.assertEqual(request["model"], "qwen3-vl-plus")
        self.assertEqual(request["temperature"], 0)
        self.assertEqual(len(request["messages"][0]["content"]), 2)

    def test_returns_error_record_after_three_failed_attempts(self):
        client = Mock()
        client.chat.completions.create.side_effect = RuntimeError("temporary failure")

        with (
            patch("openai.OpenAI", return_value=client),
            patch("video_checker.analysis.encode_image", return_value="encoded"),
        ):
            result = call_segment(
                PROVIDERS["gemini"], "test-key", "有人摔倒", 15, 30, []
            )

        self.assertFalse(result["found"])
        self.assertEqual(result["confidence"], "error")
        self.assertIn("temporary failure", result["evidence"])
        self.assertEqual(client.chat.completions.create.call_count, 3)

    def test_model_cannot_override_real_segment_times(self):
        client = Mock()
        client.chat.completions.create.return_value = model_response(
            '{"start": 999, "end": 1000, "found": true, '
            '"confidence": "high", "evidence": "有人倒地", "extra": "ignored"}'
        )
        with patch("openai.OpenAI", return_value=client):
            result = call_segment(
                PROVIDERS["dashscope"], "test-key", "有人摔倒", 0, 15, []
            )

        self.assertEqual(result["start"], 0)
        self.assertEqual(result["end"], 15)
        self.assertNotIn("extra", result)

    def test_non_boolean_found_becomes_error_instead_of_hit(self):
        client = Mock()
        client.chat.completions.create.return_value = model_response(
            '{"found": "false", "confidence": "low", "evidence": "未见目标行为"}'
        )
        with patch("openai.OpenAI", return_value=client):
            result = call_segment(
                PROVIDERS["dashscope"], "test-key", "有人摔倒", 0, 15, []
            )

        self.assertIs(result["found"], False)
        self.assertEqual(result["confidence"], "error")
        self.assertIn("found", result["evidence"])
        self.assertEqual(client.chat.completions.create.call_count, 3)

    def test_normalizes_null_evidence_and_confidence(self):
        client = Mock()
        client.chat.completions.create.return_value = model_response(
            '{"found": false, "confidence": null, "evidence": null}'
        )
        with patch("openai.OpenAI", return_value=client):
            result = call_segment(
                PROVIDERS["dashscope"], "test-key", "有人摔倒", 0, 15, []
            )

        self.assertEqual(result["confidence"], "")
        self.assertEqual(result["evidence"], "")

    def test_frame_reading_failure_only_fails_current_segment(self):
        client = Mock()
        with (
            patch("openai.OpenAI", return_value=client),
            patch(
                "video_checker.analysis.build_message_content",
                side_effect=OSError("frame disappeared"),
            ),
        ):
            result = call_segment(
                PROVIDERS["dashscope"], "test-key", "有人摔倒", 0, 15, ["bad.jpg"]
            )

        self.assertEqual(result["confidence"], "error")
        self.assertIn("frame disappeared", result["evidence"])
        client.chat.completions.create.assert_not_called()

    def test_client_construction_failure_returns_error_record(self):
        with patch("openai.OpenAI", side_effect=RuntimeError("client unavailable")):
            result = call_segment(
                PROVIDERS["dashscope"], "test-key", "有人摔倒", 0, 15, []
            )

        self.assertEqual(result["confidence"], "error")
        self.assertIn("client unavailable", result["evidence"])


class AnalyzeSegmentsTests(unittest.TestCase):
    def test_unexpected_segment_failure_does_not_abort_other_segments(self):
        from video_checker.analysis import analyze_segments

        def fake_call(*args):
            start, end = args[3], args[4]
            if start == 15:
                raise RuntimeError("unexpected failure")
            return {
                "start": start,
                "end": end,
                "found": False,
                "confidence": "low",
                "evidence": "未见目标行为",
            }

        with patch("video_checker.analysis.call_segment", side_effect=fake_call):
            results = analyze_segments(
                PROVIDERS["dashscope"],
                "test-key",
                "有人摔倒",
                [(0, 15, []), (15, 30, [])],
                workers=1,
            )

        by_start = {result["start"]: result for result in results}
        self.assertEqual(by_start[0]["confidence"], "low")
        self.assertEqual(by_start[15]["confidence"], "error")
        self.assertIn("unexpected failure", by_start[15]["evidence"])


def request():
    return httpx.Request("POST", "https://api.example.com/v1/chat/completions")


def openai_status_error(cls, status=400):
    # 状态类异常（Authentication/NotFound/BadRequest/RateLimit）的构造签名。
    return cls("server detail", response=httpx.Response(status, request=request()), body=None)


class TestProviderConnectionTests(unittest.TestCase):
    def test_success_returns_ok_message(self):
        client = Mock()
        client.chat.completions.create.return_value = model_response("可用")

        with patch("openai.OpenAI", return_value=client) as openai_cls:
            result = test_provider_connection(PROVIDERS["dashscope"], "test-key")

        self.assertEqual(result, (True, "连接正常，该配置可用。"))
        openai_cls.assert_called_once_with(
            base_url=PROVIDERS["dashscope"]["base_url"],
            api_key="test-key",
            timeout=30,
        )
        request_kwargs = client.chat.completions.create.call_args.kwargs
        self.assertEqual(request_kwargs["model"], "qwen3-vl-plus")
        self.assertEqual(request_kwargs["temperature"], 0)
        self.assertEqual(len(request_kwargs["messages"]), 1)
        self.assertEqual(request_kwargs["messages"][0]["role"], "user")

    def test_auth_error_maps_to_key_message(self):
        client = Mock()
        client.chat.completions.create.side_effect = openai_status_error(
            openai.AuthenticationError, 401
        )

        with patch("openai.OpenAI", return_value=client):
            result = test_provider_connection(PROVIDERS["dashscope"], "test-key")

        self.assertEqual(result, (False, "API Key 无效或已被拒绝"))

    def test_timeout_is_distinguished_from_connection_error(self):
        timeout_client = Mock()
        timeout_client.chat.completions.create.side_effect = openai.APITimeoutError(
            request()
        )
        connection_client = Mock()
        connection_client.chat.completions.create.side_effect = (
            openai.APIConnectionError(request=request())
        )

        with patch("openai.OpenAI", return_value=timeout_client):
            timeout_result = test_provider_connection(PROVIDERS["dashscope"], "test-key")
        with patch("openai.OpenAI", return_value=connection_client):
            connection_result = test_provider_connection(
                PROVIDERS["dashscope"], "test-key"
            )

        self.assertEqual(timeout_result, (False, "请求超时，未能连通服务商"))
        self.assertEqual(connection_result, (False, "网络连接失败，未能访问服务商"))

    def test_unknown_error_reports_type_only_without_leaking_details(self):
        client = Mock()
        client.chat.completions.create.side_effect = ValueError("sk-secret-detail")

        with patch("openai.OpenAI", return_value=client):
            result = test_provider_connection(PROVIDERS["dashscope"], "test-key")

        self.assertEqual(result, (False, "测试失败（ValueError）"))
        self.assertNotIn("sk-secret-detail", result[1])


if __name__ == "__main__":
    unittest.main()
