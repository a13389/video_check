"""时间线会话、幂等分段、心跳和事件同步服务。"""

import json
import math
import sqlite3
import threading
import uuid
from contextlib import closing
from datetime import datetime, timedelta, timezone as dt_timezone
from typing import Any
from zoneinfo import ZoneInfo

from .behavior_store import load_behavior_snapshots
from .config import (
    MAX_BEHAVIORS_PER_SESSION,
    SESSION_STALE_SECONDS,
    STOPPING_STALE_SECONDS,
    resolve_online_provider,
)
from .daily_windowing import suggest_next_window
from .evidence_store import (
    cleanup_orphan_files,
    evidence_usage,
    persist_candidate_frame,
    process_deletion_queue,
    queue_file_deletion,
    select_candidate_frame,
    sync_event_evidence,
)
from .multi_analysis import analyze_multi_segment
from .timeline_events import (
    build_daily_summary,
    build_unknown_intervals,
    local_day_bounds,
    rebuild_session_items,
)
from .timeline_store import open_timeline_database


class SessionError(ValueError):
    pass


# 心跳线程的发送间隔；抽帧和模型调用可能远超心跳宽限，后台线程持续刷新。
HEARTBEAT_INTERVAL_SECONDS = 10


class SessionNotFoundError(SessionError):
    pass


class SessionConflictError(SessionError):
    pass


class SessionValidationError(SessionError):
    pass


def _utcnow() -> datetime:
    return datetime.now(dt_timezone.utc)


def _as_datetime(value: datetime | None) -> datetime:
    current = value or _utcnow()
    if current.tzinfo is None:
        return current.replace(tzinfo=dt_timezone.utc)
    return current.astimezone(dt_timezone.utc)


def _parse_time(value: str) -> datetime:
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


def _iso(value: datetime | None) -> str:
    return _as_datetime(value).isoformat()


def _finite_nonnegative(value: float, field: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or value < 0:
        raise SessionValidationError(f"{field} 必须是大于等于 0 的有限数值")
    return float(value)


def _session_row(connection: sqlite3.Connection, session_id: str) -> sqlite3.Row:
    row = connection.execute(
        "SELECT * FROM detection_sessions WHERE id = ?", (session_id,)
    ).fetchone()
    if not row:
        raise SessionNotFoundError("检测会话不存在")
    return row


def reconcile_interrupted_sessions(
    now: datetime | None = None, *,
    interrupt_rtsp_without_runner: bool = False,
    active_rtsp_session_ids: set[str] | None = None,
    force_rtsp_session_ids: set[str] | None = None,
) -> int:
    """按心跳宽限标记中断；启动恢复可立即中断无 runner 的 RTSP 会话。

    进程启动时 RTSP runner 不可能跨重启存活，因此其 running/stopping 行不受
    30/400 秒等待限制。调用方传入本进程仍注册的 runner ID，避免 TestClient 等
    同进程启动维护误伤活动采集；启动失败可只强制中断刚创建的指定会话。
    """
    current = _as_datetime(now)
    active_rtsp = active_rtsp_session_ids or set()
    forced_rtsp = force_rtsp_session_ids or set()
    interrupted = 0
    with closing(open_timeline_database()) as connection, connection:
        rows = connection.execute(
            "SELECT * FROM detection_sessions WHERE status IN ('running', 'stopping')"
        ).fetchall()
        for row in rows:
            is_rtsp = row["source"] in ("rtsp_camera", "daily_rtsp_camera")
            recover_missing_runner = (
                is_rtsp and interrupt_rtsp_without_runner
                and row["id"] not in active_rtsp
            )
            force_recover = is_rtsp and row["id"] in forced_rtsp
            heartbeat = _parse_time(row["last_heartbeat_at"] or row["started_at"])
            limit = SESSION_STALE_SECONDS if row["status"] == "running" else STOPPING_STALE_SECONDS
            if not recover_missing_runner and not force_recover and (current - heartbeat).total_seconds() <= limit:
                continue
            ended_at = row["last_heartbeat_at"] or row["started_at"]
            connection.execute(
                "UPDATE detection_sessions SET status = 'interrupted', ended_at = ?, updated_at = ? WHERE id = ?",
                (ended_at, current.isoformat(), row["id"]),
            )
            interrupted += 1
    return interrupted


def create_session(
    behavior_ids: list[str], segment: float, fps: float, workers: int,
    timezone: str, *, now: datetime | None = None,
    started_at: datetime | None = None,
    source: str = "browser_camera",
) -> dict[str, Any]:
    """保存有序行为快照和服务端起始时间。

    摄像头会话沿用“新会话替代旧运行会话”：browser_camera、rtsp_camera 和
    daily_rtsp_camera 各自只替代同 source 的 running/stopping 会话（ended_at
    取 last_heartbeat_at 回退 started_at）；离线任务会话（source='daily_job'）
    不参与替代，既不被新会话中断，也不中断其他会话。
    started_at 允许离线检测覆盖会话起始时间（如录制开始时间），
    创建/心跳时间戳仍使用服务端当前时间。
    """
    current = _as_datetime(now)
    if not 1 <= len(behavior_ids) <= MAX_BEHAVIORS_PER_SESSION or len(set(behavior_ids)) != len(behavior_ids):
        raise SessionValidationError(f"每次检测需选择 1～{MAX_BEHAVIORS_PER_SESSION} 个不重复行为")
    if not isinstance(segment, (int, float)) or isinstance(segment, bool) or not math.isfinite(segment) or segment <= 0:
        raise SessionValidationError("segment 必须大于 0")
    if not isinstance(fps, (int, float)) or isinstance(fps, bool) or not math.isfinite(fps) or fps <= 0:
        raise SessionValidationError("fps 必须大于 0")
    if isinstance(workers, bool) or not isinstance(workers, int) or workers < 1:
        raise SessionValidationError("workers 必须大于等于 1")
    try:
        ZoneInfo(timezone)
    except Exception as error:
        raise SessionValidationError("时区名称无效") from error
    behaviors = load_behavior_snapshots(behavior_ids)
    if any(not item["enabled"] for item in behaviors):
        raise SessionValidationError("停用行为不能用于新会话")
    provider, provider_cfg, _api_key = resolve_online_provider()
    maybe_run_maintenance(current)
    reconcile_interrupted_sessions(current)
    session_id = str(uuid.uuid4())
    timestamp = current.isoformat()
    session_start = _as_datetime(started_at).isoformat() if started_at is not None else timestamp
    with closing(open_timeline_database()) as connection, connection:
        if source in ("browser_camera", "rtsp_camera", "daily_rtsp_camera"):
            connection.execute(
                """UPDATE detection_sessions SET status = 'interrupted',
                   ended_at = COALESCE(last_heartbeat_at, started_at), updated_at = ?
                   WHERE status IN ('running', 'stopping') AND source = ?""",
                (timestamp, source),
            )
        connection.execute(
            """
            INSERT INTO detection_sessions (
                id, source, started_at, timezone, segment_seconds, fps, workers,
                status, last_heartbeat_at, provider, model, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, 'running', ?, ?, ?, ?, ?)
            """,
            (session_id, source, session_start, timezone, segment, fps, workers, timestamp,
             provider, provider_cfg["model"], timestamp, timestamp),
        )
        for position, behavior in enumerate(behaviors):
            connection.execute(
                """INSERT INTO session_behaviors (
                    session_id, behavior_id, behavior_version, position, snapshot_json
                ) VALUES (?, ?, ?, ?, ?)""",
                (session_id, behavior["id"], behavior["version"], position,
                 json.dumps(behavior, ensure_ascii=False)),
            )
    return get_session(session_id)


def _deletion_result(**counts: int) -> dict[str, int]:
    result = dict(counts)
    result.update(process_deletion_queue())
    result["pending_file_deletions"] = result["pending"]
    return result


def delete_event(event_id: str) -> dict[str, int]:
    """仅删除已结束或中断会话的正式事件或待确认项及其专属截图。"""
    with closing(open_timeline_database()) as connection, connection:
        connection.execute("BEGIN IMMEDIATE")
        row = connection.execute(
            """SELECT be.event_id, ds.status FROM behavior_events be
               JOIN detection_sessions ds ON ds.id = be.session_id
               WHERE be.event_id = ?""",
            (event_id,),
        ).fetchone()
        if not row:
            raise SessionNotFoundError("事件不存在")
        if row["status"] in {"running", "stopping"}:
            raise SessionConflictError("活动会话结束后才能删除事件")
        paths = connection.execute(
            "SELECT storage_path FROM evidence_frames WHERE event_id = ?", (event_id,)
        ).fetchall()
        for item in paths:
            connection.execute(
                "INSERT OR IGNORE INTO pending_file_deletions (path, created_at) VALUES (?, ?)",
                (item["storage_path"], _iso(None)),
            )
        connection.execute("DELETE FROM evidence_frames WHERE event_id = ?", (event_id,))
        connection.execute("DELETE FROM behavior_events WHERE event_id = ?", (event_id,))
    return _deletion_result(deleted_events=1)


def _delete_session_ids(session_ids: list[str]) -> dict[str, int]:
    if not session_ids:
        return _deletion_result(deleted_sessions=0)
    placeholders = ",".join("?" for _ in session_ids)
    with closing(open_timeline_database()) as connection, connection:
        existing = [row["id"] for row in connection.execute(
            f"SELECT id FROM detection_sessions WHERE id IN ({placeholders})", session_ids
        )]
        for session_id in existing:
            _session_row(connection, session_id)
        paths = connection.execute(
            f"SELECT storage_path FROM evidence_frames WHERE session_id IN ({placeholders})",
            session_ids,
        ).fetchall()
        for item in paths:
            connection.execute(
                "INSERT OR IGNORE INTO pending_file_deletions (path, created_at) VALUES (?, ?)",
                (item["storage_path"], _iso(None)),
            )
        connection.execute(f"DELETE FROM detection_sessions WHERE id IN ({placeholders})", session_ids)
    return _deletion_result(deleted_sessions=len(existing))


def delete_session(session_id: str) -> dict[str, int]:
    return _delete_session_ids([session_id])


def delete_all_sessions(confirm: str) -> dict[str, int]:
    if confirm != "delete_all":
        raise SessionValidationError("清空全部记录必须明确确认 delete_all")
    with closing(open_timeline_database()) as connection:
        ids = [row["id"] for row in connection.execute("SELECT id FROM detection_sessions")]
    return _delete_session_ids(ids)


def get_preferences() -> dict[str, int]:
    with closing(open_timeline_database()) as connection:
        rows = dict(connection.execute(
            "SELECT key, value FROM app_state WHERE key IN ('retention_days', 'evidence_limit_gib')"
        ))
    return {
        "retention_days": int(rows.get("retention_days", 30)),
        "evidence_limit_gib": int(rows.get("evidence_limit_gib", 2)),
        **evidence_usage(),
    }


def update_preferences(retention_days: int, evidence_limit_gib: int) -> dict[str, int]:
    if retention_days not in {7, 30, 90}:
        raise SessionValidationError("保留期只能是 7、30 或 90 天")
    if isinstance(evidence_limit_gib, bool) or not isinstance(evidence_limit_gib, int) or evidence_limit_gib < 1:
        raise SessionValidationError("证据上限必须是正整数 GiB")
    with closing(open_timeline_database()) as connection, connection:
        connection.executemany(
            """INSERT INTO app_state (key, value) VALUES (?, ?)
               ON CONFLICT(key) DO UPDATE SET value = excluded.value""",
            [("retention_days", str(retention_days)), ("evidence_limit_gib", str(evidence_limit_gib))],
        )
    return get_preferences()


def run_retention_cleanup(now: datetime | None = None) -> dict[str, int]:
    current = _as_datetime(now)
    days = get_preferences()["retention_days"]
    cutoff = current - timedelta(days=days)
    with closing(open_timeline_database()) as connection:
        ids = [
            row["id"] for row in connection.execute(
                "SELECT id, started_at, ended_at, status FROM detection_sessions"
            )
            if row["status"] in {"completed", "interrupted"}
            and _parse_time(row["ended_at"] or row["started_at"]) < cutoff
        ]
    result = _delete_session_ids(ids) if ids else {"deleted_sessions": 0}
    result["pending_file_deletions"] = process_deletion_queue()["pending"]
    return result


def run_maintenance(now: datetime | None = None) -> dict[str, int]:
    """启动和每小时维护共用：保留期、删除队列、24 小时孤儿文件。"""
    current = _as_datetime(now)
    result = run_retention_cleanup(current)
    result["orphan_files_removed"] = cleanup_orphan_files(current)["removed"]
    result["pending_file_deletions"] = process_deletion_queue()["pending"]
    return result


def maybe_run_maintenance(now: datetime | None = None) -> None:
    current = _as_datetime(now)
    with closing(open_timeline_database()) as connection, connection:
        row = connection.execute(
            "SELECT value FROM app_state WHERE key = 'last_maintenance_at'"
        ).fetchone()
        if row and current - _parse_time(row["value"]) < timedelta(hours=1):
            return
        connection.execute(
            """INSERT INTO app_state (key, value) VALUES ('last_maintenance_at', ?)
               ON CONFLICT(key) DO UPDATE SET value = excluded.value""",
            (current.isoformat(),),
        )
    run_maintenance(current)


def daily_summary(date: str, timezone: str) -> dict[str, Any]:
    day_start, day_end = local_day_bounds(date, timezone)
    with closing(open_timeline_database()) as connection:
        rows = connection.execute(
            """SELECT id FROM detection_sessions
               WHERE started_at < ?
                 AND COALESCE(ended_at, last_heartbeat_at, started_at) >= ?
               ORDER BY started_at""",
            (day_end.isoformat(), day_start.isoformat()),
        ).fetchall()
    sessions = [get_session(row["id"]) for row in rows]
    observations = [item for session in sessions for item in session["observations"]]
    events = [item for session in sessions for item in session["events"]]
    return build_daily_summary(sessions, observations, events, date, timezone)


def list_sessions(
    *, date: str | None = None, page: int = 1, page_size: int = 20,
    timezone: str = "Asia/Shanghai", source: str | None = None,
) -> dict[str, Any]:
    """历史列表轻量查询，详情仍由 get_session 提供；source 非空时精确过滤来源列。"""
    if page < 1 or not 1 <= page_size <= 100:
        raise SessionValidationError("分页参数无效")
    with closing(open_timeline_database()) as connection:
        if source is None:
            rows = connection.execute(
                "SELECT id FROM detection_sessions ORDER BY started_at DESC"
            ).fetchall()
        else:
            rows = connection.execute(
                "SELECT id FROM detection_sessions WHERE source = ? ORDER BY started_at DESC",
                (source,),
            ).fetchall()
    sessions = [get_session(row["id"]) for row in rows]
    if date:
        try:
            local_date = datetime.strptime(date, "%Y-%m-%d").date()
            zone = ZoneInfo(timezone)
        except (ValueError, KeyError) as error:
            raise SessionValidationError("历史日期或查询时区无效") from error
        sessions = [
            item for item in sessions
            if _parse_time(item["started_at"]).astimezone(zone).date() == local_date
        ]
    total = len(sessions)
    start = (page - 1) * page_size
    return {"total": total, "page": page, "page_size": page_size, "items": sessions[start:start + page_size]}


def get_session(session_id: str) -> dict[str, Any]:
    with closing(open_timeline_database()) as connection:
        session = dict(_session_row(connection, session_id))
        behavior_rows = connection.execute(
            "SELECT snapshot_json FROM session_behaviors WHERE session_id = ? ORDER BY position",
            (session_id,),
        ).fetchall()
        observation_rows = connection.execute(
            "SELECT * FROM segment_observations WHERE session_id = ? ORDER BY start_offset, window_id",
            (session_id,),
        ).fetchall()
        event_rows = connection.execute(
            "SELECT * FROM behavior_events WHERE session_id = ? ORDER BY behavior_id, start_offset, event_id",
            (session_id,),
        ).fetchall()
        evidence_rows = connection.execute(
            "SELECT * FROM evidence_frames WHERE session_id = ? ORDER BY captured_offset, frame_index",
            (session_id,),
        ).fetchall()
    session["behaviors"] = [json.loads(row["snapshot_json"]) for row in behavior_rows]
    observations = []
    for row in observation_rows:
        item = dict(row)
        item["assessments"] = json.loads(item.pop("assessments_json"))
        item["evidence_errors"] = json.loads(item.pop("evidence_errors_json"))
        observations.append(item)
    events = []
    for row in event_rows:
        item = dict(row)
        item["confidence_summary"] = json.loads(item.pop("confidence_summary_json"))
        item["source_window_ids"] = json.loads(item.pop("source_window_ids_json"))
        item["has_unknown_gap"] = bool(item["has_unknown_gap"])
        events.append(item)
    session["observations"] = observations
    session["events"] = events
    session["evidence"] = [dict(row) for row in evidence_rows]
    session["unknown_intervals"] = [
        unknown
        for behavior in session["behaviors"]
        for unknown in build_unknown_intervals(observations, behavior["id"])
    ]
    if session["source"] in ("rtsp_camera", "daily_rtsp_camera"):
        # 懒导入避免与 rtsp_capture 的服务层依赖形成模块环。
        from .rtsp_capture import get_rtsp_status

        session["rtsp_status"] = get_rtsp_status(session_id)
    return session


def get_session_fps(session_id: str) -> float:
    """只读 fps 标量；为偏移换算整会话重解析会让每个上传窗口 O(n) 退化。"""
    with closing(open_timeline_database()) as connection:
        session = _session_row(connection, session_id)
    return float(session["fps"])


def _load_snapshots(connection: sqlite3.Connection, session_id: str) -> list[dict[str, Any]]:
    return [
        json.loads(row["snapshot_json"])
        for row in connection.execute(
            "SELECT snapshot_json FROM session_behaviors WHERE session_id = ? ORDER BY position",
            (session_id,),
        )
    ]


def _load_observations(connection: sqlite3.Connection, session_id: str) -> list[dict[str, Any]]:
    result = []
    for row in connection.execute(
        "SELECT * FROM segment_observations WHERE session_id = ? ORDER BY start_offset",
        (session_id,),
    ):
        item = dict(row)
        item["assessments"] = json.loads(item["assessments_json"])
        result.append(item)
    return result


def _replace_events(
    connection: sqlite3.Connection, session: sqlite3.Row,
    observations: list[dict[str, Any]], final: bool,
) -> dict[str, list[dict[str, Any]]]:
    snapshots = _load_snapshots(connection, session["id"])
    drafts_by_behavior = {}
    started_at = _parse_time(session["started_at"])
    for behavior in snapshots:
        drafts = rebuild_session_items(observations, [behavior], final)
        drafts_by_behavior[behavior["id"]] = drafts
        current_ids = [item["event_id"] for item in drafts]
        old_rows = connection.execute(
            "SELECT event_id FROM behavior_events WHERE session_id = ? AND behavior_id = ?",
            (session["id"], behavior["id"]),
        ).fetchall()
        for old in old_rows:
            if old["event_id"] not in current_ids:
                connection.execute(
                    "UPDATE evidence_frames SET event_id = NULL WHERE event_id = ?",
                    (old["event_id"],),
                )
                connection.execute(
                    "DELETE FROM behavior_events WHERE event_id = ?", (old["event_id"],)
                )
        for item in drafts:
            connection.execute(
                """
                INSERT INTO behavior_events (
                    event_id, session_id, behavior_id, behavior_version, record_type,
                    start_offset, end_offset, start_at, end_at, coverage_seconds,
                    effective_seconds, evidence_summary, confidence_summary_json,
                    has_unknown_gap, source_window_ids_json, state
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(event_id) DO UPDATE SET
                    record_type=excluded.record_type, end_offset=excluded.end_offset,
                    end_at=excluded.end_at, coverage_seconds=excluded.coverage_seconds,
                    effective_seconds=excluded.effective_seconds,
                    evidence_summary=excluded.evidence_summary,
                    confidence_summary_json=excluded.confidence_summary_json,
                    has_unknown_gap=excluded.has_unknown_gap,
                    source_window_ids_json=excluded.source_window_ids_json,
                    state=excluded.state
                """,
                (
                    item["event_id"], session["id"], behavior["id"], behavior["version"],
                    item["record_type"], item["start_offset"], item["end_offset"],
                    (started_at + timedelta(seconds=item["start_offset"])).isoformat(),
                    (started_at + timedelta(seconds=item["end_offset"])).isoformat(),
                    item["coverage_seconds"], item["effective_seconds"],
                    item["evidence_summary"], json.dumps(item["confidence_summary"]),
                    int(item["has_unknown_gap"]), json.dumps(item["source_window_ids"]),
                    item["state"],
                ),
            )
    return drafts_by_behavior


def _check_writable(session: sqlite3.Row) -> None:
    if session["status"] not in {"running", "stopping"}:
        raise SessionConflictError("已结束或中断的会话不能写入")


def _claim_segment(
    connection: sqlite3.Connection, session_id: str, window_id: str,
    request_hash: str, created_at: str,
) -> str | None:
    """在调用方持有的写事务中预留窗口；返回 None 表示同内容已完成。"""
    existing = connection.execute(
        "SELECT request_hash FROM segment_observations WHERE session_id = ? AND window_id = ?",
        (session_id, window_id),
    ).fetchone()
    if existing:
        if existing["request_hash"] != request_hash:
            raise SessionConflictError("相同 window_id 的分段内容不一致")
        return None
    claim = connection.execute(
        "SELECT request_hash FROM segment_request_claims WHERE session_id = ? AND window_id = ?",
        (session_id, window_id),
    ).fetchone()
    if claim:
        if claim["request_hash"] != request_hash:
            raise SessionConflictError("相同 window_id 的分段内容不一致")
        raise SessionConflictError("窗口正在处理中")
    claim_id = str(uuid.uuid4())
    connection.execute(
        """INSERT INTO segment_request_claims (
            session_id, window_id, request_hash, claim_id, created_at
        ) VALUES (?, ?, ?, ?, ?)""",
        (session_id, window_id, request_hash, claim_id, created_at),
    )
    return claim_id


def _release_segment_claim(session_id: str, window_id: str, claim_id: str) -> None:
    """只释放本次请求持有的预留，不影响其他请求的新预留。"""
    with closing(open_timeline_database()) as connection, connection:
        connection.execute(
            """DELETE FROM segment_request_claims
               WHERE session_id = ? AND window_id = ? AND claim_id = ?""",
            (session_id, window_id, claim_id),
        )


def _compensate_new_evidence(records: list[dict[str, Any]]) -> None:
    """最终事务回滚后，把本次已写文件放入持久删除流程。"""
    for record in records:
        try:
            queue_file_deletion(record["storage_path"])
        except Exception:
            # 保留原始数据库异常；未能入队的文件仍由孤儿清理兜底。
            continue
    try:
        process_deletion_queue()
    except Exception:
        pass


def _session_with_next_window(session_id: str) -> dict[str, Any]:
    """get_session 结果附带下一个窗口建议，不写入数据库。"""
    session = get_session(session_id)
    segment, fps = suggest_next_window(
        session.get("observations", []), session.get("behaviors", []),
        session["segment_seconds"], session["fps"],
    )
    session["next_window"] = {"segment_seconds": segment, "fps": fps}
    return session


def record_segment(
    session_id: str, window_id: str, start: float, end: float,
    frames: list[dict[str, Any]], request_hash: str, *, now: datetime | None = None,
) -> dict[str, Any]:
    """幂等分析一个窗口；唯一预留防止重复模型调用和无主证据。"""
    current = _as_datetime(now)
    start = _finite_nonnegative(start, "start")
    end = _finite_nonnegative(end, "end")
    if end <= start or not window_id.strip():
        raise SessionValidationError("窗口必须满足 start < end 且具有 window_id")
    reconcile_interrupted_sessions(current)
    with closing(open_timeline_database()) as connection:
        connection.execute("BEGIN IMMEDIATE")
        with connection:
            session = _session_row(connection, session_id)
            existing = connection.execute(
                "SELECT request_hash FROM segment_observations WHERE session_id = ? AND window_id = ?",
                (session_id, window_id),
            ).fetchone()
            if existing:
                if existing["request_hash"] != request_hash:
                    raise SessionConflictError("相同 window_id 的分段内容不一致")
                claim_id = None
            else:
                _check_writable(session)
                claim_id = _claim_segment(
                    connection, session_id, window_id, request_hash, current.isoformat()
                )
            behaviors = _load_snapshots(connection, session_id) if claim_id else []
    if claim_id is None:
        return _session_with_next_window(session_id)

    new_evidence = []
    committed = False
    try:
        _provider, provider_cfg, api_key = resolve_online_provider(session["provider"], session["model"])
        analysis = analyze_multi_segment(provider_cfg, api_key, behaviors, start, end, frames)

        timestamp = current.isoformat()
        started_at = _parse_time(session["started_at"])
        evidence_errors = {}
        already_recorded = False
        with closing(open_timeline_database()) as connection:
            connection.execute("BEGIN IMMEDIATE")
            with connection:
                session = _session_row(connection, session_id)
                _check_writable(session)
                owned_claim = connection.execute(
                    """SELECT 1 FROM segment_request_claims
                       WHERE session_id = ? AND window_id = ? AND claim_id = ?""",
                    (session_id, window_id, claim_id),
                ).fetchone()
                if not owned_claim:
                    raise SessionConflictError("窗口预留已失效")
                existing = connection.execute(
                    "SELECT request_hash FROM segment_observations WHERE session_id = ? AND window_id = ?",
                    (session_id, window_id),
                ).fetchone()
                if existing:
                    if existing["request_hash"] != request_hash:
                        raise SessionConflictError("相同 window_id 的分段内容不一致")
                    already_recorded = True
                else:
                    if analysis["status"] == "success":
                        for behavior in behaviors:
                            assessment = analysis["assessments"].get(behavior["id"], {})
                            if not (assessment.get("found") or assessment.get("confidence") == "low"):
                                continue
                            try:
                                selected = select_candidate_frame(frames, analysis["used_frame_indices"])
                                record = persist_candidate_frame(
                                    selected, session_id, window_id, behavior["id"],
                                    connection=connection,
                                )
                                new_evidence.append(record)
                            except Exception as error:
                                evidence_errors[behavior["id"]] = str(error)[:1000]
                    connection.execute(
                        """
                        INSERT INTO segment_observations (
                            session_id, window_id, request_hash, start_offset, end_offset,
                            start_at, end_at, status, assessments_json, error_type, error_detail,
                            evidence_errors_json, created_at, updated_at
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            session_id, window_id, request_hash, start, end,
                            (started_at + timedelta(seconds=start)).isoformat(),
                            (started_at + timedelta(seconds=end)).isoformat(), analysis["status"],
                            json.dumps(analysis["assessments"], ensure_ascii=False),
                            analysis["error_type"], analysis["error_detail"],
                            json.dumps(evidence_errors, ensure_ascii=False), timestamp, timestamp,
                        ),
                    )
                    if analysis["status"] == "success":
                        connection.execute(
                            "UPDATE detection_sessions SET last_success_at = ?, updated_at = ? WHERE id = ?",
                            (timestamp, timestamp, session_id),
                        )
                    observations = _load_observations(connection, session_id)
                    _replace_events(connection, session, observations, final=False)
                connection.execute(
                    """DELETE FROM segment_request_claims
                       WHERE session_id = ? AND window_id = ? AND claim_id = ?""",
                    (session_id, window_id, claim_id),
                )
            committed = True
        if already_recorded:
            return _session_with_next_window(session_id)
    except Exception:
        try:
            if not committed:
                _compensate_new_evidence(new_evidence)
        finally:
            _release_segment_claim(session_id, window_id, claim_id)
        raise

    for behavior in behaviors:
        # 写事务已提交；同步函数在自己的串行事务里读取最新事件，避免旧草稿误删新截图。
        sync_event_evidence(session_id, behavior["id"])
        if behavior["id"] in evidence_errors:
            with closing(open_timeline_database()) as connection, connection:
                rows = connection.execute(
                    "SELECT event_id FROM behavior_events WHERE session_id = ? AND behavior_id = ?",
                    (session_id, behavior["id"]),
                ).fetchall()
                for row in rows:
                    has_evidence = connection.execute(
                        "SELECT 1 FROM evidence_frames WHERE event_id = ? LIMIT 1", (row["event_id"],)
                    ).fetchone()
                    connection.execute(
                        """UPDATE behavior_events SET evidence_status = ?, evidence_error = ?
                           WHERE event_id = ?""",
                        ("partial" if has_evidence else "missing",
                         evidence_errors[behavior["id"]], row["event_id"]),
                    )
    return _session_with_next_window(session_id)


def record_skipped(
    session_id: str, window_id: str, start: float, end: float,
    reason_type: str, reason: str, *, now: datetime | None = None,
) -> dict[str, Any]:
    current = _as_datetime(now)
    reconcile_interrupted_sessions(current)
    with closing(open_timeline_database()) as connection, connection:
        connection.execute("BEGIN IMMEDIATE")
        session = _session_row(connection, session_id)
        _check_writable(session)
        active_claim = connection.execute(
            """SELECT 1 FROM segment_request_claims
               WHERE session_id = ? AND window_id = ?""",
            (session_id, window_id),
        ).fetchone()
        if active_claim:
            raise SessionConflictError("窗口正在处理中")
        existing = connection.execute(
            "SELECT start_offset, end_offset FROM segment_observations WHERE session_id = ? AND window_id = ?",
            (session_id, window_id),
        ).fetchone()
        if existing:
            if (existing["start_offset"], existing["end_offset"]) != (start, end):
                raise SessionConflictError("相同 window_id 的跳过记录不一致")
        else:
            behaviors = _load_snapshots(connection, session_id)
            timestamp = current.isoformat()
            started_at = _parse_time(session["started_at"])
            assessments = {
                behavior["id"]: {"found": False, "confidence": "error", "evidence": reason}
                for behavior in behaviors
            }
            connection.execute(
                """INSERT INTO segment_observations (
                    session_id, window_id, request_hash, start_offset, end_offset,
                    start_at, end_at, status, assessments_json, error_type, error_detail,
                    created_at, updated_at
                ) VALUES (?, ?, NULL, ?, ?, ?, ?, 'skipped', ?, ?, ?, ?, ?)""",
                (
                    session_id, window_id, start, end,
                    (started_at + timedelta(seconds=start)).isoformat(),
                    (started_at + timedelta(seconds=end)).isoformat(),
                    json.dumps(assessments, ensure_ascii=False), reason_type, reason,
                    timestamp, timestamp,
                ),
            )
            observations = _load_observations(connection, session_id)
            _replace_events(connection, session, observations, final=False)
    return get_session(session_id)


def start_heartbeat_keeper(
    session_id: str, state: dict[str, float]
) -> tuple[threading.Event, threading.Thread]:
    """后台心跳线程：每 10s 按 state 当前值发送一次 heartbeat。

    state 由调用方在其他线程持续更新（键 last_allocated_end / captured_count）。
    SessionConflictError（会话已结束或中断）时静默退出线程；其余瞬时错误继续，
    不能终止心跳线程，否则长任务会话将过期。
    """
    stop = threading.Event()

    def loop() -> None:
        while not stop.wait(HEARTBEAT_INTERVAL_SECONDS):
            try:
                heartbeat(
                    session_id, int(state["last_allocated_end"]), int(state["captured_count"])
                )
            except SessionConflictError:
                return
            except Exception:
                continue

    thread = threading.Thread(target=loop, daemon=True)
    thread.start()
    return stop, thread


def heartbeat(
    session_id: str, last_allocated_end: float, captured_count: int,
    *, now: datetime | None = None,
) -> dict[str, Any]:
    current = _as_datetime(now)
    last_allocated_end = _finite_nonnegative(last_allocated_end, "last_allocated_end")
    reconcile_interrupted_sessions(current)
    with closing(open_timeline_database()) as connection, connection:
        session = _session_row(connection, session_id)
        if session["status"] != "running":
            raise SessionConflictError("只有运行中的会话可以更新心跳")
        connection.execute(
            """UPDATE detection_sessions SET last_heartbeat_at = ?,
               last_allocated_end = ?, captured_count = ?, updated_at = ? WHERE id = ?""",
            (current.isoformat(), last_allocated_end, captured_count, current.isoformat(), session_id),
        )
    return get_session(session_id)


def stop_session(
    session_id: str, end_offset: float, last_allocated_end: float,
    *, now: datetime | None = None,
) -> dict[str, Any]:
    current = _as_datetime(now)
    end_offset = _finite_nonnegative(end_offset, "end_offset")
    last_allocated_end = _finite_nonnegative(last_allocated_end, "last_allocated_end")
    reconcile_interrupted_sessions(current)
    with closing(open_timeline_database()) as connection, connection:
        session = _session_row(connection, session_id)
        if session["status"] != "running":
            raise SessionConflictError("只有运行中的会话可以停止")
        ended_at = (_parse_time(session["started_at"]) + timedelta(seconds=end_offset)).isoformat()
        connection.execute(
            """UPDATE detection_sessions SET status = 'stopping', ended_at = ?,
               last_allocated_end = ?, last_heartbeat_at = ?, updated_at = ? WHERE id = ?""",
            (ended_at, last_allocated_end, current.isoformat(), current.isoformat(), session_id),
        )
    return get_session(session_id)


def finish_session(session_id: str, *, now: datetime | None = None) -> dict[str, Any]:
    """浏览器在途请求归零后，仅补齐已分配但未返回的规则窗口。"""
    current = _as_datetime(now)
    reconcile_interrupted_sessions(current)
    with closing(open_timeline_database()) as connection, connection:
        connection.execute("BEGIN IMMEDIATE")
        session = _session_row(connection, session_id)
        if session["status"] != "stopping":
            raise SessionConflictError("只有停止中的会话可以完成")
        active_claim = connection.execute(
            "SELECT 1 FROM segment_request_claims WHERE session_id = ? LIMIT 1",
            (session_id,),
        ).fetchone()
        if active_claim:
            raise SessionConflictError("仍有窗口正在处理中")
        behaviors = _load_snapshots(connection, session_id)
        timestamp = current.isoformat()
        started_at = _parse_time(session["started_at"])
        covered = [
            (row["start_offset"], row["end_offset"])
            for row in connection.execute(
                """SELECT start_offset, end_offset FROM segment_observations
                   WHERE session_id = ? ORDER BY start_offset, end_offset""",
                (session_id,),
            ).fetchall()
        ]
        limit = session["last_allocated_end"]
        gaps: list[tuple[float, float]] = []
        cursor = 0.0
        for cover_start, cover_end in covered:
            if cover_start > limit:
                break
            if cover_start > cursor + 1e-6:
                gaps.append((cursor, min(cover_start, limit)))
            cursor = max(cursor, cover_end)
            if cursor >= limit:
                break
        if cursor < limit - 1e-6:
            gaps.append((cursor, limit))
        segment = session["segment_seconds"]
        missing_windows = []
        for gap_start, gap_end in gaps:
            step_start = gap_start
            while step_start < gap_end - 1e-6:
                step_end = min(step_start + segment, gap_end)
                missing_windows.append((step_start, step_end))
                step_start = step_end
        existing_ids = {
            row["window_id"]
            for row in connection.execute(
                "SELECT window_id FROM segment_observations WHERE session_id = ?",
                (session_id,),
            ).fetchall()
        }
        for gap_index, (start, end) in enumerate(missing_windows):
            if end - start <= 1e-6:
                continue
            window_id = f"missing-{gap_index:09d}"
            suffix = 0
            while window_id in existing_ids:
                suffix += 1
                window_id = f"missing-{gap_index:09d}-{suffix}"
            existing_ids.add(window_id)
            assessments = {
                behavior["id"]: {"found": False, "confidence": "error", "evidence": "窗口未返回结果"}
                for behavior in behaviors
            }
            connection.execute(
                """INSERT INTO segment_observations (
                    session_id, window_id, request_hash, start_offset, end_offset,
                    start_at, end_at, status, assessments_json, error_type, error_detail,
                    created_at, updated_at
                ) VALUES (?, ?, NULL, ?, ?, ?, ?, 'missing', ?, 'not_returned',
                          '窗口已分配但未返回结果', ?, ?)""",
                (
                    session_id, window_id, start, end,
                    (started_at + timedelta(seconds=start)).isoformat(),
                    (started_at + timedelta(seconds=end)).isoformat(),
                    json.dumps(assessments, ensure_ascii=False), timestamp, timestamp,
                ),
            )
        connection.execute(
            "UPDATE detection_sessions SET status = 'completed', updated_at = ? WHERE id = ?",
            (timestamp, session_id),
        )
        observations = _load_observations(connection, session_id)
        _replace_events(connection, session, observations, final=True)
    return get_session(session_id)
