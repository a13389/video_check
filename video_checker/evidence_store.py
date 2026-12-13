"""事件截图的受控存储、代表图修剪和可重试物理删除。"""

import hashlib
import json
import os
import sqlite3
import uuid
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from .analysis import sample_indices
from .timeline_store import open_timeline_database


EVIDENCE_ROOT = Path(__file__).resolve().parent.parent / "data" / "event_evidence"
GIB_BYTES = 1024 ** 3
EVIDENCE_LIMIT_BYTES = 2 * GIB_BYTES


class EvidenceError(ValueError):
    pass


class EvidenceCapacityError(EvidenceError):
    pass


class EvidenceNotFoundError(EvidenceError):
    pass


class EvidenceSecurityError(EvidenceError):
    pass


def _root() -> Path:
    root = Path(EVIDENCE_ROOT).resolve()
    root.mkdir(parents=True, exist_ok=True)
    try:
        root.chmod(0o700)
    except OSError:
        pass
    return root


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _safe_path(storage_path: str) -> Path:
    relative = Path(storage_path)
    if relative.is_absolute():
        raise EvidenceSecurityError("证据路径必须是相对路径")
    root = _root()
    path = (root / relative).resolve()
    if not path.is_relative_to(root):
        raise EvidenceSecurityError("证据路径超出受控目录")
    return path


def select_candidate_frame(
    frames: list[dict[str, Any]], used_frame_indices: list[int]
) -> dict[str, Any]:
    """从实际送检帧中选中间帧；送检集合为空时明确失败。"""
    used = set(used_frame_indices)
    selected = [frame for frame in frames if frame["index"] in used]
    if not selected:
        raise EvidenceNotFoundError("没有可作为证据的实际送检帧")
    return selected[len(selected) // 2]


def _evidence_limit_bytes(connection: sqlite3.Connection) -> int:
    row = connection.execute(
        "SELECT value FROM app_state WHERE key = 'evidence_limit_gib'"
    ).fetchone()
    limit_gib = int(row["value"]) if row else 2
    return limit_gib * GIB_BYTES


def evidence_usage() -> dict[str, int]:
    with closing(open_timeline_database()) as connection:
        row = connection.execute(
            "SELECT COUNT(*) AS file_count, COALESCE(SUM(bytes), 0) AS bytes FROM evidence_frames"
        ).fetchone()
        limit_bytes = _evidence_limit_bytes(connection)
    return {
        "file_count": row["file_count"], "bytes": row["bytes"],
        "limit_bytes": limit_bytes,
    }


def persist_candidate_frame(
    frame: dict[str, Any], session_id: str, window_id: str, behavior_id: str,
    *, connection: sqlite3.Connection | None = None,
) -> dict[str, Any]:
    """先写随机 JPEG，再检查配额并登记；调用方传入连接时不自行提交。"""
    data = frame.get("data")
    if data is None:
        data = Path(frame["path"]).read_bytes()

    evidence_id = str(uuid.uuid4())
    storage_path = f"{evidence_id}.jpg"
    destination = _safe_path(storage_path)
    captured_offset = frame.get("offset")
    captured_at = None

    def register(database: sqlite3.Connection) -> None:
        nonlocal captured_at
        usage = database.execute(
            "SELECT COALESCE(SUM(bytes), 0) FROM evidence_frames"
        ).fetchone()[0]
        if usage + len(data) > _evidence_limit_bytes(database):
            raise EvidenceCapacityError("截图存储空间已达上限")
        session = database.execute(
            "SELECT started_at FROM detection_sessions WHERE id = ?", (session_id,)
        ).fetchone()
        if not session:
            raise EvidenceNotFoundError("会话不存在")
        if captured_offset is not None:
            captured_at = (
                datetime.fromisoformat(session["started_at"].replace("Z", "+00:00"))
                + timedelta(seconds=captured_offset)
            ).isoformat()
        database.execute(
            """
            INSERT INTO evidence_frames (
                id, session_id, window_id, behavior_id, event_id, frame_index,
                captured_offset, captured_at, time_precision, storage_path,
                bytes, sha256, created_at
            ) VALUES (?, ?, ?, ?, NULL, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                evidence_id, session_id, window_id, behavior_id, frame["index"],
                captured_offset, captured_at, frame.get("time_precision", "captured"),
                storage_path, len(data), hashlib.sha256(data).hexdigest(), _now(),
            ),
        )

    try:
        with destination.open("xb") as output:
            output.write(data)
        try:
            destination.chmod(0o600)
        except OSError:
            pass
        if connection is not None:
            register(connection)
        else:
            with closing(open_timeline_database()) as own_connection:
                own_connection.execute("BEGIN IMMEDIATE")
                with own_connection:
                    register(own_connection)
    except Exception:
        try:
            destination.unlink(missing_ok=True)
        except OSError:
            pass
        raise
    return {
        "id": evidence_id, "session_id": session_id, "window_id": window_id,
        "behavior_id": behavior_id, "frame_index": frame["index"],
        "captured_offset": captured_offset, "captured_at": captured_at,
        "time_precision": frame.get("time_precision", "captured"),
        "storage_path": storage_path, "bytes": len(data),
        "sha256": hashlib.sha256(data).hexdigest(),
    }


def queue_file_deletion(path: str) -> None:
    """把数据库提交后仍需删除的相对路径放入持久队列。"""
    safe = _safe_path(path)
    relative = safe.relative_to(_root()).as_posix()
    with closing(open_timeline_database()) as connection, connection:
        connection.execute(
            """
            INSERT INTO pending_file_deletions (path, created_at, last_error)
            VALUES (?, ?, '') ON CONFLICT(path) DO UPDATE SET last_error = ''
            """,
            (relative, _now()),
        )


def sync_event_evidence(
    session_id: str, behavior_id: str, events: list[dict[str, Any]] | None = None
) -> dict[str, int]:
    """在串行写事务中按最新事件归属保留代表图；events=None 时从数据库读取。"""
    selected_ids = set()
    deleted_paths = []
    with closing(open_timeline_database()) as connection:
        connection.execute("BEGIN IMMEDIATE")
        if events is None:
            snapshot = connection.execute(
                "SELECT snapshot_json FROM session_behaviors WHERE session_id = ? AND behavior_id = ?",
                (session_id, behavior_id),
            ).fetchone()
            kind = json.loads(snapshot["snapshot_json"])["kind"] if snapshot else "continuous"
            events = [
                {
                    "event_id": row["event_id"], "record_type": row["record_type"],
                    "source_window_ids": json.loads(row["source_window_ids_json"]), "kind": kind,
                }
                for row in connection.execute(
                    """SELECT event_id, record_type, source_window_ids_json FROM behavior_events
                       WHERE session_id = ? AND behavior_id = ?""",
                    (session_id, behavior_id),
                ).fetchall()
            ]
        with connection:
            all_rows = connection.execute(
                """SELECT evidence_frames.* FROM evidence_frames
                   JOIN segment_observations
                     ON segment_observations.session_id = evidence_frames.session_id
                    AND segment_observations.window_id = evidence_frames.window_id
                   WHERE evidence_frames.session_id = ? AND evidence_frames.behavior_id = ?""",
                (session_id, behavior_id),
            ).fetchall()
            for event in events:
                source_ids = set(event["source_window_ids"])
                candidates = [row for row in all_rows if row["window_id"] in source_ids]
                candidates.sort(key=lambda row: (row["captured_offset"], row["frame_index"]))
                if event["record_type"] == "candidate":
                    limit = 1
                elif event.get("kind") == "instant":
                    limit = 3
                else:
                    limit = 6
                indices = sample_indices(len(candidates), limit)
                chosen = [candidates[index] for index in indices]
                selected_ids.update(row["id"] for row in chosen)
                cover_id = chosen[len(chosen) // 2]["id"] if chosen else None
                for row in chosen:
                    connection.execute(
                        "UPDATE evidence_frames SET event_id = ? WHERE id = ?",
                        (event["event_id"], row["id"]),
                    )
                connection.execute(
                    """UPDATE behavior_events SET cover_evidence_id = ?,
                       evidence_status = ? WHERE event_id = ? AND session_id = ?""",
                    (cover_id, "ready" if chosen else "missing", event["event_id"], session_id),
                )
            for row in all_rows:
                if row["id"] not in selected_ids:
                    connection.execute("DELETE FROM evidence_frames WHERE id = ?", (row["id"],))
                    connection.execute(
                        """INSERT INTO pending_file_deletions (path, created_at, last_error)
                           VALUES (?, ?, '') ON CONFLICT(path) DO NOTHING""",
                        (row["storage_path"], _now()),
                    )
                    deleted_paths.append(row["storage_path"])
    result = process_deletion_queue()
    result["removed"] = len(deleted_paths)
    return result


def open_evidence(evidence_id: str) -> Path:
    try:
        uuid.UUID(evidence_id)
    except (ValueError, AttributeError) as error:
        raise EvidenceNotFoundError("截图不存在") from error
    with closing(open_timeline_database()) as connection:
        row = connection.execute(
            "SELECT storage_path FROM evidence_frames WHERE id = ?", (evidence_id,)
        ).fetchone()
    if not row:
        raise EvidenceNotFoundError("截图不存在")
    path = _safe_path(row["storage_path"])
    if not path.is_file():
        raise EvidenceNotFoundError("截图文件不存在")
    return path


def process_deletion_queue() -> dict[str, int]:
    with closing(open_timeline_database()) as connection, connection:
        rows = connection.execute("SELECT path FROM pending_file_deletions").fetchall()
        for row in rows:
            try:
                _safe_path(row["path"]).unlink(missing_ok=True)
            except (OSError, EvidenceSecurityError) as error:
                connection.execute(
                    "UPDATE pending_file_deletions SET last_error = ? WHERE path = ?",
                    (str(error)[:1000], row["path"]),
                )
            else:
                connection.execute(
                    "DELETE FROM pending_file_deletions WHERE path = ?", (row["path"],)
                )
        pending = connection.execute(
            "SELECT COUNT(*) FROM pending_file_deletions"
        ).fetchone()[0]
    return {"pending": pending, "attempted": len(rows)}


def cleanup_orphan_files(now: datetime | None = None) -> dict[str, int]:
    """只清理根目录中超过 24 小时且没有数据库登记的文件。"""
    current = now or datetime.now(timezone.utc)
    root = _root()
    with closing(open_timeline_database()) as connection:
        registered = {
            row["storage_path"] for row in connection.execute(
                "SELECT storage_path FROM evidence_frames"
            )
        }
    removed = 0
    for path in root.rglob("*"):
        if not path.is_file():
            continue
        relative = path.relative_to(root).as_posix()
        if relative in registered:
            continue
        modified = datetime.fromtimestamp(path.stat().st_mtime, timezone.utc)
        if current - modified <= timedelta(hours=24):
            continue
        try:
            path.unlink()
            removed += 1
        except OSError:
            queue_file_deletion(relative)
    return {"removed": removed}
