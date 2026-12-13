"""在 multipart 表单解析前限制视频上传的实际 ASGI 请求体大小。"""

import json

from starlette.types import ASGIApp, Message, Receive, Scope, Send

from . import config


class _UploadTooLarge(Exception):
    """请求体实际累计字节数已超过视频上传上限。"""


async def _send_limit_response(send: Send) -> None:
    body = json.dumps(
        {"detail": "上传视频请求超过 1 GiB 上限"},
        ensure_ascii=False,
        separators=(",", ":"),
    ).encode("utf-8")
    await send(
        {
            "type": "http.response.start",
            "status": 413,
            "headers": [
                (b"content-type", b"application/json; charset=utf-8"),
                (b"content-length", str(len(body)).encode("ascii")),
            ],
        }
    )
    await send({"type": "http.response.body", "body": body})


class UploadSizeLimitMiddleware:
    """仅限制上传视频的 POST 路由，并在接收每个分块时累计真实请求体字节数。"""

    LIMITED_PATHS = frozenset({"/detect", "/timeline/daily/detect"})

    def __init__(self, app: ASGIApp):
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if (
            scope["type"] != "http"
            or scope["method"] != "POST"
            or scope["path"] not in self.LIMITED_PATHS
        ):
            await self.app(scope, receive, send)
            return

        limit = config.MAX_VIDEO_UPLOAD_BYTES
        for name, value in scope["headers"]:
            if name.lower() == b"content-length":
                try:
                    declared_length = int(value)
                except ValueError:
                    break
                if declared_length > limit:
                    await _send_limit_response(send)
                    return
                break

        received_bytes = 0
        response_started = False

        async def limited_receive() -> Message:
            nonlocal received_bytes
            message = await receive()
            if message["type"] == "http.request":
                received_bytes += len(message.get("body", b""))
                if received_bytes > limit:
                    raise _UploadTooLarge
            return message

        async def tracked_send(message: Message) -> None:
            nonlocal response_started
            if message["type"] == "http.response.start":
                response_started = True
            await send(message)

        try:
            await self.app(scope, limited_receive, tracked_send)
        except _UploadTooLarge:
            if response_started:
                raise
            await _send_limit_response(send)
