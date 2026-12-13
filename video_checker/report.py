"""检测报告：整理模型结果并写入 JSON 文件。

本文件不关心视频如何抽帧，也不关心模型如何调用，只负责最终的报告结构。
"""

import json
from typing import Any

from .analysis import SegmentResult

# Report 也是字典；Any 表示不同字段可以包含字符串、数字、列表等不同类型的值。
Report = dict[str, Any]


def build_report(
    video: str,
    behavior: str,
    provider: str,
    model: str,
    results: list[SegmentResult],
) -> Report:
    """把各分段结果整理成最终报告。

    参数：
        video: 用户传入的视频路径。
        behavior: 要检测的行为描述。
        provider: 服务商名称，例如 dashscope。
        model: 实际使用的模型名称，包含命令行覆盖后的值。
        results: 所有分段的检测结果，可能按请求完成顺序排列。

    返回：
        包含检测概况、命中分段和全部分段的字典。
    """
    # 并发请求可能乱序完成，所以保存前按 start 从小到大排序。
    # lambda 是简短的匿名函数，这里告诉 sorted 使用每项的 start 作为排序依据。
    ordered_results = sorted(results, key=lambda result: result["start"])

    # 只有 JSON 布尔值 true 才表示命中，避免字符串 "false" 因非空而被误判。
    hits = [result for result in ordered_results if result.get("found") is True]

    return {
        # 基本信息：方便以后看到报告时知道它对应哪个视频和哪次检测。
        "video": video,
        "behavior": behavior,
        "provider": provider,
        "model": model,
        "total_segments": len(ordered_results),
        # hits 保留完整的命中记录，包括置信度和模型给出的证据。
        "hits": hits,
        # hit_time_ranges 是便于快速阅读的时间概览，例如 ["0-15s", "30-45s"]。
        "hit_time_ranges": [
            f"{result['start']:.0f}-{result['end']:.0f}s" for result in hits
        ],
        # all_segments 同时保留未命中和调用失败的记录，便于审计和排查漏检。
        "all_segments": ordered_results,
    }


def save_report(report: Report, output: str) -> None:
    """把报告字典保存为便于阅读的 JSON 文件。

    参数：
        report: build_report 生成的报告。
        output: 输出文件路径，默认由命令行设置为 result.json。
    """
    # "w" 表示写入文本；文件已存在时会覆盖，with 会在写完后自动关闭文件。
    # UTF-8 可以正确保存中文路径、行为描述和模型证据。
    with open(output, "w", encoding="utf-8") as file:
        # ensure_ascii=False：中文直接保存为中文，而不是 \\uXXXX 转义形式。
        # indent=2：每层缩进两个空格，方便直接打开文件阅读。
        json.dump(report, file, ensure_ascii=False, indent=2)
