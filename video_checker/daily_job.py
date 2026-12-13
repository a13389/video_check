"""全天活动摘要的异步离线检测任务。

提交任务只创建会话和任务记录；`run_daily_job` 在后台线程中执行抽帧、
并发分析、收尾和结果汇总。任务进度写入 `daily_detection_jobs`，
服务重启后遗留的 queued/running 任务由 `fail_orphaned_jobs` 标记失败。
"""

import hashlib
import json
import math
import os
import tempfile
import threading
import traceback
import uuid
from concurrent.futures import ThreadPoolExecutor, as_completed
from contextlib import closing
from datetime import datetime, timedelta, timezone as dt_timezone
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from .behavior_store import get_enabled_behavior_ids, load_behavior_snapshots
from .daily_windowing import requires_short_window, suggest_next_window
from .media import VideoProcessingError, extract_frames
from .timeline_events import partition_confirmed_candidates, rebuild_session_items
from .timeline_service import (
    create_session,
    finish_session,
    get_session,
    record_segment,
    start_heartbeat_keeper,
    stop_session,
)
from .timeline_store import open_timeline_database


CONFIDENCE_ORDER = ("high", "medium", "low")


class JobNotFoundError(ValueError):
    """指定离线任务不存在。"""


class JobConflictError(ValueError):
    """任务已启动或已结束，不能重复执行。"""


def _now() -> str:
    return datetime.now(dt_timezone.utc).isoformat()


def _job_row(connection, job_id: str):
    row = connection.execute(
        "SELECT * FROM daily_detection_jobs WHERE job_id = ?", (job_id,)
    ).fetchone()
    if not row:
        raise JobNotFoundError("离线任务不存在")
    return row


def _job_dict(row) -> dict[str, Any]:
    item = dict(row)
    item["progress"] = json.loads(item.pop("progress_json") or "{}")
    item.pop("result_json", None)
    item.pop("session_id", None)
    return item


def submit_daily_detection(
    video_path: str, recording_started_at: datetime | None,
    timezone: str, label: str | None, workers: int,
) -> str:
    """创建 daily 会话与任务记录，返回 job_id；不在此处启动执行线程。"""
    if isinstance(workers, bool) or not isinstance(workers, int) or workers < 1:
        raise ValueError("workers 必须是大于等于 1 的整数")
    behavior_ids = get_enabled_behavior_ids()
    if not behavior_ids:
        raise ValueError("没有启用的全天行为，请先在行为管理中启用后再检测")
    if len(behavior_ids) > 8:
        raise ValueError(
            f"启用中的行为超过 8 个（{len(behavior_ids)} 个），请到行为管理精简后再检测"
        )
    snapshots = load_behavior_snapshots(behavior_ids)
    segments = [
        (item.get("sampling_policy") or {}).get("segment_seconds")
        for item in snapshots
    ]
    frame_rates = [
        (item.get("sampling_policy") or {}).get("fps") for item in snapshots
    ]
    segments = [value for value in segments if isinstance(value, (int, float))]
    frame_rates = [value for value in frame_rates if isinstance(value, (int, float))]
    # 会话基础窗口取全体行为最严格策略：最短分段、最高抽帧率。
    base_segment = float(min(segments)) if segments else 15.0
    base_fps = float(max(frame_rates)) if frame_rates else 1.0
    session = create_session(
        behavior_ids, base_segment, base_fps, workers, timezone,
        started_at=recording_started_at, source="daily_job",
    )
    job_id = str(uuid.uuid4())
    progress = {
        "processed": 0, "total": 0,
        "video_path": str(video_path), "session_label": label or "",
    }
    timestamp = _now()
    with closing(open_timeline_database()) as connection, connection:
        connection.execute(
            """INSERT INTO daily_detection_jobs (
                job_id, session_id, status, progress_json, error_detail,
                created_at, updated_at
            ) VALUES (?, ?, 'queued', ?, '', ?, ?)""",
            (job_id, session["id"], json.dumps(progress, ensure_ascii=False),
             timestamp, timestamp),
        )
    return job_id


def get_job_status(job_id: str) -> dict[str, Any]:
    with closing(open_timeline_database()) as connection:
        row = _job_row(connection, job_id)
    item = _job_dict(row)
    progress = item.pop("progress", {})
    result = {
        "job_id": item["job_id"],
        "status": item["status"],
        "progress": {
            "processed": progress.get("processed", 0),
            "total": progress.get("total", 0),
        },
        "created_at": item["created_at"],
        "updated_at": item["updated_at"],
    }
    if item.get("error_detail"):
        result["error_detail"] = item["error_detail"]
    return result


def get_job_result(job_id: str) -> dict[str, Any] | None:
    """仅已完成任务返回结果；其他状态返回 None。"""
    with closing(open_timeline_database()) as connection:
        row = _job_row(connection, job_id)
    if row["status"] != "completed":
        return None
    result = json.loads(row["result_json"] or "{}")
    return {"job_id": job_id, "status": "completed", **result}


def _clock(zone: ZoneInfo, started: datetime, offset: float) -> str:
    moment = started + timedelta(seconds=float(offset))
    return moment.astimezone(zone).strftime("%H:%M:%S")


def _present_item(
    item: dict[str, Any], kind_by_id: dict[str, str],
    zone: ZoneInfo, started: datetime,
) -> dict[str, Any]:
    summary = item.get("confidence_summary") or {}
    counts = [summary.get(level, 0) for level in CONFIDENCE_ORDER]
    best = max(range(len(CONFIDENCE_ORDER)), key=lambda index: (counts[index], -index))
    return {
        "event_id": item["event_id"],
        "behavior_id": item["behavior_id"],
        "record_type": item["record_type"],
        "start": _clock(zone, started, item["start_offset"]),
        "end": _clock(zone, started, item["end_offset"]),
        "start_offset": item["start_offset"],
        "end_offset": item["end_offset"],
        "activity": item.get("activity", ""),
        "kind": kind_by_id.get(item["behavior_id"], ""),
        "confidence": CONFIDENCE_ORDER[best],
        "evidence": item.get("evidence_summary", ""),
        "coverage_seconds": item["coverage_seconds"],
        "effective_seconds": item["effective_seconds"],
        "source_window_ids": item["source_window_ids"],
    }


_EVIDENCE_FIELDS = ("id", "event_id", "behavior_id", "window_id", "frame_index", "captured_offset", "captured_at", "time_precision")


def _present_evidence(rows: list[dict[str, Any]] | None) -> list[dict[str, Any]]:
    return [
        {key: row[key] for key in _EVIDENCE_FIELDS if key in row}
        for row in rows or []
    ]


def build_unknown_summary(session: dict[str, Any]) -> list[dict[str, Any]]:
    """把逐行为未知观察合并为按窗口的未知区间（spec 4.5 窗口形）。

    同一窗口对多个行为重复的 unknown 条目只保留一条，
    behavior_ids 汇总涉及的行为，error_detail 合并去重。
    """
    merged: dict[tuple, dict[str, Any]] = {}
    for item in session.get("unknown_intervals") or []:
        key = (item["window_id"], item["start_offset"], item["end_offset"])
        entry = merged.get(key)
        if entry is None:
            entry = {
                "session_id": item.get("session_id"),
                "window_id": item["window_id"],
                "start_offset": item["start_offset"],
                "end_offset": item["end_offset"],
                "start_at": item.get("start_at"),
                "end_at": item.get("end_at"),
                "error_type": item.get("error_type") or "analysis_error",
                "error_detail": item.get("error_detail") or "",
                "behavior_ids": [],
            }
            merged[key] = entry
        behavior_id = item.get("behavior_id")
        if behavior_id and behavior_id not in entry["behavior_ids"]:
            entry["behavior_ids"].append(behavior_id)
        detail = item.get("error_detail") or ""
        if detail and detail not in entry["error_detail"]:
            entry["error_detail"] = (
                f"{entry['error_detail']}；{detail}" if entry["error_detail"] else detail
            )
    # 全天摘要与普通逐行为时间线不同：分析成功但整窗没有任何可用命中时，
    # 也要展示“未识别”，不能让该时间在结果中无声消失。
    for observation in session.get("observations") or []:
        if observation.get("status") != "success":
            continue
        assessments = observation.get("assessments") or {}
        if any(
            isinstance(assessment, dict) and assessment.get("found") is True
            for assessment in assessments.values()
        ):
            continue
        key = (
            observation["window_id"], observation["start_offset"],
            observation["end_offset"],
        )
        if key in merged:
            continue
        merged[key] = {
            "session_id": session.get("id"),
            "window_id": observation["window_id"],
            "start_offset": observation["start_offset"],
            "end_offset": observation["end_offset"],
            "start_at": observation.get("start_at"),
            "end_at": observation.get("end_at"),
            "error_type": "unrecognized",
            "error_detail": "分析成功，但未识别到已定义或开放式活动",
            "behavior_ids": list(assessments),
        }
    zone = ZoneInfo(session["timezone"])
    started = datetime.fromisoformat(session["started_at"])
    if started.tzinfo is None:
        started = started.replace(tzinfo=dt_timezone.utc)
    return [
        {
            **item,
            "start": _clock(zone, started, item["start_offset"]),
            "end": _clock(zone, started, item["end_offset"]),
        }
        for item in sorted(
            merged.values(), key=lambda item: (item["start_offset"], item["window_id"])
        )
    ]


def build_activity_summary(session: dict[str, Any], *, final: bool) -> dict[str, Any]:
    """把会话重建为展示用 activities/pending_candidates/evidence（spec 的时钟时间文本）。

    evidence 只保留安全字段，不返回 storage_path 等服务端存储信息。
    """
    items = rebuild_session_items(session["observations"], session["behaviors"], final=final)
    activities, pending = partition_confirmed_candidates(items)
    kind_by_id = {item["id"]: item["kind"] for item in session["behaviors"]}
    zone = ZoneInfo(session["timezone"])
    started = datetime.fromisoformat(session["started_at"])
    if started.tzinfo is None:
        started = started.replace(tzinfo=dt_timezone.utc)
    return {
        "activities": [_present_item(item, kind_by_id, zone, started) for item in activities],
        "pending_candidates": [_present_item(item, kind_by_id, zone, started) for item in pending],
        "evidence": _present_evidence(session.get("evidence")),
    }


def build_camera_session_result(session: dict[str, Any], *, final: bool) -> dict[str, Any]:
    """实时 daily 会话的统一响应，包含活动、未知区间和下一窗口建议。"""
    segment, fps = suggest_next_window(
        session.get("observations", []), session.get("behaviors", []),
        session["segment_seconds"], session["fps"],
    )
    return {
        **session,
        "session_id": session["id"],
        **build_activity_summary(session, final=final),
        "unknown_intervals": build_unknown_summary(session),
        "next_window": {"segment_seconds": float(segment), "fps": float(fps)},
    }


def request_hash(window_frames: list[dict[str, Any]]) -> str:
    """按帧内容散列窗口请求，保证分段幂等（公开名，供 RTSP 运行器复用）。"""
    digest = hashlib.sha256()
    for frame in window_frames:
        digest.update(Path(frame["path"]).read_bytes())
    return digest.hexdigest()


# 旧名别名，保持既有调用方兼容。
_request_hash = request_hash


def _sample_window_frames(
    frames: list[dict[str, Any]], fps: float, segment: float,
) -> list[dict[str, Any]]:
    """按建议 fps 从整个窗口均匀抽取送检帧，数量不超过 segment × fps。"""
    target = max(1, math.ceil(segment * fps))
    if len(frames) <= target:
        return list(frames)
    step = len(frames) / target
    return [frames[min(len(frames) - 1, int(index * step))] for index in range(target)]


def _write_progress(job_id: str, progress: dict[str, Any]) -> None:
    with closing(open_timeline_database()) as connection, connection:
        connection.execute(
            "UPDATE daily_detection_jobs SET progress_json = ?, updated_at = ? WHERE job_id = ?",
            (json.dumps(progress, ensure_ascii=False), _now(), job_id),
        )


def _start_heartbeat_keeper(session_id: str, state: dict[str, float]) -> tuple[threading.Event, threading.Thread]:
    """旧名保留：委托 timeline_service.start_heartbeat_keeper（公共心跳线程）。

    state 键为 last_allocated_end / captured_count，由调用方持续更新；
    抽帧和模型调用可能远超 30 秒心跳宽限，后台线程持续刷新会话心跳。
    """
    return start_heartbeat_keeper(session_id, state)


def _interrupt_job_session(connection, session_id: str, timestamp: str) -> None:
    """在任务失败事务内收尾关联会话，不影响其他摄像头会话。"""
    connection.execute(
        """UPDATE detection_sessions
           SET status = 'interrupted',
               ended_at = COALESCE(ended_at, last_heartbeat_at, started_at),
               updated_at = ?
           WHERE id = ? AND status IN ('running', 'stopping')""",
        (timestamp, session_id),
    )


def run_daily_job(job_id: str) -> dict[str, Any] | None:
    """执行离线任务；失败写入 error_detail，不向外抛出业务异常。"""
    with closing(open_timeline_database()) as connection, connection:
        row = _job_row(connection, job_id)
        claimed = connection.execute(
            """UPDATE daily_detection_jobs SET status = 'running', updated_at = ?
               WHERE job_id = ? AND status = 'queued'""",
            (_now(), job_id),
        )
        if claimed.rowcount != 1:
            raise JobConflictError("任务已启动或已结束")
        session_id = row["session_id"]
        progress = json.loads(row["progress_json"] or "{}")
    video_path = progress.get("video_path", "")
    label = progress.get("session_label", "")

    try:
        session = get_session(session_id)
        base_segment = session["segment_seconds"]
        base_fps = session["fps"]
        workers = session["workers"]
        state = {"last_allocated_end": 0.0, "captured_count": 0.0}
        stop_event, keeper = _start_heartbeat_keeper(session_id, state)
        try:
            with tempfile.TemporaryDirectory() as tmp_dir:
                frames = extract_frames(video_path, base_fps, tmp_dir)
                if not frames:
                    raise VideoProcessingError("未能从视频中抽取任何帧，没有可分析的画面内容")
                frame_dicts = [
                    {
                        "index": index, "path": path, "offset": offset,
                        "time_precision": "estimated",
                    }
                    for index, (offset, path) in enumerate(frames)
                ]
                progress.update({"processed": 0, "total": 0})
                _write_progress(job_id, progress)
                last_end = 0.0
                with ThreadPoolExecutor(max_workers=workers) as executor:
                    segment = base_segment
                    fps = base_fps
                    cursor = 0.0
                    next_frame = 0
                    window_index = 0
                    while next_frame < len(frame_dicts):
                        # 一轮规划 workers 个同规格窗口并行分析；
                        # 下一轮采纳最近窗口返回的 next_window（spec 4.3 自适应采样）。
                        round_plan = []
                        for _ in range(workers):
                            if next_frame >= len(frame_dicts):
                                break
                            end = cursor + segment
                            stop = next_frame
                            while (
                                stop < len(frame_dicts)
                                and frame_dicts[stop]["offset"] < end
                            ):
                                stop += 1
                            if stop > next_frame:
                                round_plan.append((cursor, end, frame_dicts[next_frame:stop]))
                                next_frame = stop
                            cursor = end
                        if not round_plan:
                            break
                        futures = {}
                        for start, end, chunk in round_plan:
                            window_frames = _sample_window_frames(chunk, fps, end - start)
                            window_hash = request_hash(window_frames)
                            window_id = f"window-{window_index:09d}"
                            window_index += 1
                            state["last_allocated_end"] = float(end)
                            state["captured_count"] += len(window_frames)
                            last_end = end
                            futures[executor.submit(
                                record_segment,
                                session_id, window_id, start, end, window_frames, window_hash,
                            )] = window_id
                        progress["total"] += len(round_plan)
                        _write_progress(job_id, progress)
                        round_failed = False
                        round_snapshots = []
                        for future in as_completed(futures):
                            try:
                                round_snapshots.append(future.result())
                            except Exception:
                                # 单窗口失败由收尾的 missing 补齐，不中断整段任务；
                                # 但该窗口没有观察记录，必须计入本轮错误强制恢复基础参数。
                                round_failed = True
                            progress["processed"] += 1
                            _write_progress(job_id, progress)
                        # record_segment 的返回就是提交后的会话快照；合并本轮各并发
                        # 快照即可覆盖全部窗口观察，无需每轮整会话重载造成长会话 O(n²)。
                        observations_by_window: dict[Any, dict[str, Any]] = {}
                        behaviors: list[dict[str, Any]] = []
                        for snapshot in round_snapshots:
                            if snapshot.get("behaviors"):
                                behaviors = snapshot["behaviors"]
                            for item in snapshot.get("observations", []):
                                observations_by_window.setdefault(
                                    item.get("window_id"), item
                                )
                        observations = list(observations_by_window.values())
                        round_window_ids = set(futures.values())
                        round_observations = [
                            item for item in observations
                            if item.get("window_id") in round_window_ids
                        ]
                        if round_failed or any(
                            requires_short_window(item, behaviors)
                            for item in round_observations
                        ):
                            segment, fps = base_segment, base_fps
                        else:
                            segment, fps = suggest_next_window(
                                observations, behaviors, base_segment, base_fps,
                            )
            stop_session(session_id, last_end, last_end)
            finish_session(session_id)
        finally:
            stop_event.set()
            keeper.join(timeout=5)

        session = get_session(session_id)
        summary = build_activity_summary(session, final=True)
        result_json = {
            "session_id": session_id,
            "session_label": label,
            "timezone": session["timezone"],
            **summary,
            "unknown_intervals": build_unknown_summary(session),
        }
        timestamp = _now()
        with closing(open_timeline_database()) as connection, connection:
            connection.execute(
                """UPDATE daily_detection_jobs SET status = 'completed',
                   result_json = ?, updated_at = ? WHERE job_id = ?""",
                (json.dumps(result_json, ensure_ascii=False), timestamp, job_id),
            )
        return get_job_result(job_id)
    except Exception as error:
        detail = f"检测任务失败：{error}\n{traceback.format_exc()[-2000:]}"
        with closing(open_timeline_database()) as connection, connection:
            timestamp = _now()
            # 终态保护：completed/failed 不能被覆盖，例如完成写入后的
            # 结果读取瞬时失败不得把任务翻回 failed 而丢失整段结果。
            updated = connection.execute(
                """UPDATE daily_detection_jobs SET status = 'failed',
                   error_detail = ?, updated_at = ?
                   WHERE job_id = ? AND status NOT IN ('completed', 'failed')""",
                (detail, timestamp, job_id),
            )
            if updated.rowcount:
                _interrupt_job_session(connection, session_id, timestamp)
        return None
    finally:
        if video_path:
            try:
                os.unlink(video_path)
            except OSError:
                pass


def fail_orphaned_jobs() -> int:
    """服务启动时调用：遗留的 queued/running 任务标记为失败并清理视频文件。"""
    timestamp = _now()
    with closing(open_timeline_database()) as connection, connection:
        rows = connection.execute(
            "SELECT job_id, session_id, progress_json FROM daily_detection_jobs WHERE status IN ('queued', 'running')"
        ).fetchall()
        for row in rows:
            connection.execute(
                """UPDATE daily_detection_jobs SET status = 'failed',
                   error_detail = '服务重启导致任务中断', updated_at = ? WHERE job_id = ?""",
                (timestamp, row["job_id"]),
            )
            _interrupt_job_session(connection, row["session_id"], timestamp)
            progress = json.loads(row["progress_json"] or "{}")
            video_path = progress.get("video_path")
            if video_path:
                try:
                    os.unlink(video_path)
                except OSError:
                    pass
    return len(rows)
