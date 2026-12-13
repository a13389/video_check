"""浏览器摄像头 JPEG 的共享校验与临时文件写入。"""

from pathlib import Path
from typing import Protocol, BinaryIO


MAX_CAMERA_FRAMES_PER_SEGMENT = 256
MAX_CAMERA_FRAME_BYTES = 5 * 1024 * 1024
MAX_CAMERA_REQUEST_BYTES = 50 * 1024 * 1024
CAMERA_UPLOAD_CHUNK_BYTES = 1024 * 1024


class UploadLike(Protocol):
    content_type: str | None
    file: BinaryIO


class CameraUploadError(ValueError):
    """上传帧不符合限制；HTTP 层统一转换为 422。"""


def save_camera_frames(
    frames: list[UploadLike],
    tmp_dir: str,
    *,
    max_frames: int = MAX_CAMERA_FRAMES_PER_SEGMENT,
    max_frame_bytes: int = MAX_CAMERA_FRAME_BYTES,
    max_request_bytes: int = MAX_CAMERA_REQUEST_BYTES,
) -> list[str]:
    """按上传顺序保存 JPEG，服务端生成路径，不使用用户文件名。"""
    if not frames:
        raise CameraUploadError("摄像头分段至少需要一张图片")
    if len(frames) > max_frames:
        raise CameraUploadError(
            f"每个摄像头分段最多上传 {max_frames} 张图片"
        )

    paths = []
    total_bytes = 0
    for index, frame in enumerate(frames, start=1):
        if (frame.content_type or "").lower() != "image/jpeg":
            raise CameraUploadError(f"第 {index} 帧必须是 JPEG 图片")

        path = Path(tmp_dir, f"frame_{index:09d}.jpg")
        frame_bytes = 0
        with path.open("wb") as destination:
            while chunk := frame.file.read(CAMERA_UPLOAD_CHUNK_BYTES):
                if frame_bytes == 0 and not chunk.startswith(b"\xff\xd8\xff"):
                    raise CameraUploadError(f"第 {index} 帧不是有效的 JPEG 图片")
                frame_bytes += len(chunk)
                total_bytes += len(chunk)
                if frame_bytes > max_frame_bytes:
                    raise CameraUploadError(f"第 {index} 帧超过 5 MiB 大小限制")
                if total_bytes > max_request_bytes:
                    raise CameraUploadError("单个摄像头分段的图片总大小不能超过 50 MiB")
                destination.write(chunk)

        if frame_bytes == 0:
            raise CameraUploadError(f"第 {index} 帧不能为空")
        paths.append(str(path))
    return paths
