"""RTSP 视频源的单行配置存储。

配置保存在 timeline_store 同一 SQLite 的 rtsp_source 表（schema v4）中。
URL 允许内嵌 userinfo（rtsp://user:pass@host/...），保存前解析到独立的
用户名/密码字段并从 URL 剥离；对外摘要只返回打码结果，绝不回显明文密码。
"""

from contextlib import closing
from datetime import datetime, timezone
from urllib.parse import unquote, urlsplit, urlunsplit

from . import timeline_store


_PASSWORD_MASK = "********"


class RtspSourceError(ValueError):
    """RTSP 源配置无效或缺失；API 层转换为 422（探测缺配置转 404）。"""


def _mask_username(username: str | None) -> str | None:
    """用户名打码形如 "a***"，单字符用户名只显示 "***"。"""
    if not username:
        return None
    if len(username) == 1:
        return "***"
    return f"{username[0]}***"


def normalize_credentials(
    url: str, username: str | None, password: str | None
) -> tuple[str, str | None, str | None]:
    """URL 内嵌 userinfo 解析到独立字段并从 URL 剥离。

    显式字段与内嵌 userinfo 不一致、或 scheme 非 rtsp/rtsps 时抛
    RtspSourceError；显式字段为 None 表示未提供，由内嵌值补齐。
    """
    if not isinstance(url, str) or not url.lower().startswith(("rtsp://", "rtsps://")):
        raise RtspSourceError("RTSP 地址必须以 rtsp:// 或 rtsps:// 开头")
    try:
        parsed = urlsplit(url)
        if parsed.scheme not in ("rtsp", "rtsps"):
            raise RtspSourceError("RTSP 地址必须以 rtsp:// 或 rtsps:// 开头")
        embedded_username = unquote(parsed.username) if parsed.username else None
        embedded_password = (
            unquote(parsed.password) if parsed.password is not None else None
        )
        if (
            username is not None
            and embedded_username is not None
            and username != embedded_username
        ):
            raise RtspSourceError("URL 内嵌用户名与显式用户名不一致")
        if (
            password is not None
            and embedded_password is not None
            and password != embedded_password
        ):
            raise RtspSourceError("URL 内嵌密码与显式密码不一致")
        merged_username = username if username is not None else embedded_username
        merged_password = password if password is not None else embedded_password
        netloc = parsed.netloc
        if "@" in netloc:
            netloc = netloc.rsplit("@", 1)[1]
        clean_url = urlunsplit(
            (parsed.scheme, netloc, parsed.path, parsed.query, parsed.fragment)
        )
        return clean_url, merged_username, merged_password
    except RtspSourceError:
        raise
    except (ValueError, UnicodeError):
        # urllib 的 NFKC/端口等异常会复述含 userinfo 的原始 URL；不得让明文密码
        # 进入 HTTP 异常链或 Uvicorn 日志。
        raise RtspSourceError("RTSP 地址格式无效") from None


def get_rtsp_source_public() -> dict:
    """返回可安全展示的 RTSP 源摘要，任何字段不含明文凭据。

    未配置时 configured=False，其余字段为空/None。
    """
    with closing(timeline_store.open_timeline_database()) as connection:
        row = connection.execute(
            "SELECT url, username, password, note FROM rtsp_source WHERE id = 1"
        ).fetchone()
    if row is None:
        return {
            "configured": False,
            "url": "",
            "username_masked": None,
            "has_password": False,
            "password_masked": None,
            "note": None,
        }
    has_password = bool(row["password"])
    return {
        "configured": True,
        "url": row["url"],
        "username_masked": _mask_username(row["username"]),
        "has_password": has_password,
        "password_masked": _PASSWORD_MASK if has_password else None,
        "note": row["note"],
    }


def set_rtsp_source(
    url: str, username: str | None, password: str | None, note: str | None
) -> dict:
    """保存 RTSP 源配置并返回脱敏摘要。

    password=None 保留原密码，password="" 清除密码；URL 内嵌凭据视为已提供，
    不受保留语义影响。username 与 note 按传入值整体替换（None 表示清空）。
    """
    clean_url, merged_username, merged_password = normalize_credentials(
        url, username, password
    )
    with closing(timeline_store.open_timeline_database()) as connection:
        with connection:
            # 保留密码是“读改写”，与并发保存互斥后再改单行配置。
            connection.execute("BEGIN IMMEDIATE")
            existing = connection.execute(
                "SELECT password FROM rtsp_source WHERE id = 1"
            ).fetchone()
            if merged_password is None:
                stored_password = existing["password"] if existing else None
            elif merged_password == "":
                stored_password = None
            else:
                stored_password = merged_password
            connection.execute(
                """
                INSERT INTO rtsp_source (id, url, username, password, note, updated_at)
                VALUES (1, ?, ?, ?, ?, ?)
                ON CONFLICT(id) DO UPDATE SET
                    url = excluded.url,
                    username = excluded.username,
                    password = excluded.password,
                    note = excluded.note,
                    updated_at = excluded.updated_at
                """,
                (
                    clean_url,
                    merged_username or None,
                    stored_password,
                    note,
                    datetime.now(timezone.utc).isoformat(),
                ),
            )
    return get_rtsp_source_public()


def resolve_rtsp_credentials() -> tuple[str, str | None, str | None]:
    """返回拉流用的 (url, username, password)；未配置时抛 RtspSourceError。"""
    with closing(timeline_store.open_timeline_database()) as connection:
        row = connection.execute(
            "SELECT url, username, password FROM rtsp_source WHERE id = 1"
        ).fetchone()
    if row is None:
        raise RtspSourceError("尚未配置 RTSP 视频源")
    return row["url"], row["username"], row["password"]
