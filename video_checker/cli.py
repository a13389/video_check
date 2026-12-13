"""命令行界面：解析用户输入、显示进度并串起整个处理流程。

如果只是想了解“程序从哪里开始运行”，可以先阅读本文件最下面的 main，
再向上查看 run 如何依次调用其他模块。
"""

import argparse
import subprocess
import sys
from collections.abc import Sequence

from .analysis import SegmentResult
from .config import (
    PROVIDERS,
    ProviderConfig,
    ProviderConfigError,
    resolve_provider as resolve_provider_settings,
)
from .detector import detect_video
from .media import VideoProcessingError
from .report import Report, save_report


def create_parser() -> argparse.ArgumentParser:
    """创建命令行参数解析器。

    argparse 会自动处理 --help、缺少必填参数和参数类型转换。
    例如 --fps 声明为 float 后，用户输入的文本 "0.5" 会变成小数 0.5。
    """
    parser = argparse.ArgumentParser(description="视频行为检测（纯 API）")

    # 没有 -- 前缀的是位置参数，直接写在命令后，例如：python video_check.py a.mp4 ...
    parser.add_argument("video", help="视频文件路径")
    # required=True 表示必须显式提供 --behavior。
    parser.add_argument("--behavior", required=True, help="要检测的行为描述，如：有人摔倒")
    # choices 限制服务商只能是 PROVIDERS 中已有的键。
    parser.add_argument("--provider", default="dashscope", choices=list(PROVIDERS))
    # 不填写 --model 时值为 None，稍后继续使用服务商的默认模型。
    parser.add_argument("--model", default=None, help="覆盖默认模型名")
    parser.add_argument("--segment", type=float, default=15, help="每段时长（秒），默认 15")
    parser.add_argument("--fps", type=float, default=1, help="抽帧频率，默认每秒 1 帧")
    parser.add_argument("--workers", type=int, default=4, help="并发请求数，免费档建议 2-4")
    # -o 是短选项，--output 是长选项，两者作用相同。
    parser.add_argument("-o", "--output", default="result.json", help="结果保存路径")
    return parser


def resolve_provider(args: argparse.Namespace) -> tuple[ProviderConfig, str]:
    """根据命令行选择服务商，读取密钥并确定实际模型。

    参数：
        args: argparse 解析后的对象，可以通过 args.provider、args.model 等访问参数。

    返回：
        (服务商配置, API 密钥) 元组。

    提前检查密钥，可以避免完成耗时抽帧后，才在第一次模型请求时发现配置缺失。
    """
    try:
        return resolve_provider_settings(args.provider, args.model)
    except ProviderConfigError as error:
        # 保留原 CLI 行为：缺少配置时输出提示并退出，不继续处理视频。
        sys.exit(str(error))


def print_segment_result(result: SegmentResult) -> None:
    """在终端打印一个分段的实时检测结果。"""
    # 只有布尔值 True 才显示检出；错误段会通过 confidence="error" 区分。
    mark = "✓ 检出" if result.get("found") is True else "·"
    evidence = result.get("evidence")
    if evidence is None:
        evidence = ""
    elif not isinstance(evidence, str):
        evidence = str(evidence)
    confidence = result.get("confidence") or ""
    print(
        # :>6.0f 表示右对齐、至少占 6 个字符、小数位保留 0 位，让时间列整齐排列。
        f"  [{result['start']:>6.0f}s-{result['end']:>6.0f}s] {mark} "
        # 证据最多显示前 60 个字符，完整内容仍保存在 JSON 报告中。
        f"{confidence} | {evidence[:60]}"
    )


def run(args: argparse.Namespace) -> Report:
    """执行一次完整检测：预处理视频、并发审核、保存报告。

    该函数与命令行解析分开，因此其他 Python 代码也可以构造参数后直接复用。
    返回报告字典，方便调用方继续做其他处理。
    """
    # 第一步：确定服务商、模型和密钥。
    config, api_key = resolve_provider(args)

    # 共用核心检测流程；CLI 通过回调显示概况和每个分段的实时结果。
    report = detect_video(
        config,
        api_key,
        args.video,
        args.behavior,
        args.provider,
        segment=args.segment,
        fps=args.fps,
        workers=args.workers,
        progress_callback=print_segment_result,
        status_callback=print,
    )
    save_report(report, args.output)

    # 失败分段不等于确认未检出，结论必须区分成功分析和分析失败。
    error_count = sum(
        result.get("confidence") == "error" for result in report["all_segments"]
    )
    if report["hits"]:
        conclusion = (
            f"检出 {len(report['hits'])} 段，时间段 "
            f"{', '.join(report['hit_time_ranges'])}"
        )
        if error_count:
            conclusion += f"；另有 {error_count} 个分段分析失败"
    elif error_count == report["total_segments"] and error_count:
        conclusion = "所有分段均分析失败，无法判断是否检出目标行为"
    elif error_count:
        conclusion = (
            f"未在成功分析的分段中检出目标行为，另有 {error_count} 个分段分析失败"
        )
    else:
        conclusion = "未检出该行为"
    print(f"\n结论：{conclusion}")
    print(f"详细结果已保存到 {args.output}")
    return report


def main(argv: Sequence[str] | None = None) -> None:
    """程序入口：解析命令行参数并启动完整流程。

    参数：
        argv: 可选的参数列表，主要用于自动化测试或其他 Python 代码调用。
              不传时使用用户在终端中实际输入的参数。
    """
    args = create_parser().parse_args(argv)
    try:
        run(args)
    except VideoProcessingError as error:
        sys.exit(str(error))
    except subprocess.CalledProcessError as error:
        sys.exit("无法读取或处理视频，请检查文件是否完整、格式是否受支持")
