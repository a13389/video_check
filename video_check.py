#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""零硬件视频行为检测：命令行启动入口。

这个文件只负责“启动程序”，具体功能都放在 video_checker 包中。
这样拆分后，想修改抽帧、模型调用或报告格式时，可以快速找到对应文件。

完整处理流程：
    1. 读取 .env 中的 API 密钥；
    2. 使用 ffprobe 获取视频时长；
    3. 使用 ffmpeg 把视频拆成一张张 JPEG 图片；
    4. 按时间把图片分组，并发请求云端视觉模型；
    5. 汇总模型判断，保存为 JSON 报告。

命令行用法：
    python video_check.py 视频.mp4 --behavior "有人摔倒"
    python video_check.py 视频.mp4 --behavior "有人翻越围栏" \
        --provider gemini --segment 10 --fps 1

依赖安装：
    pip install openai pillow python-dotenv
    另外还需要在操作系统中安装 ffmpeg 和 ffprobe。

密钥配置：
    在本文件同目录的 .env 中配置 DASHSCOPE_API_KEY 或 GEMINI_API_KEY。
    如果终端里已经存在同名环境变量，则优先使用终端中的值。

注意：程序分析的是抽帧图片，而不是连续视频或音频；模型结果仅供辅助审核。
"""

from pathlib import Path

# python-dotenv 能把 .env 文件中的 KEY=VALUE 配置读取到环境变量中。
from dotenv import load_dotenv

# 从核心包导入程序入口和原有公共函数。
# 保留这些导入，是为了让旧代码中的“from video_check import ...”继续可用。
from video_checker import (
    MAX_FRAMES_PER_CALL,
    PROVIDERS,
    analyze_segments,
    build_prompt,
    build_report,
    call_segment,
    encode_image,
    extract_frames,
    group_segments,
    main,
    probe_duration,
    sample_frames,
    save_report,
)

# __file__ 是当前 Python 文件的路径；resolve() 会得到它的绝对路径。
# with_name(".env") 表示找到与当前脚本同目录的 .env 文件。
# 因此，即使从其他目录运行本脚本，也能正确找到项目配置。
# load_dotenv 默认不会覆盖已经存在的终端环境变量。
load_dotenv(Path(__file__).resolve().with_name(".env"))

# __all__ 声明使用“from video_check import *”时会导入哪些名称。
# 它主要是给其他开发者看的公共接口清单，不影响直接运行本文件。
__all__ = [
    "MAX_FRAMES_PER_CALL",
    "PROVIDERS",
    "analyze_segments",
    "build_prompt",
    "build_report",
    "call_segment",
    "encode_image",
    "extract_frames",
    "group_segments",
    "main",
    "probe_duration",
    "sample_frames",
    "save_report",
]


# 只有直接执行“python video_check.py ...”时，__name__ 才等于 "__main__"。
# 如果其他 Python 文件只是 import 本文件，就不会自动开始分析视频。
if __name__ == "__main__":
    main()
