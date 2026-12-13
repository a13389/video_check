"""使用本地 SQLite 持久化网页端模型配置。

数据库只保存在运行 FastAPI 的机器上。读取接口应在业务层移除 api_key，
避免将密钥原文返回给浏览器。每条服务商与模型的组合都有独立 ID，
因此同一服务商可以保存多个模型配置。
"""

import os
import sqlite3
import threading
from contextlib import closing
from pathlib import Path
from typing import TypedDict


DATABASE_PATH = Path(__file__).resolve().parent.parent / "video_check.db"


class StoredProviderSettings(TypedDict):
    model: str
    api_key: str


class StoredConfiguration(StoredProviderSettings):
    id: int
    provider: str


class ConfigurationNotFoundError(ValueError):
    """指定的模型配置不存在。"""


class ConfigurationValidationError(ValueError):
    """配置修改会留下无效或不安全的凭据状态。"""


def _database_path() -> Path:
    """每次读取路径，便于部署时通过环境变量覆盖，也便于测试隔离。"""
    return Path(os.environ.get("VIDEO_CHECK_SETTINGS_DB", DATABASE_PATH))


# SQLite 3.51.0（macOS 实测）的 unix VFS 存在锁序反转：findReusableFd（打开
# 路径）先取 unixBigLock 再取候选文件的 pLockMutex，而 sqlite3WalClose →
# unixLock（关闭收尾）先取 pLockMutex 再取 unixBigLock。并发打开/关闭同一
# 数据库文件时两条路径互等，线程全部卡死在 __psynch_mutexwait，busy 超时
# 也不会触发。用进程级可重入互斥量把“打开+初始化”与 close 串行化；事务与
# 查询不经过该锁，并发事务语义仍由 SQLite 自身写锁保证。
LIFECYCLE_LOCK = threading.RLock()


class _LifecycleLockedConnection(sqlite3.Connection):
    """close() 与打开路径共用 LIFECYCLE_LOCK，消除上述并发死锁。"""

    def close(self):
        with LIFECYCLE_LOCK:
            super().close()


def _create_provider_settings_table(connection: sqlite3.Connection) -> None:
    connection.execute(
        """
        CREATE TABLE IF NOT EXISTS provider_settings (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            provider TEXT NOT NULL,
            model TEXT NOT NULL,
            api_key TEXT NOT NULL DEFAULT ''
        )
        """
    )


def _set_active_configuration(
    connection: sqlite3.Connection, configuration_id: int, provider: str
) -> None:
    connection.executemany(
        """
        INSERT INTO app_state (key, value) VALUES (?, ?)
        ON CONFLICT(key) DO UPDATE SET value = excluded.value
        """,
        [
            ("active_configuration_id", str(configuration_id)),
            # 保留旧状态键，便于旧版本程序读取当前服务商。
            ("active_provider", provider),
        ],
    )


def _connect_provider_settings() -> sqlite3.Connection:
    path = _database_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    with LIFECYCLE_LOCK:
        connection = sqlite3.connect(
            path, timeout=10, factory=_LifecycleLockedConnection
        )
        # 数据库包含密钥，仅允许当前系统用户读写。
        try:
            path.chmod(0o600)
        except OSError:
            # 某些非 POSIX 文件系统不支持 chmod，不应因此阻断配置功能。
            pass
        connection.row_factory = sqlite3.Row
        connection.execute(
            """
            CREATE TABLE IF NOT EXISTS app_state (
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL
            )
            """
        )

        # 旧版本以 provider 为主键。自动迁移为独立配置 ID，保留全部模型和密钥。
        columns = connection.execute("PRAGMA table_info(provider_settings)").fetchall()
        if columns and "id" not in {column["name"] for column in columns}:
            with connection:
                connection.execute(
                    "ALTER TABLE provider_settings RENAME TO provider_settings_legacy"
                )
                _create_provider_settings_table(connection)
                connection.execute(
                    """
                    INSERT INTO provider_settings (provider, model, api_key)
                    SELECT provider, model, api_key FROM provider_settings_legacy
                    """
                )
                active_row = connection.execute(
                    "SELECT value FROM app_state WHERE key = 'active_provider'"
                ).fetchone()
                if active_row:
                    active_configuration = connection.execute(
                        """
                        SELECT id, provider FROM provider_settings
                        WHERE provider = ? ORDER BY id DESC LIMIT 1
                        """,
                        (active_row["value"],),
                    ).fetchone()
                    if active_configuration:
                        _set_active_configuration(
                            connection,
                            active_configuration["id"],
                            active_configuration["provider"],
                        )
                connection.execute("DROP TABLE provider_settings_legacy")
        else:
            _create_provider_settings_table(connection)

        connection.execute(
            """
            CREATE INDEX IF NOT EXISTS idx_provider_settings_provider
            ON provider_settings(provider)
            """
        )
        return connection


def connect_database() -> sqlite3.Connection:
    """打开本地数据库；运行时读取路径，供模型配置和时间线共用。"""
    with LIFECYCLE_LOCK:
        connection = _connect_provider_settings()
        connection.execute("PRAGMA foreign_keys = ON")
        connection.execute("PRAGMA journal_mode = WAL")
        return connection


def _connect() -> sqlite3.Connection:
    """保留原私有入口，兼容已有调用方。"""
    return connect_database()


def load_configurations() -> tuple[int | None, list[StoredConfiguration]]:
    """返回当前配置 ID 和全部配置，按创建顺序排列。"""
    with closing(_connect()) as connection:
        active_row = connection.execute(
            "SELECT value FROM app_state WHERE key = 'active_configuration_id'"
        ).fetchone()
        rows = connection.execute(
            "SELECT id, provider, model, api_key FROM provider_settings ORDER BY id"
        ).fetchall()

    configurations = [
        StoredConfiguration(
            id=row["id"],
            provider=row["provider"],
            model=row["model"],
            api_key=row["api_key"],
        )
        for row in rows
    ]
    try:
        active_id = int(active_row["value"]) if active_row else None
    except (TypeError, ValueError):
        active_id = None
    if active_id not in {item["id"] for item in configurations}:
        active_id = None
    return active_id, configurations


def load_settings() -> tuple[str | None, dict[str, StoredProviderSettings]]:
    """兼容旧调用方：返回当前服务商及每个服务商的最新配置。"""
    active_id, configurations = load_configurations()
    active = next((item for item in configurations if item["id"] == active_id), None)
    providers: dict[str, StoredProviderSettings] = {}
    for item in configurations:
        providers[item["provider"]] = StoredProviderSettings(
            model=item["model"], api_key=item["api_key"]
        )
    if active:
        providers[active["provider"]] = StoredProviderSettings(
            model=active["model"], api_key=active["api_key"]
        )
    return (active["provider"] if active else None), providers


def save_configuration(
    provider: str,
    model: str,
    api_key: str | None = None,
    *,
    configuration_id: int | None = None,
    clear_api_key: bool = False,
) -> int:
    """新增或编辑一条配置并启用；留空密钥时保留该配置的原密钥。"""
    with closing(_connect()) as connection, connection:
        previous_key = ""
        previous_provider = None
        if configuration_id is not None:
            row = connection.execute(
                "SELECT provider, api_key FROM provider_settings WHERE id = ?",
                (configuration_id,),
            ).fetchone()
            if not row:
                raise ConfigurationNotFoundError("模型配置不存在")
            previous_provider = row["provider"]
            previous_key = row["api_key"]

        stripped_key = api_key.strip() if api_key else ""
        if (
            configuration_id is not None
            and provider != previous_provider
            and not stripped_key
            and not clear_api_key
        ):
            raise ConfigurationValidationError(
                "更换服务商时必须填写新 API Key，或明确选择清除已保存的密钥"
            )
        if clear_api_key:
            stored_key = ""
        else:
            stored_key = stripped_key or previous_key

        if configuration_id is None:
            cursor = connection.execute(
                """
                INSERT INTO provider_settings (provider, model, api_key)
                VALUES (?, ?, ?)
                """,
                (provider, model, stored_key),
            )
            configuration_id = cursor.lastrowid
        else:
            connection.execute(
                """
                UPDATE provider_settings
                SET provider = ?, model = ?, api_key = ?
                WHERE id = ?
                """,
                (provider, model, stored_key, configuration_id),
            )
        _set_active_configuration(connection, configuration_id, provider)
        return configuration_id


def save_settings(
    provider: str,
    model: str,
    api_key: str | None = None,
    *,
    clear_api_key: bool = False,
) -> None:
    """兼容旧 PUT /settings：更新当前服务商配置，不存在时新增。"""
    with closing(_connect()) as connection, connection:
        active_row = connection.execute(
            "SELECT value FROM app_state WHERE key = 'active_configuration_id'"
        ).fetchone()
        active_id = int(active_row["value"]) if active_row else None
        row = connection.execute(
            """
            SELECT id, api_key FROM provider_settings
            WHERE id = ? AND provider = ?
            """,
            (active_id, provider),
        ).fetchone()
        if not row:
            row = connection.execute(
                """
                SELECT id, api_key FROM provider_settings
                WHERE provider = ? ORDER BY id DESC LIMIT 1
                """,
                (provider,),
            ).fetchone()

        previous_key = row["api_key"] if row else ""
        stripped_key = api_key.strip() if api_key else ""
        if clear_api_key:
            stored_key = ""
        else:
            stored_key = stripped_key or previous_key

        if row:
            configuration_id = row["id"]
            connection.execute(
                """
                UPDATE provider_settings SET model = ?, api_key = ? WHERE id = ?
                """,
                (model, stored_key, configuration_id),
            )
        else:
            cursor = connection.execute(
                """
                INSERT INTO provider_settings (provider, model, api_key)
                VALUES (?, ?, ?)
                """,
                (provider, model, stored_key),
            )
            configuration_id = cursor.lastrowid
        _set_active_configuration(connection, configuration_id, provider)


def activate_configuration(configuration_id: int) -> None:
    """将一条已保存配置设为网页检测的默认配置。"""
    with closing(_connect()) as connection, connection:
        row = connection.execute(
            "SELECT provider FROM provider_settings WHERE id = ?",
            (configuration_id,),
        ).fetchone()
        if not row:
            raise ConfigurationNotFoundError("模型配置不存在")
        _set_active_configuration(connection, configuration_id, row["provider"])
