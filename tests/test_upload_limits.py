import asyncio
import json
import unittest
from unittest.mock import patch

from video_checker.upload_limits import UploadSizeLimitMiddleware


class UploadSizeLimitMiddlewareTests(unittest.TestCase):
    def run_asgi(self, app, *, method="POST", path="/detect", chunks):
        scope = {
            "type": "http",
            "asgi": {"version": "3.0"},
            "http_version": "1.1",
            "method": method,
            "scheme": "http",
            "path": path,
            "raw_path": path.encode("ascii"),
            "query_string": b"",
            "headers": [],
            "client": ("testclient", 123),
            "server": ("testserver", 80),
        }
        requests = [
            {"type": "http.request", "body": chunk, "more_body": True}
            for chunk in chunks[:-1]
        ]
        requests.append(
            {"type": "http.request", "body": chunks[-1], "more_body": False}
        )
        sent = []

        async def invoke():
            async def receive():
                return requests.pop(0)

            async def send(message):
                sent.append(message)

            await app(scope, receive, send)

        asyncio.run(invoke())
        return sent

    def test_counts_chunked_body_without_content_length(self):
        async def downstream(scope, receive, send):
            while True:
                message = await receive()
                if not message.get("more_body", False):
                    break
            await send({"type": "http.response.start", "status": 200, "headers": []})
            await send({"type": "http.response.body", "body": b"unexpected"})

        middleware = UploadSizeLimitMiddleware(downstream)
        with patch("video_checker.config.MAX_VIDEO_UPLOAD_BYTES", 128):
            sent = self.run_asgi(middleware, chunks=(b"x" * 64, b"y" * 65))

        self.assertEqual(sent[0]["status"], 413)
        body = b"".join(
            message.get("body", b"")
            for message in sent
            if message["type"] == "http.response.body"
        )
        self.assertEqual(
            json.loads(body), {"detail": "上传视频请求超过 1 GiB 上限"}
        )

    def test_daily_detect_upload_is_limited(self):
        async def downstream(scope, receive, send):
            while True:
                message = await receive()
                if not message.get("more_body", False):
                    break
            await send({"type": "http.response.start", "status": 200, "headers": []})
            await send({"type": "http.response.body", "body": b"ok"})

        middleware = UploadSizeLimitMiddleware(downstream)
        with patch("video_checker.config.MAX_VIDEO_UPLOAD_BYTES", 128):
            sent = self.run_asgi(
                middleware,
                path="/timeline/daily/detect",
                chunks=(b"x" * 64, b"y" * 65),
            )

        self.assertEqual(sent[0]["status"], 413)
        body = b"".join(
            message.get("body", b"")
            for message in sent
            if message["type"] == "http.response.body"
        )
        self.assertEqual(
            json.loads(body), {"detail": "上传视频请求超过 1 GiB 上限"}
        )

    def test_health_and_camera_routes_are_not_limited(self):
        received = []

        async def downstream(scope, receive, send):
            while True:
                message = await receive()
                received.append(message["body"])
                if not message.get("more_body", False):
                    break
            await send({"type": "http.response.start", "status": 200, "headers": []})
            await send({"type": "http.response.body", "body": b"ok"})

        for method, path in (
            ("GET", "/health"),
            ("POST", "/detect/camera/segment"),
        ):
            with self.subTest(path=path):
                received.clear()
                middleware = UploadSizeLimitMiddleware(downstream)
                with patch("video_checker.config.MAX_VIDEO_UPLOAD_BYTES", 128):
                    sent = self.run_asgi(
                        middleware,
                        method=method,
                        path=path,
                        chunks=(b"x" * 64, b"y" * 65),
                    )
                self.assertEqual(sent[0]["status"], 200)
                self.assertEqual(b"".join(received), b"x" * 64 + b"y" * 65)


if __name__ == "__main__":
    unittest.main()
