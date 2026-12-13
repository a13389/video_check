"""视频预处理：读取时长、抽取图片帧、按时间分段。

本文件只处理本地视频，不会访问云端模型。
可以把“视频”理解成连续播放的图片：抽帧就是按固定间隔取出其中一些图片。
"""

import json
import math
import os
import subprocess
from pathlib import Path

# 类型别名：用更容易理解的名字描述元组和列表中存放的数据。
# Frame 表示一帧：(距离视频开头的秒数, 图片文件路径)。
Frame = tuple[float, str]

# Segment 表示一个时间段：(段起始秒, 段结束秒, 该段内所有图片路径)。
Segment = tuple[float, float, list[str]]


class VideoProcessingError(ValueError):
    """视频元数据或抽帧结果无法用于后续分析。"""


def probe_duration(video_path: str) -> float:
    """使用 ffprobe 读取视频总时长。

    参数：
        video_path: 本地视频文件路径，例如 "video.mp4"。

    返回：
        视频总时长，单位是秒，例如 11.5。

    异常：
        如果 ffprobe 不存在、视频损坏或文件格式无法识别，subprocess 会抛出异常，
        让程序停止处理，而不是继续使用无效视频。
    """
    # subprocess.run 用来从 Python 中运行系统命令。
    # 下面这行等价于在终端执行：
    # ffprobe -v quiet -print_format json -show_format 视频路径
    out = subprocess.run(
        ["ffprobe", "-v", "quiet", "-print_format", "json", "-show_format", video_path],
        # capture_output=True：捕获命令输出，不让它直接刷到终端。
        # text=True：把输出按文本处理，而不是 bytes 二进制数据。
        capture_output=True,
        text=True,
        # check=True：命令执行失败时立即抛出 CalledProcessError。
        check=True,
    )

    # ffprobe 返回的是 JSON 文本，先转成 Python 字典，再取出时长。
    try:
        metadata = json.loads(out.stdout)
        duration = float(metadata["format"]["duration"])
    except (KeyError, TypeError, ValueError) as error:
        raise VideoProcessingError("无法解析 ffprobe 返回的视频时长") from error

    if not math.isfinite(duration) or duration < 0:
        raise VideoProcessingError("ffprobe 返回了无效的视频时长")
    return duration


def extract_frames(video_path: str, fps: float, tmp_dir: str, max_side: int = 640) -> list[Frame]:
    """按固定频率抽取并缩放 JPEG 帧。

    参数：
        video_path: 原始视频路径。
        fps: 每秒抽多少帧。1 表示每秒一张，0.5 表示每两秒一张。
        tmp_dir: 临时图片保存目录；本函数只写入，不负责删除该目录。
        max_side: 缩放后图片长边的上限，默认 640 像素，用于控制请求大小。

    返回：
        按视频时间排序的列表，每项是 (估算时间戳, 图片路径)。
        例如 fps=1 时，时间戳依次为 0、1、2……秒。

    注意：
        缩小图片可以减少 Base64 数据量和模型调用成本，但也可能损失远处小物体的细节。
    """
    subprocess.run(
        [
            # -y：同名文件已存在时直接覆盖；-i：指定输入视频。
            "ffmpeg", "-y", "-i", video_path,
            # -vf 后面是视频滤镜：
            # 1. fps=... 按指定频率抽帧；
            # 2. scale=... 根据横屏或竖屏方向缩放，保持宽高比；
            # 3. -2 表示另一维自动计算并取偶数，以兼容常见编码要求。
            "-vf",
            f"fps={fps},scale='if(gt(iw,ih),min({max_side},iw),-2)':'if(gt(iw,ih),-2,min({max_side},ih))'",
            # -q:v 5：设置 JPEG 图片质量。
            # %09d 是九位递增序号，例如 frame_000000001.jpg，保证文件名排序就是时间排序。
            "-q:v", "5", os.path.join(tmp_dir, "frame_%09d.jpg"),
        ],
        capture_output=True,
        check=True,
    )

    # glob("frame_*.jpg") 找出刚才生成的所有图片，sorted 按文件名升序排列。
    # enumerate 默认从 0 开始计数，因此第 index 张图的估算时间为 index / fps。
    # 这里没有读取图片原始的 PTS 时间戳，而是假设从视频起点开始按固定间隔抽帧。
    return [
        (index / fps, str(path))
        for index, path in enumerate(sorted(Path(tmp_dir).glob("frame_*.jpg")))
    ]


def group_segments(frames: list[Frame], segment_sec: float) -> list[Segment]:
    """把抽出的图片划入连续的时间窗口。

    参数：
        frames: extract_frames 返回的 (时间戳, 图片路径) 列表。
        segment_sec: 每段时长。例如 15 表示 [0, 15)、[15, 30)……。

    返回：
        按开始时间排序的分段列表，每项是 (段开始, 段结束, 段内图片路径列表)。
        只返回实际含有图片的段；最后一段结束时间可能略晚于视频真实结束时间。

    示例：
        segment_sec=15 时，14.9 秒属于第 0 段，15.0 秒属于第 1 段。
    """
    # 字典的键是段编号，值是该段中的图片路径列表。
    segments: dict[int, list[str]] = {}
    for timestamp, path in frames:
        # // 是向下取整除法。例如 14.9 // 15 = 0，15.0 // 15 = 1。
        segment_index = int(timestamp // segment_sec)

        # setdefault：段编号第一次出现时先创建空列表，再把当前图片追加进去。
        segments.setdefault(segment_index, []).append(path)

    # sorted(segments.items()) 按段编号排序，确保结果与视频时间顺序一致。
    # 段编号乘以段时长，就能换算回这一段的开始和结束秒数。
    return [
        (index * segment_sec, (index + 1) * segment_sec, paths)
        for index, paths in sorted(segments.items())
    ]
