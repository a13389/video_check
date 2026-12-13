"""行为配置的持久化、版本管理和默认模板初始化。"""

import json
import sqlite3
import uuid
from contextlib import closing
from datetime import datetime, timezone
from typing import Any

from .behaviors import (
    DEFAULT_TEMPLATES,
    DAILY_TEMPLATES,
    RETIRED_TEMPLATE_KEYS,
    BehaviorInputError,
    behavior_snapshot,
    template_id,
    validate_behavior_input,
)
from .timeline_store import open_timeline_database


class BehaviorNotFoundError(ValueError):
    """指定行为不存在。"""


class BehaviorConflictError(ValueError):
    """行为仍被历史会话引用，不能删除。"""


class BehaviorValidationError(ValueError):
    """行为输入未通过校验。"""


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _row_dict(row: sqlite3.Row) -> dict[str, Any]:
    item = dict(row)
    for field in ("enabled", "include_daily_summary", "default_selected"):
        item[field] = bool(item[field])
    raw_policy = item.pop("sampling_policy_json", "{}") or "{}"
    item["sampling_policy"] = json.loads(raw_policy)
    return item


def _get(connection: sqlite3.Connection, behavior_id: str) -> dict[str, Any]:
    row = connection.execute(
        "SELECT * FROM behavior_definitions WHERE id = ?", (behavior_id,)
    ).fetchone()
    if not row:
        raise BehaviorNotFoundError("行为不存在")
    return _row_dict(row)


def _validated(payload: dict[str, Any]) -> dict[str, Any]:
    try:
        return validate_behavior_input(payload)
    except BehaviorInputError as error:
        raise BehaviorValidationError(str(error)) from error


def _consolidate_retired_templates(connection: sqlite3.Connection) -> None:
    """迁移历史版本遗留的重复 daily 模板行。

    被历史会话引用的行只能停用（外键 ON DELETE RESTRICT 且约定不能删除），
    并从行为列表隐藏；未被引用的行直接删除。"""
    placeholders = ",".join("?" for _ in RETIRED_TEMPLATE_KEYS)
    connection.execute(
        f"DELETE FROM behavior_definitions WHERE template_key IN ({placeholders}) "
        "AND id NOT IN (SELECT behavior_id FROM session_behaviors)",
        RETIRED_TEMPLATE_KEYS,
    )
    connection.execute(
        f"UPDATE behavior_definitions SET enabled = 0, default_selected = 0 "
        f"WHERE template_key IN ({placeholders}) AND (enabled = 1 OR default_selected = 1)",
        RETIRED_TEMPLATE_KEYS,
    )


def _fill_shared_template_fields(
    connection: sqlite3.Connection, template: dict[str, Any]
) -> None:
    """为合并前遗留的共享模板行补全全天采样参数和展示标签。

    只补全未被用户编辑过的行（版本 1 且名称仍是模板默认值），不覆盖用户修改。"""
    if "sampling_policy" not in template and "display_label" not in template:
        return
    values = _validated(template)
    connection.execute(
        """
        UPDATE behavior_definitions SET sampling_policy_json = ?, display_label = ?
        WHERE id = ? AND version = 1 AND name = ?
          AND (sampling_policy_json IS NULL OR sampling_policy_json IN ('', '{}'))
          AND (display_label IS NULL OR display_label = '' OR display_label = name)
        """,
        (
            json.dumps(values["sampling_policy"], ensure_ascii=False),
            values["display_label"],
            template_id(template["template_key"]),
            values["name"],
        ),
    )


def initialize_default_behaviors() -> None:
    now = _now()
    with closing(open_timeline_database()) as connection, connection:
        for template in DEFAULT_TEMPLATES + DAILY_TEMPLATES:
            values = _validated(template)
            connection.execute(
                """
                INSERT INTO behavior_definitions (
                    id, version, name, kind, evidence_prompt, exclusions, enabled,
                    include_daily_summary, merge_gap_seconds, pair_window_seconds,
                    group_gap_seconds, sampling_policy_json, display_label,
                    template_key, default_selected,
                    validation_status, created_at, updated_at
                ) VALUES (?, 1, ?, ?, ?, ?, 1, 1, ?, ?, ?, ?, ?, ?, ?, 'unverified', ?, ?)
                ON CONFLICT(id) DO NOTHING
                """,
                (
                    template_id(template["template_key"]), values["name"], values["kind"],
                    values["evidence_prompt"], values["exclusions"],
                    values["merge_gap_seconds"], values["pair_window_seconds"],
                    values["group_gap_seconds"],
                    json.dumps(values["sampling_policy"], ensure_ascii=False),
                    values["display_label"], template["template_key"],
                    int(template["default_selected"]), now, now,
                ),
            )
        for template in DEFAULT_TEMPLATES:
            _fill_shared_template_fields(connection, template)
        _consolidate_retired_templates(connection)


def get_enabled_behavior_ids() -> list[str]:
    """返回行为管理中全部启用行为（内置+自定义）的 ID，用于全天检测。"""
    initialize_default_behaviors()
    return [row["id"] for row in list_behaviors()]


def list_behaviors(include_inactive: bool = False) -> list[dict[str, Any]]:
    initialize_default_behaviors()
    retired = ",".join("?" for _ in RETIRED_TEMPLATE_KEYS)
    conditions = [f"(template_key IS NULL OR template_key NOT IN ({retired}))"]
    params: list[Any] = list(RETIRED_TEMPLATE_KEYS)
    if not include_inactive:
        conditions.append("enabled = 1")
    where = "WHERE " + " AND ".join(conditions)
    with closing(open_timeline_database()) as connection:
        rows = connection.execute(
            f"SELECT * FROM behavior_definitions {where} ORDER BY created_at, rowid",
            params,
        ).fetchall()
        return [_row_dict(row) for row in rows]


def create_behavior(payload: dict[str, Any]) -> dict[str, Any]:
    values = _validated(payload)
    behavior_id = str(uuid.uuid4())
    now = _now()
    with closing(open_timeline_database()) as connection, connection:
        connection.execute(
            """
            INSERT INTO behavior_definitions (
                id, version, name, kind, evidence_prompt, exclusions, enabled,
                include_daily_summary, merge_gap_seconds, pair_window_seconds,
                group_gap_seconds, sampling_policy_json, display_label,
                template_key, default_selected,
                validation_status, created_at, updated_at
            ) VALUES (?, 1, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, NULL, 0, 'unverified', ?, ?)
            """,
            (
                behavior_id, values["name"], values["kind"], values["evidence_prompt"],
                values["exclusions"], int(values["enabled"]),
                int(values["include_daily_summary"]), values["merge_gap_seconds"],
                values["pair_window_seconds"], values["group_gap_seconds"],
                json.dumps(values["sampling_policy"], ensure_ascii=False),
                values["display_label"], now, now,
            ),
        )
        return _get(connection, behavior_id)


def update_behavior(behavior_id: str, payload: dict[str, Any]) -> dict[str, Any]:
    values = _validated(payload)
    with closing(open_timeline_database()) as connection, connection:
        _get(connection, behavior_id)
        connection.execute(
            """
            UPDATE behavior_definitions SET
                version = version + 1, name = ?, kind = ?, evidence_prompt = ?,
                exclusions = ?, enabled = ?, include_daily_summary = ?,
                merge_gap_seconds = ?, pair_window_seconds = ?, group_gap_seconds = ?,
                sampling_policy_json = ?, display_label = ?,
                validation_status = 'unverified', updated_at = ?
            WHERE id = ?
            """,
            (
                values["name"], values["kind"], values["evidence_prompt"],
                values["exclusions"], int(values["enabled"]),
                int(values["include_daily_summary"]), values["merge_gap_seconds"],
                values["pair_window_seconds"], values["group_gap_seconds"],
                json.dumps(values["sampling_policy"], ensure_ascii=False),
                values["display_label"], _now(), behavior_id,
            ),
        )
        return _get(connection, behavior_id)


def copy_behavior(behavior_id: str) -> dict[str, Any]:
    with closing(open_timeline_database()) as connection:
        source = _get(connection, behavior_id)
    payload = {key: source[key] for key in (
        "kind", "evidence_prompt", "exclusions", "enabled", "include_daily_summary",
        "merge_gap_seconds", "pair_window_seconds", "group_gap_seconds",
        "sampling_policy", "display_label",
    )}
    payload["name"] = f"{source['name']} 副本"[:50]
    return create_behavior(payload)


def disable_behavior(behavior_id: str) -> dict[str, Any]:
    with closing(open_timeline_database()) as connection, connection:
        _get(connection, behavior_id)
        connection.execute(
            "UPDATE behavior_definitions SET enabled = 0, default_selected = 0, updated_at = ? WHERE id = ?",
            (_now(), behavior_id),
        )
        return _get(connection, behavior_id)


def enable_behavior(behavior_id: str) -> dict[str, Any]:
    with closing(open_timeline_database()) as connection, connection:
        _get(connection, behavior_id)
        connection.execute(
            "UPDATE behavior_definitions SET enabled = 1, updated_at = ? WHERE id = ?",
            (_now(), behavior_id),
        )
        return _get(connection, behavior_id)


def delete_behavior(behavior_id: str) -> None:
    with closing(open_timeline_database()) as connection, connection:
        _get(connection, behavior_id)
        referenced = connection.execute(
            "SELECT 1 FROM session_behaviors WHERE behavior_id = ? LIMIT 1",
            (behavior_id,),
        ).fetchone()
        if referenced:
            raise BehaviorConflictError("该行为已有历史检测记录，只能停用，不能删除")
        connection.execute("DELETE FROM behavior_definitions WHERE id = ?", (behavior_id,))


def load_behavior_snapshots(behavior_ids: list[str]) -> list[dict[str, Any]]:
    if not behavior_ids:
        return []
    placeholders = ",".join("?" for _ in behavior_ids)
    with closing(open_timeline_database()) as connection:
        rows = connection.execute(
            f"SELECT * FROM behavior_definitions WHERE id IN ({placeholders})",
            behavior_ids,
        ).fetchall()
    by_id = {row["id"]: _row_dict(row) for row in rows}
    missing = [behavior_id for behavior_id in behavior_ids if behavior_id not in by_id]
    if missing:
        raise BehaviorNotFoundError(f"行为不存在: {', '.join(missing)}")
    return [behavior_snapshot(by_id[behavior_id]) for behavior_id in behavior_ids]
