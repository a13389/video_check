import unittest

from video_checker.daily_windowing import suggest_next_window


TV = {
    "id": "b_tv", "name": "看电视", "kind": "continuous",
    "sampling_policy": {"segment_seconds": 15, "fps": 1, "max_segment_seconds": 300},
}
PHONE = {
    "id": "b_phone", "name": "打电话", "kind": "instant",
    "sampling_policy": {"segment_seconds": 5, "fps": 1, "max_segment_seconds": 5},
}


def hit(index, start, end, behavior_id="b_tv", confidence="high", status="success"):
    return {
        "window_id": f"w{index}", "start_offset": start, "end_offset": end,
        "status": status,
        "assessments": {behavior_id: {"found": True, "confidence": confidence}},
    }


class SuggestNextWindowTests(unittest.TestCase):
    def test_extend_continuous_window(self):
        observations = [hit(1, 0, 15), hit(2, 15, 30)]
        segment, fps = suggest_next_window(observations, [TV], 15, 1)
        self.assertGreater(segment, 15)
        self.assertLessEqual(segment, 300)
        self.assertLessEqual(segment * fps, 256)

    def test_reset_on_instant_hit(self):
        observations = [hit(1, 0, 15), hit(2, 15, 20, behavior_id="b_phone")]
        segment, fps = suggest_next_window(observations, [TV, PHONE], 15, 1)
        self.assertEqual(segment, 15)
        self.assertEqual(fps, 1)

    def test_reset_on_behavior_switch_and_error(self):
        tv2 = {
            "id": "b_study", "name": "看书", "kind": "continuous",
            "sampling_policy": {"segment_seconds": 15, "fps": 1, "max_segment_seconds": 300},
        }
        switched = [hit(1, 0, 15), hit(2, 15, 30, behavior_id="b_study")]
        self.assertEqual(suggest_next_window(switched, [TV, tv2], 15, 1), (15, 1))

        errored = [hit(1, 0, 15), hit(2, 15, 30, status="error")]
        self.assertEqual(suggest_next_window(errored, [TV], 15, 1), (15, 1))

    def test_reset_on_any_instant_or_open_hit_confidence(self):
        for kind in ("instant", "open_catchall"):
            with self.subTest(kind=kind):
                changed = {"id": "b_change", "name": "变化", "kind": kind}
                latest = hit(2, 15, 30)
                latest["assessments"]["b_change"] = {"found": True, "confidence": "low"}
                observations = [hit(1, 0, 15), latest]
                self.assertEqual(
                    suggest_next_window(observations, [TV, changed], 15, 1),
                    (15, 1),
                )

    def test_extended_window_lowers_fps_to_respect_frame_budget(self):
        long_windows = [
            {
                "window_id": "w1", "start_offset": 0, "end_offset": 240,
                "status": "success",
                "assessments": {"b_tv": {"found": True, "confidence": "high"}},
            },
            {
                "window_id": "w2", "start_offset": 240, "end_offset": 480,
                "status": "success",
                "assessments": {"b_tv": {"found": True, "confidence": "high"}},
            },
        ]
        segment, fps = suggest_next_window(long_windows, [TV], 15, 1)
        self.assertEqual(segment, 300)
        self.assertLess(fps, 1)
        self.assertLessEqual(segment * fps, 256)

    def test_extension_respects_strictest_stable_behavior_cap(self):
        study = {
            "id": "b_study", "name": "看书", "kind": "continuous",
            "sampling_policy": {"segment_seconds": 15, "fps": 1, "max_segment_seconds": 60},
        }
        observations = [
            {
                "window_id": "w1", "start_offset": 0, "end_offset": 240,
                "status": "success",
                "assessments": {
                    "b_tv": {"found": True, "confidence": "high"},
                    "b_study": {"found": True, "confidence": "high"},
                },
            },
            {
                "window_id": "w2", "start_offset": 240, "end_offset": 480,
                "status": "success",
                "assessments": {
                    "b_tv": {"found": True, "confidence": "high"},
                    "b_study": {"found": True, "confidence": "high"},
                },
            },
        ]
        # 共享窗口必须服从最严格上限，且不依赖行为排列顺序。
        self.assertEqual(suggest_next_window(observations, [TV, study], 15, 1), (60.0, 1.0))
        self.assertEqual(suggest_next_window(observations, [study, TV], 15, 1), (60.0, 1.0))

    def test_missing_cap_on_any_stable_behavior_keeps_base_window(self):
        no_cap = {
            "id": "b_nocap", "name": "无上限", "kind": "continuous",
            "sampling_policy": {"segment_seconds": 15, "fps": 1},
        }
        observations = [
            {
                "window_id": "w1", "start_offset": 0, "end_offset": 240,
                "status": "success",
                "assessments": {
                    "b_tv": {"found": True, "confidence": "high"},
                    "b_nocap": {"found": True, "confidence": "high"},
                },
            },
            {
                "window_id": "w2", "start_offset": 240, "end_offset": 480,
                "status": "success",
                "assessments": {
                    "b_tv": {"found": True, "confidence": "high"},
                    "b_nocap": {"found": True, "confidence": "high"},
                },
            },
        ]
        self.assertEqual(suggest_next_window(observations, [TV, no_cap], 15, 1), (15, 1))
        self.assertEqual(suggest_next_window(observations, [no_cap, TV], 15, 1), (15, 1))


if __name__ == "__main__":
    unittest.main()
