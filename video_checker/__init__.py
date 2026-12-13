"""video_checker 包的公共接口。

“包”就是包含 __init__.py 的 Python 目录。这里把分散在不同模块中的常用函数
集中导出，让调用方可以直接写：

    from video_checker import probe_duration, analyze_segments

而不必记住每个函数具体位于哪个文件。
"""

# 相对导入中的点号表示“当前包”。例如 .analysis 指 video_checker/analysis.py。
from .analysis import (
    analyze_segments,
    build_message_content,
    build_prompt,
    call_segment,
    encode_image,
    parse_model_response,
    sample_frames,
)
from .cli import main, run
from .config import (
    MAX_FRAMES_PER_CALL,
    PROVIDERS,
    ProviderConfig,
    ProviderConfigError,
    resolve_provider,
)
from .detector import detect_camera_segment, detect_video
from .media import VideoProcessingError, extract_frames, group_segments, probe_duration
from .report import build_report, save_report

# 声明包的公共接口清单，也方便阅读者快速了解这个项目提供哪些主要功能。
__all__ = [
    "MAX_FRAMES_PER_CALL",
    "PROVIDERS",
    "ProviderConfig",
    "ProviderConfigError",
    "VideoProcessingError",
    "analyze_segments",
    "build_message_content",
    "build_prompt",
    "build_report",
    "call_segment",
    "detect_camera_segment",
    "detect_video",
    "encode_image",
    "extract_frames",
    "group_segments",
    "main",
    "parse_model_response",
    "probe_duration",
    "resolve_provider",
    "run",
    "sample_frames",
    "save_report",
]
