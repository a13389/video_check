"""全天活动摘要的自适应窗口建议。

根据最近窗口的观察决定下一个窗口的长度和抽帧率：稳定的长时行为
加倍延长（等比降低 fps 保证帧数上限），行为切换、即时/兜底行为命中
或失败窗口立即恢复会话基础窗口。
"""

from typing import Any


MAX_FRAMES_PER_SEGMENT = 256
RECENT_WINDOW_COUNT = 2
HIT_CONFIDENCE = {"high", "medium"}


def _hit(assessment: dict[str, Any]) -> bool:
    return (
        assessment.get("found") is True
        and assessment.get("confidence") in HIT_CONFIDENCE
    )


def _is_success(item: dict[str, Any]) -> bool:
    return item.get("status") == "success"


def requires_short_window(item: dict[str, Any], behaviors: list[dict[str, Any]]) -> bool:
    """失败、未知或任何即时/开放命中都要求恢复基础短窗口。"""
    if not _is_success(item):
        return True
    for behavior in behaviors:
        assessment = item.get("assessments", {}).get(behavior["id"])
        if not isinstance(assessment, dict):
            continue
        if assessment.get("confidence") == "error":
            return True
        if behavior.get("kind") != "continuous" and assessment.get("found") is True:
            return True
    return False


def suggest_next_window(
    observations: list[dict[str, Any]],
    behaviors: list[dict[str, Any]],
    base_segment: float,
    base_fps: float,
    max_frames: int = MAX_FRAMES_PER_SEGMENT,
    recent_windows: int = RECENT_WINDOW_COUNT,
) -> tuple[float, float]:
    """返回下一个窗口的 (segment_seconds, fps)，始终满足 segment × fps ≤ max_frames。"""
    ordered = sorted(observations, key=lambda item: item["start_offset"])
    recent = ordered[-recent_windows:] if recent_windows > 0 else []
    if len(recent) < recent_windows:
        return base_segment, base_fps

    for item in recent:
        if requires_short_window(item, behaviors):
            return base_segment, base_fps

    # 稳定连续行为共享同一个分析窗口，延长必须同时满足所有稳定行为的
    # 最大分段上限：任一稳定行为缺失有效上限时保守回退基础窗口。
    caps: list[float] = []
    for behavior in behaviors:
        if behavior.get("kind") != "continuous":
            continue
        hits = [
            item
            for item in recent
            if _hit(item.get("assessments", {}).get(behavior["id"]) or {})
        ]
        if len(hits) != len(recent):
            continue
        policy = behavior.get("sampling_policy") or {}
        max_segment = policy.get("max_segment_seconds")
        if not isinstance(max_segment, (int, float)) or max_segment <= base_segment:
            return base_segment, base_fps
        caps.append(float(max_segment))
    if not caps:
        return base_segment, base_fps
    last_length = recent[-1]["end_offset"] - recent[-1]["start_offset"]
    segment = float(min(max(last_length * 2, base_segment), min(caps)))
    fps = float(min(base_fps, max_frames / segment))
    return segment, fps
