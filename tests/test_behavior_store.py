import copy
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from video_checker import behavior_store
from video_checker.behaviors import template_id


def valid_continuous_input():
    return {
        "name": "自定义作业",
        "kind": "continuous",
        "evidence_prompt": "人物在书桌前书写",
        "exclusions": "仅坐着不算",
        "enabled": True,
        "include_daily_summary": True,
        "merge_gap_seconds": 30,
        "pair_window_seconds": 60,
        "group_gap_seconds": 120,
    }


class BehaviorStoreTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp_dir.cleanup)
        self.database = Path(self.temp_dir.name, "timeline-test.db")
        database_patch = patch("video_checker.settings.DATABASE_PATH", self.database)
        database_patch.start()
        self.addCleanup(database_patch.stop)

    def test_default_templates_are_seeded_once(self):
        first = behavior_store.list_behaviors(include_inactive=True)
        second = behavior_store.list_behaviors(include_inactive=True)
        self.assertEqual(len(first), 8)
        self.assertEqual([item["id"] for item in first], [item["id"] for item in second])
        self.assertEqual(
            [item["name"] for item in first if item["default_selected"]],
            ["写作业", "吃饭", "看电视"],
        )
        self.assertTrue(all(item["validation_status"] == "unverified" for item in first))

    def test_seed_does_not_overwrite_user_edit(self):
        created = next(
            item for item in behavior_store.list_behaviors() if item["name"] == "写作业"
        )
        behavior_store.update_behavior(
            created["id"], {**valid_continuous_input(), "name": "晚间学习"}
        )
        behavior_store.initialize_default_behaviors()
        edited = next(
            item
            for item in behavior_store.list_behaviors()
            if item["id"] == created["id"]
        )
        self.assertEqual(edited["name"], "晚间学习")
        self.assertEqual(edited["version"], 2)

    def test_rejects_invalid_behavior_inputs(self):
        invalid_values = [
            ("name", ""),
            ("name", "x" * 51),
            ("evidence_prompt", ""),
            ("evidence_prompt", "x" * 1001),
            ("kind", "unknown"),
            ("merge_gap_seconds", 301),
            ("pair_window_seconds", 0),
            ("group_gap_seconds", 1801),
        ]
        for field, value in invalid_values:
            with self.subTest(field=field, value=value):
                payload = valid_continuous_input()
                payload[field] = value
                with self.assertRaises(behavior_store.BehaviorValidationError):
                    behavior_store.create_behavior(payload)

    def test_edit_copy_disable_and_load_snapshots(self):
        created = behavior_store.create_behavior(valid_continuous_input())
        updated = behavior_store.update_behavior(
            created["id"], {**valid_continuous_input(), "name": "新名称"}
        )
        copied = behavior_store.copy_behavior(created["id"])
        self.assertEqual(updated["version"], 2)
        self.assertEqual(copied["version"], 1)
        self.assertNotEqual(copied["id"], created["id"])
        self.assertFalse(copied["default_selected"])
        self.assertEqual(copied["name"], "新名称 副本")

        disabled = behavior_store.disable_behavior(created["id"])
        self.assertFalse(disabled["enabled"])
        self.assertNotIn(
            created["id"], [item["id"] for item in behavior_store.list_behaviors()]
        )
        snapshots = behavior_store.load_behavior_snapshots([copied["id"], created["id"]])
        self.assertEqual(snapshots[0]["id"], copied["id"])
        self.assertEqual(snapshots[1]["version"], 2)
        self.assertEqual(snapshots[1]["name"], "新名称")

    def test_enable_restores_disabled_behavior_without_version_or_default_change(self):
        created = next(
            item for item in behavior_store.list_behaviors() if item["default_selected"]
        )
        disabled = behavior_store.disable_behavior(created["id"])
        self.assertFalse(disabled["enabled"])
        self.assertFalse(disabled["default_selected"])

        enabled = behavior_store.enable_behavior(created["id"])

        self.assertTrue(enabled["enabled"])
        self.assertFalse(enabled["default_selected"])
        self.assertEqual(enabled["version"], created["version"])
        self.assertIn(
            created["id"], [item["id"] for item in behavior_store.list_behaviors()]
        )

    def test_enable_and_disable_are_idempotent_across_repeated_cycles(self):
        initial = next(
            item for item in behavior_store.list_behaviors() if item["default_selected"]
        )

        first = behavior_store.enable_behavior(initial["id"])
        second = behavior_store.enable_behavior(initial["id"])
        self.assertTrue(first["default_selected"])
        self.assertTrue(second["default_selected"])
        self.assertEqual(second["version"], initial["version"])

        for _ in range(2):
            disabled = behavior_store.disable_behavior(initial["id"])
            self.assertFalse(disabled["enabled"])
            self.assertFalse(disabled["default_selected"])
            self.assertEqual(disabled["version"], initial["version"])
            enabled = behavior_store.enable_behavior(initial["id"])
            self.assertTrue(enabled["enabled"])
            self.assertFalse(enabled["default_selected"])
            self.assertEqual(enabled["version"], initial["version"])

    def test_delete_rejects_referenced_behavior_and_deletes_unused(self):
        referenced = behavior_store.create_behavior(valid_continuous_input())
        unused_payload = valid_continuous_input()
        unused_payload["name"] = "未使用行为"
        unused = behavior_store.create_behavior(unused_payload)
        behavior_store.list_behaviors(include_inactive=True)
        with closing(sqlite3.connect(self.database)) as connection:
            with connection:
                connection.execute(
                    """
                    INSERT INTO detection_sessions (
                        id, source, started_at, timezone, segment_seconds, fps, workers,
                        status, provider, model, created_at, updated_at
                    ) VALUES (
                        'session-1', 'browser_camera', '2026-12-05T00:00:00+00:00',
                        'Asia/Shanghai', 15, 1, 1, 'completed', 'dashscope', 'test',
                        '2026-12-05T00:00:00+00:00', '2026-12-05T00:00:00+00:00'
                    )
                    """
                )
                connection.execute(
                    """
                    INSERT INTO session_behaviors (
                        session_id, behavior_id, behavior_version, position, snapshot_json
                    ) VALUES ('session-1', ?, 1, 0, '{}')
                    """,
                    (referenced["id"],),
                )
        with self.assertRaises(behavior_store.BehaviorConflictError):
            behavior_store.delete_behavior(referenced["id"])
        behavior_store.delete_behavior(unused["id"])
        self.assertNotIn(
            unused["id"],
            [item["id"] for item in behavior_store.list_behaviors(include_inactive=True)],
        )

    def test_missing_behavior_raises_not_found(self):
        with self.assertRaises(behavior_store.BehaviorNotFoundError):
            behavior_store.update_behavior("missing", valid_continuous_input())
        with self.assertRaises(behavior_store.BehaviorNotFoundError):
            behavior_store.enable_behavior("missing")

    def test_open_catchall_behavior_roundtrip(self):
        behavior = behavior_store.create_behavior({
            "name": "其他",
            "kind": "open_catchall",
            "evidence_prompt": "描述当前画面中的主要活动",
            "sampling_policy": {"segment_seconds": 15, "fps": 1, "max_segment_seconds": 300},
            "display_label": "其他活动",
        })
        self.assertEqual(behavior["kind"], "open_catchall")
        self.assertEqual(behavior["sampling_policy"]["max_segment_seconds"], 300)
        snapshot = behavior_store.load_behavior_snapshots([behavior["id"]])[0]
        self.assertEqual(snapshot["display_label"], "其他活动")

    def test_daily_templates_initialized(self):
        ids = behavior_store.get_enabled_behavior_ids()
        self.assertGreaterEqual(len(ids), 7)
        self.assertEqual(len(set(ids)), len(ids))

    def test_behavior_list_has_no_duplicate_names(self):
        behaviors = behavior_store.list_behaviors(include_inactive=True)
        names = [item["name"] for item in behaviors]
        self.assertEqual(len(names), 8)
        self.assertEqual(len(set(names)), len(names))

    def test_enabled_behavior_ids_default_to_eight_builtins(self):
        self.assertEqual(
            set(behavior_store.get_enabled_behavior_ids()),
            {
                template_id("homework"),
                template_id("eating"),
                template_id("watching_tv"),
                template_id("delivery"),
                template_id("daily_sleeping"),
                template_id("daily_delivery"),
                template_id("daily_phone_call"),
                template_id("daily_open_catchall"),
            },
        )

    def test_enabled_behavior_ids_include_custom_behaviors(self):
        custom = behavior_store.create_behavior(valid_continuous_input())
        self.assertIn(custom["id"], behavior_store.get_enabled_behavior_ids())

    def test_enabled_behavior_ids_exclude_disabled_and_retired(self):
        behavior_store.initialize_default_behaviors()
        behavior_store.disable_behavior(template_id("homework"))
        ids = behavior_store.get_enabled_behavior_ids()
        self.assertNotIn(template_id("homework"), ids)
        for retired_key in ("daily_reading", "daily_watching_tv", "daily_eating"):
            self.assertNotIn(template_id(retired_key), ids)

    def test_shared_templates_carry_daily_sampling_and_labels(self):
        behaviors = {item["id"]: item for item in behavior_store.list_behaviors()}
        homework = behaviors[template_id("homework")]
        self.assertEqual(homework["display_label"], "在桌子前看书/写作业")
        self.assertEqual(
            homework["sampling_policy"],
            {"segment_seconds": 15.0, "fps": 1.0, "max_segment_seconds": 600.0},
        )
        watching = behaviors[template_id("watching_tv")]
        self.assertEqual(watching["display_label"], "在看电视")
        self.assertEqual(watching["sampling_policy"]["max_segment_seconds"], 600.0)
        eating = behaviors[template_id("eating")]
        self.assertEqual(eating["display_label"], "在吃饭")
        self.assertEqual(eating["sampling_policy"]["max_segment_seconds"], 300.0)

    def test_initialize_retires_legacy_daily_duplicate_rows(self):
        behavior_store.list_behaviors(include_inactive=True)
        referenced_id = template_id("daily_reading")
        orphan_id = template_id("daily_watching_tv")
        now = "2026-12-09T00:00:00+00:00"
        with closing(sqlite3.connect(self.database)) as connection:
            with connection:
                connection.execute(
                    """
                    INSERT INTO detection_sessions (
                        id, source, started_at, timezone, segment_seconds, fps, workers,
                        status, provider, model, created_at, updated_at
                    ) VALUES (
                        'session-legacy', 'browser_camera', '2026-12-09T00:00:00+00:00',
                        'Asia/Shanghai', 15, 1, 1, 'completed', 'dashscope', 'test',
                        '2026-12-09T00:00:00+00:00', '2026-12-09T00:00:00+00:00'
                    )
                    """
                )
                for behavior_id, name, template_key in (
                    (referenced_id, "看书/写作业", "daily_reading"),
                    (orphan_id, "看电视", "daily_watching_tv"),
                ):
                    connection.execute(
                        """
                        INSERT INTO behavior_definitions (
                            id, version, name, kind, evidence_prompt, exclusions, enabled,
                            include_daily_summary, merge_gap_seconds, pair_window_seconds,
                            group_gap_seconds, sampling_policy_json, display_label,
                            template_key, default_selected,
                            validation_status, created_at, updated_at
                        ) VALUES (?, 1, ?, 'continuous', '判断依据', '', 1, 1, 300, 60, 120,
                                 '{}', ?, ?, 0, 'unverified', ?, ?)
                        """,
                        (behavior_id, name, name, template_key, now, now),
                    )
                connection.execute(
                    """
                    INSERT INTO session_behaviors (
                        session_id, behavior_id, behavior_version, position, snapshot_json
                    ) VALUES ('session-legacy', ?, 1, 0, '{}')
                    """,
                    (referenced_id,),
                )

        behavior_store.initialize_default_behaviors()

        visible = [item["id"] for item in behavior_store.list_behaviors(include_inactive=True)]
        self.assertNotIn(referenced_id, visible)
        self.assertNotIn(orphan_id, visible)
        snapshot = behavior_store.load_behavior_snapshots([referenced_id])[0]
        self.assertFalse(snapshot["enabled"])
        self.assertEqual(snapshot["name"], "看书/写作业")
        with closing(sqlite3.connect(self.database)) as connection:
            kept = connection.execute(
                "SELECT 1 FROM behavior_definitions WHERE id = ?", (orphan_id,)
            ).fetchone()
        self.assertIsNone(kept)

    def test_initialize_fills_pristine_legacy_shared_rows_only(self):
        behavior_store.list_behaviors(include_inactive=True)
        homework_id = template_id("homework")
        edited_id = template_id("eating")
        with closing(sqlite3.connect(self.database)) as connection:
            with connection:
                connection.execute(
                    """
                    UPDATE behavior_definitions
                    SET sampling_policy_json = '{}', display_label = name
                    WHERE id IN (?, ?)
                    """,
                    (homework_id, edited_id),
                )
                connection.execute(
                    "UPDATE behavior_definitions SET name = '晚间学习', "
                    "display_label = '晚间学习' WHERE id = ?",
                    (edited_id,),
                )

        behavior_store.initialize_default_behaviors()

        behaviors = {
            item["id"]: item for item in behavior_store.list_behaviors(include_inactive=True)
        }
        homework = behaviors[homework_id]
        self.assertEqual(homework["display_label"], "在桌子前看书/写作业")
        self.assertEqual(homework["sampling_policy"]["max_segment_seconds"], 600.0)
        edited = behaviors[edited_id]
        self.assertEqual(edited["name"], "晚间学习")
        self.assertEqual(edited["sampling_policy"], {})
        self.assertEqual(edited["display_label"], "晚间学习")

    def test_disabled_daily_template_excluded_from_daily_ids(self):
        ids = behavior_store.get_enabled_behavior_ids()
        behavior_store.disable_behavior(ids[0])
        remaining = behavior_store.get_enabled_behavior_ids()
        self.assertNotIn(ids[0], remaining)
        self.assertEqual(remaining, ids[1:])


if __name__ == "__main__":
    unittest.main()
