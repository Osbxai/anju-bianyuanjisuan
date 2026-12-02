"""Scoring regressions: missed/unknown falls must not disappear from denominators."""

import unittest

from scripts.benchmark_videos import fall_intervals, metrics, tags


def result(truth, alarms, unknown=0, samples=10, seconds=30):
    return {
        "targetFall": truth,
        "alarmSeconds": alarms,
        "unknownSamples": unknown,
        "sampleCount": samples,
        "durationSeconds": seconds,
    }


class VideoBenchmarkTests(unittest.TestCase):
    def test_author_timing_wording_and_parenthesis_variants(self):
        for text, expected in [
            ("Fall (FW)[0 to 3]", [[0, 3]]),
            ("Falling (BW[5.9 to 10]; Walking[0 to 1.3]", [[5.9, 10]]),
            ("Sitting[0 to 3]", []),
        ]:
            self.assertEqual(fall_intervals(text), expected)

    def test_confusion_and_event_denominators_differ(self):
        score = metrics(
            [result(True, [4]), result(True, []), result(False, [1, 8]), result(False, [])]
        )
        self.assertEqual([score[k] for k in ("TP", "FP", "TN", "FN")], [1, 1, 1, 1])
        self.assertEqual(score["recall"], 0.5)
        self.assertEqual(score["precision"], 0.5)
        self.assertEqual(score["f1"], 0.5)
        self.assertEqual(score["negativeAlarmEvents"], 2)
        self.assertEqual(score["negativeVideoMinutes"], 1)
        self.assertEqual(score["falseAlarmEventsPerNegativeMinute"], 2)

    def test_all_unknown_fall_is_still_missed(self):
        score = metrics([result(True, [], unknown=10)])
        self.assertEqual(score["FN"], 1)
        self.assertEqual(score["recall"], 0)
        self.assertEqual(score["unknownSampleFraction"], 1)
        self.assertEqual(score["fullyUnknownClips"], 1)
        self.assertIsNone(score["precision"])

    def test_undefined_denominators_are_null(self):
        score = metrics([])
        for key in (
            "recall",
            "precision",
            "f1",
            "falsePositiveRate",
            "falseAlarmEventsPerNegativeMinute",
            "unknownSampleFraction",
        ):
            self.assertIsNone(score[key])

    def test_no_alarm_on_unknown_negative_is_not_evidence_of_visibility(self):
        score = metrics([result(False, [], unknown=10)])
        self.assertEqual(score["TN"], 1)
        self.assertEqual(score["fullyUnknownClips"], 1)
        self.assertEqual(score["unknownSampleFraction"], 1)

    def test_semantic_tags_do_not_relabel_sleep_as_fall(self):
        self.assertIn("lying_down", tags({"Description": "Sleeping on bed"}, False))
        self.assertNotIn("fall", tags({"Description": "Sleeping on bed"}, False))
        self.assertIn("picking_or_bending", tags({"Description": "Forward bend exercise"}, False))
        self.assertIn("partial_visibility", tags({"Description": "Head not visible"}, True))


if __name__ == "__main__":
    unittest.main()
