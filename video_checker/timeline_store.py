"""时间线功能的 SQLite 版本迁移。

这里只负责建表；业务操作分别位于行为、会话和证据模块。
"""

import sqlite3

from .settings import LIFECYCLE_LOCK, connect_database


SCHEMA_VERSION = 4

_SCHEMA_SQL = """
CREATE TABLE behavior_definitions (
    id TEXT PRIMARY KEY,
    version INTEGER NOT NULL DEFAULT 1 CHECK (version >= 1),
    name TEXT NOT NULL,
    kind TEXT NOT NULL CHECK (kind IN ('continuous', 'instant')),
    evidence_prompt TEXT NOT NULL,
    exclusions TEXT NOT NULL DEFAULT '',
    enabled INTEGER NOT NULL DEFAULT 1,
    include_daily_summary INTEGER NOT NULL DEFAULT 1,
    merge_gap_seconds REAL NOT NULL DEFAULT 30,
    pair_window_seconds REAL NOT NULL DEFAULT 60,
    group_gap_seconds REAL NOT NULL DEFAULT 120,
    template_key TEXT UNIQUE,
    default_selected INTEGER NOT NULL DEFAULT 0,
    validation_status TEXT NOT NULL DEFAULT 'unverified'
        CHECK (validation_status IN ('unverified', 'validated')),
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE detection_sessions (
    id TEXT PRIMARY KEY,
    source TEXT NOT NULL DEFAULT 'browser_camera',
    started_at TEXT NOT NULL,
    ended_at TEXT,
    timezone TEXT NOT NULL DEFAULT 'Asia/Shanghai',
    segment_seconds REAL NOT NULL,
    fps REAL NOT NULL,
    workers INTEGER NOT NULL,
    status TEXT NOT NULL DEFAULT 'running'
        CHECK (status IN ('running', 'stopping', 'completed', 'interrupted')),
    last_heartbeat_at TEXT,
    last_allocated_end REAL NOT NULL DEFAULT 0,
    last_success_at TEXT,
    captured_count INTEGER NOT NULL DEFAULT 0,
    provider TEXT NOT NULL,
    model TEXT NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE session_behaviors (
    session_id TEXT NOT NULL REFERENCES detection_sessions(id) ON DELETE CASCADE,
    behavior_id TEXT NOT NULL REFERENCES behavior_definitions(id) ON DELETE RESTRICT,
    behavior_version INTEGER NOT NULL,
    position INTEGER NOT NULL,
    snapshot_json TEXT NOT NULL,
    PRIMARY KEY (session_id, behavior_id)
);

CREATE TABLE segment_observations (
    session_id TEXT NOT NULL REFERENCES detection_sessions(id) ON DELETE CASCADE,
    window_id TEXT NOT NULL,
    request_hash TEXT,
    start_offset REAL NOT NULL,
    end_offset REAL NOT NULL,
    start_at TEXT,
    end_at TEXT,
    status TEXT NOT NULL,
    assessments_json TEXT NOT NULL DEFAULT '{}',
    error_type TEXT NOT NULL DEFAULT '',
    error_detail TEXT NOT NULL DEFAULT '',
    evidence_errors_json TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    PRIMARY KEY (session_id, window_id)
);

CREATE TABLE behavior_events (
    event_id TEXT PRIMARY KEY,
    session_id TEXT NOT NULL REFERENCES detection_sessions(id) ON DELETE CASCADE,
    behavior_id TEXT NOT NULL,
    behavior_version INTEGER NOT NULL,
    record_type TEXT NOT NULL CHECK (record_type IN ('event', 'candidate')),
    start_offset REAL NOT NULL,
    end_offset REAL NOT NULL,
    start_at TEXT,
    end_at TEXT,
    coverage_seconds REAL NOT NULL DEFAULT 0,
    effective_seconds REAL NOT NULL DEFAULT 0,
    evidence_summary TEXT NOT NULL DEFAULT '',
    confidence_summary_json TEXT NOT NULL DEFAULT '{}',
    has_unknown_gap INTEGER NOT NULL DEFAULT 0,
    source_window_ids_json TEXT NOT NULL DEFAULT '[]',
    state TEXT NOT NULL CHECK (state IN ('provisional', 'final')),
    cover_evidence_id TEXT,
    evidence_status TEXT NOT NULL DEFAULT 'none',
    evidence_error TEXT NOT NULL DEFAULT ''
);

CREATE TABLE evidence_frames (
    id TEXT PRIMARY KEY,
    session_id TEXT NOT NULL REFERENCES detection_sessions(id) ON DELETE CASCADE,
    window_id TEXT NOT NULL,
    behavior_id TEXT NOT NULL,
    event_id TEXT,
    frame_index INTEGER NOT NULL,
    captured_offset REAL,
    captured_at TEXT,
    time_precision TEXT NOT NULL DEFAULT 'captured',
    storage_path TEXT NOT NULL,
    bytes INTEGER NOT NULL,
    sha256 TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE TABLE pending_file_deletions (
    path TEXT PRIMARY KEY,
    created_at TEXT NOT NULL,
    last_error TEXT NOT NULL DEFAULT ''
);

CREATE INDEX idx_detection_sessions_started_at
    ON detection_sessions(started_at);
CREATE INDEX idx_segment_observations_session_start
    ON segment_observations(session_id, start_offset);
CREATE INDEX idx_behavior_events_session_behavior_start
    ON behavior_events(session_id, behavior_id, start_offset);
CREATE INDEX idx_evidence_frames_event_id ON evidence_frames(event_id);
CREATE INDEX idx_evidence_frames_session_id ON evidence_frames(session_id);
"""

_CLAIM_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS segment_request_claims (
    session_id TEXT NOT NULL REFERENCES detection_sessions(id) ON DELETE CASCADE,
    window_id TEXT NOT NULL,
    request_hash TEXT NOT NULL,
    claim_id TEXT NOT NULL UNIQUE,
    created_at TEXT NOT NULL,
    PRIMARY KEY (session_id, window_id)
);
"""

# v3：behavior_definitions 需扩展 kind 的 CHECK，SQLite 不支持修改 CHECK，
# 只能以新表重建并迁移旧行；同表新增采样策略与展示标签列，并建离线任务表。
_SCHEMA_V3_SQL = """
CREATE TABLE behavior_definitions_v3 (
    id TEXT PRIMARY KEY,
    version INTEGER NOT NULL DEFAULT 1 CHECK (version >= 1),
    name TEXT NOT NULL,
    kind TEXT NOT NULL CHECK (kind IN ('continuous', 'instant', 'open_catchall')),
    evidence_prompt TEXT NOT NULL,
    exclusions TEXT NOT NULL DEFAULT '',
    enabled INTEGER NOT NULL DEFAULT 1,
    include_daily_summary INTEGER NOT NULL DEFAULT 1,
    merge_gap_seconds REAL NOT NULL DEFAULT 30,
    pair_window_seconds REAL NOT NULL DEFAULT 60,
    group_gap_seconds REAL NOT NULL DEFAULT 120,
    sampling_policy_json TEXT NOT NULL DEFAULT '{}',
    display_label TEXT NOT NULL DEFAULT '',
    template_key TEXT UNIQUE,
    default_selected INTEGER NOT NULL DEFAULT 0,
    validation_status TEXT NOT NULL DEFAULT 'unverified'
        CHECK (validation_status IN ('unverified', 'validated')),
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
INSERT INTO behavior_definitions_v3 (
    id, version, name, kind, evidence_prompt, exclusions, enabled,
    include_daily_summary, merge_gap_seconds, pair_window_seconds,
    group_gap_seconds, sampling_policy_json, display_label, template_key,
    default_selected, validation_status, created_at, updated_at
)
SELECT id, version, name, kind, evidence_prompt, exclusions, enabled,
    include_daily_summary, merge_gap_seconds, pair_window_seconds,
    group_gap_seconds, '{}', '', template_key, default_selected,
    validation_status, created_at, updated_at
FROM behavior_definitions;
DROP TABLE behavior_definitions;
ALTER TABLE behavior_definitions_v3 RENAME TO behavior_definitions;
CREATE TABLE daily_detection_jobs (
    job_id TEXT PRIMARY KEY,
    session_id TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'queued'
        CHECK (status IN ('queued', 'running', 'completed', 'failed')),
    progress_json TEXT NOT NULL DEFAULT '{}',
    result_json TEXT,
    error_detail TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
"""


# v4：RTSP 视频源单行配置表，保存归一化后的地址与独立凭据。
_SCHEMA_V4_SQL = """
CREATE TABLE rtsp_source (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    url TEXT NOT NULL,
    username TEXT,
    password TEXT,
    note TEXT,
    updated_at TEXT NOT NULL
);
"""


def initialize_schema(connection: sqlite3.Connection) -> None:
    """在串行事务中按版本应用迁移，可安全重复调用并恢复部分应用状态。"""
    connection.execute(
        "CREATE TABLE IF NOT EXISTS schema_migrations (version INTEGER PRIMARY KEY)"
    )
    connection.commit()
    migrations = (
        (1, _SCHEMA_SQL),
        (2, _CLAIM_SCHEMA_SQL),
        (3, _SCHEMA_V3_SQL),
        (4, _SCHEMA_V4_SQL),
    )
    applied_versions = {
        row[0] for row in connection.execute("SELECT version FROM schema_migrations")
    }
    if all(version in applied_versions for version, _schema_sql in migrations):
        return
    # v3 重建 behavior_definitions，DROP 旧表会触发 session_behaviors 的
    # RESTRICT 外键违约；PRAGMA 在事务内无效，只能在迁移循环外临时关闭。
    connection.execute("PRAGMA foreign_keys = OFF")
    try:
        for version, schema_sql in migrations:
            with connection:
                # 版本检查与 DDL 必须位于同一写事务，避免并发连接重复升级。
                connection.execute("BEGIN IMMEDIATE")
                applied = connection.execute(
                    "SELECT 1 FROM schema_migrations WHERE version = ?", (version,)
                ).fetchone()
                if applied:
                    continue
                # 受控 schema 仅以分号结尾；逐条 execute 避免 executescript 隐式提交。
                for statement in schema_sql.split(";"):
                    if statement.strip():
                        connection.execute(statement)
                connection.execute(
                    "INSERT INTO schema_migrations (version) VALUES (?)", (version,)
                )
    finally:
        connection.execute("PRAGMA foreign_keys = ON")


def open_timeline_database() -> sqlite3.Connection:
    # 打开与初始化全程持生命周期锁（可重入，connect_database 同锁），
    # 使并发首次建库/迁移不会与其它打开或 close 的 VFS 互斥量互等。
    with LIFECYCLE_LOCK:
        connection = connect_database()
        initialize_schema(connection)
        return connection
