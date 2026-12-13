"""可复用的视频与摄像头分段检测流程，供命令行和 FastAPI 服务共同调用。"""

import math
import tempfile
from collections.abc import Callable

from .analysis import ProgressCallback, analyze_segments
from .config import ProviderConfig
from .media import VideoProcessingError, extract_frames, group_segments, probe_duration
from .report import Report, build_report

StatusCallback = Callable[[str], None]


def detect_video(
    provider_cfg: ProviderConfig,
    api_key: str,
    video: str,
    behavior: str,
    provider: str,
    *,
    segment: float = 15,
    fps: float = 1,
    workers: int = 4,
    progress_callback: ProgressCallback | None = None,
    status_callback: StatusCallback | None = None,
    video_name: str | None = None,
) -> Report:
    """检测一个本地视频并返回报告，不负责打印进度或保存文件。

    video_name 用于在线上传场景：报告展示原始文件名，而不是服务端临时路径。
    """
    duration = probe_duration(video)
    if status_callback:
        status_callback(f"视频时长 {duration:.0f}s，抽帧 fps={fps}，分段 {segment}s")

    with tempfile.TemporaryDirectory() as tmp_dir:
        frames = extract_frames(video, fps, tmp_dir)
        if not frames:
            raise VideoProcessingError("未能从视频中抽取任何帧，没有可分析的画面内容")
        segments = group_segments(frames, segment)
        if status_callback:
            status_callback(
                f"共 {len(frames)} 帧，分成 {len(segments)} 段，"
                f"开始调用 {provider_cfg['model']} ..."
            )
        results = analyze_segments(
            provider_cfg,
            api_key,
            behavior,
            segments,
            workers=workers,
            progress_callback=progress_callback,
        )

    return build_report(
        video=video_name or video,
        behavior=behavior,
        provider=provider,
        model=provider_cfg["model"],
        results=results,
    )


def detect_camera_segment(
    provider_cfg: ProviderConfig,
    api_key: str,
    frame_paths: list[str],
    behavior: str,
    start: float,
    end: float,
    provider: str,
    video_name: str = "本机摄像头",
) -> Report:
    """检测浏览器摄像头时间窗口内已抽取的 JPEG 帧。

    调用方负责图片临时目录的生命周期，并必须在本函数返回后再删除图片。
    这里不再调用 ffprobe 或 ffmpeg，也不重复估算帧时间戳。
    """
    if not frame_paths:
        raise VideoProcessingError("摄像头分段至少需要一张图片")
    if (
        not math.isfinite(start)
        or not math.isfinite(end)
        or start < 0
        or end <= start
    ):
        raise VideoProcessingError("摄像头分段时间必须有限，且满足 0 <= start < end")

    results = analyze_segments(
        provider_cfg,
        api_key,
        behavior,
        [(start, end, list(frame_paths))],
        workers=1,
    )
    return build_report(
        video=video_name,
        behavior=behavior,
        provider=provider,
        model=provider_cfg["model"],
        results=results,
    )
