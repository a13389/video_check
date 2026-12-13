import copy
import unittest
from datetime import datetime, timezone

from video_checker import timeline_events
from video_checker.timeline_events import (
    build_daily_summary,
    build_unknown_intervals,
    rebuild_session_items,
)


CONTINUOUS = {
    "id": "study", "version": 1, "name": "写作业", "kind": "continuous",
    "merge_gap_seconds": 30, "pair_window_seconds": 60, "group_gap_seconds": 120,
    "include_daily_summary": True,
}
INSTANT = {
    "id": "delivery", "version": 2, "name": "送达", "kind": "instant",
    "merge_gap_seconds": 30, "pair_window_seconds": 60, "group_gap_seconds": 120,
    "include_daily_summary": True,
}


def observation(index, start, end, classification="candidate", behavior_id="study", confidence="high"):
    if classification == "unknown":
        status = "error"
        assessment = {"found": False, "confidence": "error", "evidence": "请求失败"}
    elif classification == "review":
        status = "success"
        assessment = {"found": True, "confidence": "low", "evidence": "画面模糊"}
    else:
        status = "success"
        assessment = {
            "found": classification == "candidate",
            "confidence": confidence,
            "evidence": "看到行为" if classification == "candidate" else "未见行为",
        }
    return {
        "session_id": "session-1", "window_id": f"w{index}",
        "start_offset": start, "end_offset": end, "status": status,
        "assessments": {behavior_id: assessment},
        "error_type": "network" if status == "error" else "",
        "error_detail": "请求失败" if status == "error" else "",
    }


def events_for(observations, behavior=CONTINUOUS, final=True):
    return rebuild_session_items(observations, [behavior], final)


class ContinuousEventTests(unittest.TestCase):
    def test_adjacent_candidates_activate_and_noncandidate_gaps_prevent_activation(self):
        activated = events_for([
            observation(0, 0, 15), observation(1, 15, 30)
        ])
        self.assertEqual(len(activated), 1)
        self.assertEqual(activated[0]["record_type"], "event")
        self.assertEqual(activated[0]["coverage_seconds"], 30)
        self.assertEqual(activated[0]["effective_seconds"], 30)

        separated = events_for([
            observation(0, 0, 15), observation(1, 15, 30, "clear"),
            observation(2, 30, 45),
        ])
        self.assertEqual([item["record_type"] for item in separated], ["candidate", "candidate"])

    def test_active_event_bridges_clear_and_unknown_but_not_effective_time(self):
        for gap_type in ("clear", "unknown"):
            with self.subTest(gap_type=gap_type):
                result = events_for([
                    observation(0, 0, 15), observation(1, 15, 30),
                    observation(2, 30, 45, gap_type), observation(3, 45, 60),
                ])
                self.assertEqual(len(result), 1)
                self.assertEqual(result[0]["coverage_seconds"], 60)
                self.assertEqual(result[0]["effective_seconds"], 45)
                self.assertEqual(result[0]["has_unknown_gap"], gap_type == "unknown")

    def test_far_candidate_cannot_reuse_previous_event_tail(self):
        result = events_for([
            observation(0, 0, 15), observation(1, 15, 30),
            observation(2, 61, 76), observation(3, 76, 91),
        ])
        self.assertEqual(len(result), 2)
        self.assertTrue(all(item["record_type"] == "event" for item in result))
        self.assertEqual([item["source_window_ids"] for item in result], [["w0", "w1"], ["w2", "w3"]])

        single_tail = events_for([
            observation(0, 0, 15), observation(1, 15, 30), observation(2, 61, 76)
        ])
        self.assertEqual([item["record_type"] for item in single_tail], ["event", "candidate"])

    def test_ids_are_deterministic_for_sorted_and_unsorted_input(self):
        observations = [observation(0, 0, 15), observation(1, 15, 30)]
        first = events_for(observations)
        second = events_for(list(reversed(copy.deepcopy(observations))))
        self.assertEqual(first, second)
        self.assertEqual(first[0]["state"], "final")
        self.assertEqual(events_for(observations, final=False)[0]["state"], "provisional")

    def test_behaviors_are_rebuilt_independently(self):
        first = observation(0, 0, 15)
        first["assessments"]["delivery"] = {"found": True, "confidence": "high", "evidence": "包裹"}
        second = observation(1, 15, 30)
        second["assessments"]["delivery"] = {"found": False, "confidence": "high", "evidence": "无"}
        result = rebuild_session_items([first, second], [CONTINUOUS, INSTANT], True)
        self.assertEqual({item["behavior_id"] for item in result}, {"study", "delivery"})
        self.assertTrue(all(item["record_type"] == "event" for item in result))


class InstantAndSummaryTests(unittest.TestCase):
    def test_instant_thresholds_and_grouping(self):
        single_high = events_for([observation(0, 0, 15, behavior_id="delivery")], INSTANT)
        self.assertEqual(single_high[0]["record_type"], "event")
        self.assertEqual(single_high[0]["effective_seconds"], 0)

        paired = events_for([
            observation(0, 0, 15, behavior_id="delivery", confidence="medium"),
            observation(1, 60, 75, behavior_id="delivery", confidence="medium"),
        ], INSTANT)
        self.assertEqual([item["record_type"] for item in paired], ["event"])

        unpaired = events_for([
            observation(0, 0, 15, behavior_id="delivery", confidence="medium"),
            observation(1, 76, 91, behavior_id="delivery", confidence="medium"),
        ], INSTANT)
        self.assertEqual([item["record_type"] for item in unpaired], ["candidate", "candidate"])

        review = events_for([
            observation(0, 0, 15, "review", behavior_id="delivery")
        ], INSTANT)
        self.assertEqual(review[0]["record_type"], "candidate")

    def test_unknown_intervals_exclude_clear_and_unrun_time(self):
        observations = [
            observation(0, 0, 15), observation(1, 15, 30, "unknown"),
            observation(2, 30, 45, "clear"),
        ]
        unknown = build_unknown_intervals(observations, "study")
        self.assertEqual(len(unknown), 1)
        self.assertEqual((unknown[0]["start_offset"], unknown[0]["end_offset"]), (15, 30))
        self.assertEqual(sum(item["end_offset"] - item["start_offset"] for item in unknown), 15)

    def test_daily_summary_uses_requested_timezone_and_date(self):
        sessions = [
            {"id": "s1", "started_at": "2026-12-05T00:30:00+00:00", "behaviors": [CONTINUOUS]},
            {"id": "s2", "started_at": "2026-12-04T15:30:00+00:00", "behaviors": [CONTINUOUS]},
        ]
        observations = [
            {**observation(0, 0, 15), "session_id": "s1", "start_at": "2026-12-05T00:30:00+00:00", "end_at": "2026-12-05T00:30:15+00:00"},
            {**observation(1, 15, 30, "unknown"), "session_id": "s1", "start_at": "2026-12-05T00:30:15+00:00", "end_at": "2026-12-05T00:30:30+00:00"},
            {**observation(0, 0, 15), "session_id": "s2", "start_at": "2026-12-04T15:30:00+00:00", "end_at": "2026-12-04T15:30:15+00:00"},
            {**observation(1, 15, 30), "session_id": "s2", "start_at": "2026-12-04T15:30:15+00:00", "end_at": "2026-12-04T15:30:30+00:00"},
        ]
        events = events_for(observations[:2]) + [
            {**item, "session_id": "s2", "start_at": "2026-12-04T15:30:00+00:00", "end_at": "2026-12-04T15:30:30+00:00"}
            for item in events_for(observations[2:])
        ]
        shanghai = build_daily_summary(sessions, observations, events, "2026-12-05", "Asia/Shanghai")
        utc = build_daily_summary(sessions, observations, events, "2026-12-04", "UTC")
        self.assertEqual(shanghai["study"]["event_count"], 0)
        self.assertEqual(shanghai["study"]["effective_seconds"], 0)
        self.assertEqual(shanghai["study"]["unknown_seconds"], 15)
        self.assertEqual(utc["study"]["event_count"], 1)
        self.assertEqual(utc["study"]["effective_seconds"], 30)
        self.assertEqual(utc["study"]["unknown_seconds"], 0)

    def test_daily_summary_honors_behavior_snapshot_include_flag(self):
        excluded = {**CONTINUOUS, "id": "excluded", "include_daily_summary": False}
        sessions = [{
            "id": "session-1",
            "started_at": "2026-12-05T00:00:00+00:00",
            "ended_at": "2026-12-05T00:00:45+00:00",
            "behaviors": [CONTINUOUS, excluded],
        }]
        observations = []
        for index, classification in enumerate(("candidate", "candidate", "unknown")):
            item = observation(index, index * 15, (index + 1) * 15, classification)
            excluded_assessment = copy.deepcopy(item["assessments"]["study"])
            item["assessments"]["excluded"] = excluded_assessment
            item.update({
                "start_at": f"2026-12-05T00:00:{index * 15:02d}+00:00",
                "end_at": f"2026-12-05T00:00:{(index + 1) * 15:02d}+00:00",
            })
            observations.append(item)
        events = []
        for behavior in (CONTINUOUS, excluded):
            for item in events_for(observations, behavior):
                item.update({
                    "start_at": "2026-12-05T00:00:00+00:00",
                    "end_at": "2026-12-05T00:00:30+00:00",
                })
                events.append(item)

        summary = build_daily_summary(
            sessions, observations, events, "2026-12-05", "UTC"
        )

        self.assertEqual(summary["study"], {
            "event_count": 1, "effective_seconds": 30.0, "unknown_seconds": 15.0,
        })
        self.assertNotIn("excluded", summary)

    def test_daily_summary_splits_cross_midnight_event_and_unknown_time(self):
        sessions = [{
            "id": "session-1",
            "started_at": "2026-12-05T23:50:00+00:00",
            "ended_at": "2026-12-06T00:20:00+00:00",
            "behaviors": [CONTINUOUS],
        }]
        observations = [
            {
                **observation(0, 0, 600),
                "start_at": "2026-12-05T23:50:00+00:00",
                "end_at": "2026-12-06T00:00:00+00:00",
            },
            {
                **observation(1, 600, 1200),
                "start_at": "2026-12-06T00:00:00+00:00",
                "end_at": "2026-12-06T00:10:00+00:00",
            },
            {
                **observation(2, 1200, 1800, "unknown"),
                "start_at": "2026-12-06T00:10:00+00:00",
                "end_at": "2026-12-06T00:20:00+00:00",
            },
        ]
        events = events_for(observations)
        events[0].update({
            "start_at": "2026-12-05T23:50:00+00:00",
            "end_at": "2026-12-06T00:10:00+00:00",
        })

        previous_day = build_daily_summary(
            sessions, observations, events, "2026-12-05", "UTC"
        )
        next_day = build_daily_summary(
            sessions, observations, events, "2026-12-06", "UTC"
        )

        self.assertEqual(previous_day["study"], {
            "event_count": 1, "effective_seconds": 600.0, "unknown_seconds": 0.0,
        })
        self.assertEqual(next_day["study"], {
            "event_count": 1, "effective_seconds": 600.0, "unknown_seconds": 600.0,
        })

    def test_daily_summary_counts_open_catchall_effective_duration(self):
        catchall = {
            "id": "other", "version": 1, "name": "其他", "kind": "open_catchall",
            "merge_gap_seconds": 300, "pair_window_seconds": 60,
            "group_gap_seconds": 120, "include_daily_summary": True,
        }
        sessions = [{
            "id": "session-open", "started_at": "2026-12-05T23:50:00+00:00",
            "ended_at": "2026-12-06T00:10:00+00:00", "behaviors": [catchall],
        }]
        observations = []
        for index, (start_at, end_at) in enumerate((
            ("2026-12-05T23:50:00+00:00", "2026-12-06T00:00:00+00:00"),
            ("2026-12-06T00:00:00+00:00", "2026-12-06T00:10:00+00:00"),
        )):
            item = observation(index, index * 600, (index + 1) * 600, behavior_id="other")
            item.update({
                "session_id": "session-open", "start_at": start_at, "end_at": end_at,
            })
            item["assessments"]["other"]["description"] = "在整理房间"
            observations.append(item)
        events = events_for(observations, catchall)
        events[0].update({
            "session_id": "session-open",
            "start_at": "2026-12-05T23:50:00+00:00",
            "end_at": "2026-12-06T00:10:00+00:00",
        })

        previous_day = build_daily_summary(sessions, observations, events, "2026-12-05", "UTC")
        next_day = build_daily_summary(sessions, observations, events, "2026-12-06", "UTC")

        self.assertEqual(previous_day["other"], {
            "event_count": 1, "effective_seconds": 600.0, "unknown_seconds": 0.0,
        })
        self.assertEqual(next_day["other"], {
            "event_count": 1, "effective_seconds": 600.0, "unknown_seconds": 0.0,
        })

    def test_daily_summary_uses_elapsed_seconds_on_dst_day(self):
        day_bounds = getattr(timeline_events, "local_day_bounds", None)
        self.assertIsNotNone(day_bounds, "本地日边界必须按两个本地午夜转换到 UTC")
        self.assertEqual(day_bounds("2026-03-08", "America/New_York"), (
            datetime(2026, 3, 8, 5, 0, tzinfo=timezone.utc),
            datetime(2026, 3, 9, 4, 0, tzinfo=timezone.utc),
        ))
        sessions = [{
            "id": "session-1",
            "started_at": "2026-03-08T05:00:00+00:00",
            "ended_at": "2026-03-08T08:00:00+00:00",
            "behaviors": [CONTINUOUS],
        }]
        observations = [{
            **observation(0, 0, 14400, "unknown"),
            "start_at": "2026-03-08T05:00:00+00:00",
            "end_at": "2026-03-08T08:00:00+00:00",
        }]

        summary = build_daily_summary(
            sessions, observations, [], "2026-03-08", "America/New_York"
        )

        self.assertEqual(summary["study"]["unknown_seconds"], 10800.0)


class OpenCatchallTests(unittest.TestCase):
    CATCHALL = {
        "id": "b_other", "version": 1, "name": "其他", "kind": "open_catchall",
        "merge_gap_seconds": 300, "pair_window_seconds": 60, "group_gap_seconds": 120,
        "include_daily_summary": True,
    }

    @staticmethod
    def catchall_observation(index, start, end, description, confidence="high"):
        return {
            "session_id": "session-1", "window_id": f"w{index}",
            "start_offset": start, "end_offset": end, "status": "success",
            "assessments": {"b_other": {
                "found": True, "confidence": confidence,
                "evidence": "画面依据", "description": description,
            }},
            "error_type": "", "error_detail": "",
        }

    def test_open_catchall_creates_activity_events(self):
        observations = [self.catchall_observation(1, 0, 5, "人在书桌前写字")]
        items = rebuild_session_items(observations, [self.CATCHALL], final=True)
        events = [item for item in items if item["record_type"] == "event"]
        self.assertEqual(events[0]["activity"], "人在书桌前写字")

    def test_confirmed_candidates_partition(self):
        items = [
            {"record_type": "event"}, {"record_type": "candidate"},
            {"record_type": "event"},
        ]
        events, candidates = timeline_events.partition_confirmed_candidates(items)
        self.assertEqual(len(events), 2)
        self.assertEqual(len(candidates), 1)

    def test_open_catchall_merges_same_description_within_gap(self):
        observations = [
            self.catchall_observation(1, 0, 5, "在看书"),
            self.catchall_observation(2, 5, 10, "在看书"),
            self.catchall_observation(3, 10, 15, "在吃饭"),
        ]
        items = rebuild_session_items(observations, [self.CATCHALL], final=True)
        events = [item for item in items if item["record_type"] == "event"]
        self.assertEqual([item["activity"] for item in events], ["在看书", "在吃饭"])
        self.assertEqual(events[0]["coverage_seconds"], 10)
        self.assertEqual(events[0]["source_window_ids"], ["w1", "w2"])

    def test_open_catchall_events_count_effective_duration(self):
        observations = [
            self.catchall_observation(1, 0, 15, "在整理房间"),
            self.catchall_observation(2, 15, 30, "在整理房间"),
        ]
        items = rebuild_session_items(observations, [self.CATCHALL], final=True)
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]["record_type"], "event")
        self.assertEqual(items[0]["effective_seconds"], 30)

    def test_open_catchall_blank_description_uses_readable_fallback(self):
        cases = [
            ("看到有人整理桌面", {"display_label": "其他活动"}, "看到有人整理桌面"),
            ("", {"display_label": "其他活动"}, "其他活动"),
            (" \n ", {"display_label": "其他活动"}, "其他活动"),
            ("", {}, "其他"),
        ]
        for evidence, behavior_fields, expected in cases:
            with self.subTest(expected=expected):
                item = self.catchall_observation(1, 0, 15, "  ")
                item["assessments"]["b_other"]["evidence"] = evidence
                behavior = {**self.CATCHALL, **behavior_fields}
                result = rebuild_session_items([item], [behavior], final=True)
                self.assertEqual(result[0]["activity"], expected)

    def test_open_catchall_low_confidence_becomes_candidate(self):
        observations = [self.catchall_observation(1, 0, 5, "模糊画面", confidence="low")]
        items = rebuild_session_items(observations, [self.CATCHALL], final=True)
        self.assertEqual([item["record_type"] for item in items], ["candidate"])
        self.assertEqual(items[0]["activity"], "模糊画面")


if __name__ == "__main__":
    unittest.main()
