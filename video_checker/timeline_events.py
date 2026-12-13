"""不依赖数据库、网络或当前时间的事件分类、合并和日汇总。"""

import uuid
from collections import Counter
from datetime import datetime, time, timedelta, timezone as dt_timezone
from typing import Any
from zoneinfo import ZoneInfo


EVENT_NAMESPACE = uuid.UUID("f127d51f-7af8-4e0f-9677-9b5463210a01")
EPSILON = 1e-6


def _assessment(observation: dict[str, Any], behavior_id: str) -> dict[str, Any] | None:
    value = observation.get("assessments", {}).get(behavior_id)
    return value if isinstance(value, dict) else None


def _classification(observation: dict[str, Any], behavior_id: str) -> str:
    assessment = _assessment(observation, behavior_id)
    if observation.get("status") != "success" or not assessment:
        return "unknown"
    confidence = assessment.get("confidence")
    if confidence == "error":
        return "unknown"
    if confidence == "low":
        return "review"
    if assessment.get("found") is True and confidence in {"high", "medium"}:
        return "candidate"
    return "clear"


def _normalize_text(value: Any) -> str:
    return " ".join(str(value or "").split())


def _draft(
    observations: list[dict[str, Any]], behavior: dict[str, Any],
    candidates: list[dict[str, Any]], record_type: str, final: bool,
) -> dict[str, Any]:
    first, last = candidates[0], candidates[-1]
    source_ids = [item["window_id"] for item in candidates]
    first_assessment = _assessment(first, behavior["id"]) or {}
    session_id = first.get("session_id", "session")
    event_id = str(uuid.uuid5(
        EVENT_NAMESPACE,
        f"{session_id}:{behavior['id']}:{record_type}:{source_ids[0]}",
    ))
    confidence = Counter(
        _assessment(item, behavior["id"])["confidence"] for item in candidates
    )
    summaries = []
    for item in candidates:
        text = _normalize_text(_assessment(item, behavior["id"]).get("evidence"))
        if text and text not in summaries:
            summaries.append(text)
    if behavior["kind"] == "open_catchall":
        activity = (
            _normalize_text(first_assessment.get("description"))
            or (summaries[0] if summaries else "")
            or str(behavior.get("display_label") or behavior.get("name") or "")
        )
    else:
        activity = str(behavior.get("display_label") or behavior.get("name") or "")
    effective = 0.0
    if record_type == "candidate" or behavior["kind"] in {"continuous", "open_catchall"}:
        effective = sum(item["end_offset"] - item["start_offset"] for item in candidates)
    has_unknown = any(
        _classification(item, behavior["id"]) == "unknown"
        and item["start_offset"] >= first["start_offset"] - EPSILON
        and item["end_offset"] <= last["end_offset"] + EPSILON
        for item in observations
    )
    return {
        "event_id": event_id,
        "session_id": session_id,
        "behavior_id": behavior["id"],
        "behavior_version": behavior["version"],
        "record_type": record_type,
        "activity": activity,
        "start_offset": first["start_offset"],
        "end_offset": last["end_offset"],
        "coverage_seconds": last["end_offset"] - first["start_offset"],
        "effective_seconds": effective,
        "evidence_summary": "；".join(summaries),
        "confidence_summary": {
            key: confidence.get(key, 0) for key in ("high", "medium", "low")
        },
        "has_unknown_gap": has_unknown,
        "source_window_ids": source_ids,
        "state": "final" if final else "provisional",
    }


def _continuous_items(
    observations: list[dict[str, Any]], behavior: dict[str, Any], final: bool
) -> list[dict[str, Any]]:
    drafts = []
    pending = None
    active = []
    merge_gap = behavior["merge_gap_seconds"]

    def close_active():
        nonlocal active
        if active:
            drafts.append(_draft(observations, behavior, active, "event", final))
            active = []

    def close_pending():
        nonlocal pending
        if pending is not None:
            drafts.append(_draft(observations, behavior, [pending], "candidate", final))
            pending = None

    for item in observations:
        classification = _classification(item, behavior["id"])
        if classification == "review":
            close_pending()
            drafts.append(_draft(observations, behavior, [item], "candidate", final))
            continue
        if classification != "candidate":
            if not active:
                close_pending()
            continue
        if active:
            last_candidate = active[-1]
            if item["start_offset"] - last_candidate["end_offset"] <= merge_gap + EPSILON:
                active.append(item)
            else:
                close_active()
                pending = item
            continue
        if pending is not None:
            if abs(item["start_offset"] - pending["end_offset"]) <= EPSILON:
                active = [pending, item]
                pending = None
            else:
                close_pending()
                pending = item
        else:
            pending = item
    close_active()
    close_pending()
    return drafts


def _instant_items(
    observations: list[dict[str, Any]], behavior: dict[str, Any], final: bool
) -> list[dict[str, Any]]:
    drafts = []
    candidates = []
    for item in observations:
        classification = _classification(item, behavior["id"])
        if classification == "review":
            drafts.append(_draft(observations, behavior, [item], "candidate", final))
        elif classification == "candidate":
            candidates.append(item)

    groups = []
    for item in candidates:
        if groups and item["start_offset"] - groups[-1][-1]["end_offset"] <= behavior["group_gap_seconds"] + EPSILON:
            groups[-1].append(item)
        else:
            groups.append([item])
    for group in groups:
        high = any(_assessment(item, behavior["id"])["confidence"] == "high" for item in group)
        mediums = [
            item for item in group
            if _assessment(item, behavior["id"])["confidence"] == "medium"
        ]
        paired = any(
            later["start_offset"] - earlier["start_offset"] <= behavior["pair_window_seconds"] + EPSILON
            for index, earlier in enumerate(mediums)
            for later in mediums[index + 1:]
        )
        if high or paired:
            drafts.append(_draft(observations, behavior, group, "event", final))
        else:
            drafts.extend(
                _draft(observations, behavior, [item], "candidate", final)
                for item in group
            )
    return drafts


def _open_catchall_items(
    observations: list[dict[str, Any]], behavior: dict[str, Any], final: bool
) -> list[dict[str, Any]]:
    """open_catchall 命中即事件；仅归一化描述相同且间隔不超过合并窗口才合并。"""
    drafts = []
    active = []
    active_key = ""

    def close_active():
        nonlocal active, active_key
        if active:
            drafts.append(_draft(observations, behavior, active, "event", final))
            active = []
            active_key = ""

    merge_gap = behavior["merge_gap_seconds"]
    for item in observations:
        classification = _classification(item, behavior["id"])
        if classification == "review":
            drafts.append(_draft(observations, behavior, [item], "candidate", final))
            continue
        if classification != "candidate":
            continue
        assessment = _assessment(item, behavior["id"]) or {}
        key = _normalize_text(assessment.get("description"))
        if (
            active
            and key == active_key
            and item["start_offset"] - active[-1]["end_offset"] <= merge_gap + EPSILON
        ):
            active.append(item)
        else:
            close_active()
            active = [item]
            active_key = key
    close_active()
    return drafts


def rebuild_session_items(
    observations: list[dict[str, Any]],
    behavior_snapshots: list[dict[str, Any]],
    final: bool,
) -> list[dict[str, Any]]:
    """从完整观察集合确定性重建所有事件和待确认候选。"""
    ordered = sorted(observations, key=lambda item: (item["start_offset"], item["window_id"]))
    result = []
    for behavior in behavior_snapshots:
        if behavior["kind"] == "continuous":
            result.extend(_continuous_items(ordered, behavior, final))
        elif behavior["kind"] == "open_catchall":
            result.extend(_open_catchall_items(ordered, behavior, final))
        else:
            result.extend(_instant_items(ordered, behavior, final))
    return sorted(
        result,
        key=lambda item: (item["behavior_id"], item["start_offset"], item["record_type"]),
    )


def partition_confirmed_candidates(
    items: list[dict[str, Any]],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """把重建结果拆成主时间线事件和待确认候选两个列表。"""
    events = [item for item in items if item["record_type"] == "event"]
    candidates = [item for item in items if item["record_type"] == "candidate"]
    return events, candidates


def build_unknown_intervals(
    observations: list[dict[str, Any]], behavior_id: str
) -> list[dict[str, Any]]:
    result = []
    for item in sorted(observations, key=lambda value: value["start_offset"]):
        if _classification(item, behavior_id) != "unknown":
            continue
        assessment = _assessment(item, behavior_id) or {}
        result.append({
            "session_id": item.get("session_id"),
            "behavior_id": behavior_id,
            "window_id": item["window_id"],
            "start_offset": item["start_offset"],
            "end_offset": item["end_offset"],
            "start_at": item.get("start_at"),
            "end_at": item.get("end_at"),
            "error_type": item.get("error_type") or "analysis_error",
            "error_detail": item.get("error_detail") or assessment.get("evidence", ""),
        })
    return result


def _parse_time(value: str) -> datetime:
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


def local_day_bounds(date: str, timezone: str) -> tuple[datetime, datetime]:
    """返回本地自然日两个午夜对应的 UTC 半开区间。"""
    zone = ZoneInfo(timezone)
    local_date = datetime.strptime(date, "%Y-%m-%d").date()
    day_start = datetime.combine(local_date, time.min, zone)
    day_end = datetime.combine(local_date + timedelta(days=1), time.min, zone)
    return (
        day_start.astimezone(dt_timezone.utc),
        day_end.astimezone(dt_timezone.utc),
    )


def _overlap_seconds(
    start_at: str, end_at: str, day_start: datetime, day_end: datetime
) -> float:
    start = max(_parse_time(start_at).astimezone(dt_timezone.utc), day_start)
    end = min(_parse_time(end_at).astimezone(dt_timezone.utc), day_end)
    return max(0.0, (end - start).total_seconds())


def build_daily_summary(
    sessions: list[dict[str, Any]],
    observations: list[dict[str, Any]],
    events: list[dict[str, Any]],
    date: str,
    timezone: str,
) -> dict[str, dict[str, float | int]]:
    """按本地日实际重叠部分汇总正式事件、候选来源有效时长和未知时长。"""
    day_start, day_end = local_day_bounds(date, timezone)
    behavior_snapshots = {
        (session["id"], behavior["id"]): behavior
        for session in sessions
        for behavior in session.get("behaviors", [])
        if behavior.get("include_daily_summary") is True
    }
    summary = {
        behavior_id: {"event_count": 0, "effective_seconds": 0.0, "unknown_seconds": 0.0}
        for _session_id, behavior_id in behavior_snapshots
    }
    observations_by_window = {
        (item.get("session_id"), item["window_id"]): item for item in observations
    }

    for event in events:
        key = (event.get("session_id"), event["behavior_id"])
        behavior = behavior_snapshots.get(key)
        if (
            behavior is None
            or event["record_type"] != "event"
            or not event.get("start_at")
            or not event.get("end_at")
        ):
            continue
        event_start = _parse_time(event["start_at"]).astimezone(dt_timezone.utc)
        event_end = _parse_time(event["end_at"]).astimezone(dt_timezone.utc)
        if event_start >= day_end or event_end <= day_start:
            continue
        row = summary[event["behavior_id"]]
        row["event_count"] += 1
        if behavior["kind"] not in {"continuous", "open_catchall"}:
            continue
        for window_id in event.get("source_window_ids", []):
            item = observations_by_window.get((event.get("session_id"), window_id))
            if (
                not item
                or not item.get("start_at")
                or not item.get("end_at")
                or _classification(item, event["behavior_id"]) != "candidate"
            ):
                continue
            row["effective_seconds"] += _overlap_seconds(
                item["start_at"], item["end_at"], day_start, day_end
            )

    session_behavior_ids: dict[str, list[str]] = {}
    for session_id, behavior_id in behavior_snapshots:
        session_behavior_ids.setdefault(session_id, []).append(behavior_id)
    for item in observations:
        behavior_ids = session_behavior_ids.get(item.get("session_id"), [])
        if not behavior_ids or not item.get("start_at") or not item.get("end_at"):
            continue
        overlap = _overlap_seconds(item["start_at"], item["end_at"], day_start, day_end)
        if overlap <= 0:
            continue
        for behavior_id in behavior_ids:
            if _classification(item, behavior_id) == "unknown":
                summary[behavior_id]["unknown_seconds"] += overlap
    return summary
