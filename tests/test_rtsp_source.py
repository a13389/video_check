"""RTSP 源配置存储与 schema v4 迁移的测试。

沿用 tests/ 既有模式：把数据库与证据目录都指向临时路径，不触碰真实数据。
"""

import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from video_checker import timeline_store
from video_checker.rtsp_source import (
    RtspSourceError,
    get_rtsp_source_public,
    normalize_credentials,
    resolve_rtsp_credentials,
    set_rtsp_source,
)


class RtspSourceTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp_dir.cleanup)
        for target, value in (
            ("video_checker.settings.DATABASE_PATH", Path(self.temp_dir.name, "test.db")),
            ("video_checker.evidence_store.EVIDENCE_ROOT", Path(self.temp_dir.name, "evidence")),
        ):
            patcher = patch(target, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def test_migration_v4_creates_rtsp_source_table(self):
        with closing(timeline_store.open_timeline_database()) as connection:
            table_names = {
                row[0]
                for row in connection.execute(
                    "SELECT name FROM sqlite_master WHERE type = 'table'"
                )
            }
            versions = {
                row[0]
                for row in connection.execute("SELECT version FROM schema_migrations")
            }
        self.assertIn("rtsp_source", table_names)
        self.assertIn(4, versions)

    def test_normalize_extracts_url_userinfo(self):
        self.assertEqual(
            normalize_credentials("rtsp://u:p@h/1", None, None),
            ("rtsp://h/1", "u", "p"),
        )

    def test_normalize_conflict_raises(self):
        with self.assertRaises(RtspSourceError):
            normalize_credentials("rtsp://u:p@h/1", "u", "other")
        with self.assertRaises(RtspSourceError):
            normalize_credentials("http://h/1", None, None)

    def test_set_and_get_roundtrip_masked(self):
        public = set_rtsp_source("rtsp://admin:secret@h/1", None, None, "客厅")
        self.assertEqual(public["url"], "rtsp://h/1")
        self.assertEqual(public["username_masked"], "a***")
        self.assertIs(public["has_password"], True)
        self.assertEqual(public["password_masked"], "********")
        self.assertNotIn("secret", str(public))

        fetched = get_rtsp_source_public()
        self.assertIs(fetched["configured"], True)
        self.assertEqual(fetched["url"], "rtsp://h/1")
        self.assertEqual(fetched["username_masked"], "a***")
        self.assertIs(fetched["has_password"], True)
        self.assertEqual(fetched["password_masked"], "********")
        self.assertNotIn("secret", str(fetched))

    def test_password_none_keeps_empty_clears(self):
        set_rtsp_source("rtsp://h/1", "admin", "secret1", None)
        set_rtsp_source("rtsp://h/1", "admin", None, None)
        url, username, password = resolve_rtsp_credentials()
        self.assertEqual((url, username, password), ("rtsp://h/1", "admin", "secret1"))
        self.assertIs(get_rtsp_source_public()["has_password"], True)

        set_rtsp_source("rtsp://h/1", "admin", "", None)
        self.assertIs(get_rtsp_source_public()["has_password"], False)
        self.assertIsNone(resolve_rtsp_credentials()[2])

    def test_username_single_char_masking(self):
        set_rtsp_source("rtsp://h/1", "a", None, None)
        self.assertEqual(get_rtsp_source_public()["username_masked"], "***")

    def test_malformed_userinfo_raises_generic_error_without_password(self):
        password = "s3cret"
        malformed = f"rtsp://alice:{password}@host／path"
        with self.assertRaises(RtspSourceError) as caught:
            normalize_credentials(malformed, None, None)
        self.assertEqual(str(caught.exception), "RTSP 地址格式无效")
        self.assertNotIn(password, str(caught.exception))

    def test_resolve_unconfigured_raises(self):
        with self.assertRaises(RtspSourceError):
            resolve_rtsp_credentials()


if __name__ == "__main__":
    unittest.main()
