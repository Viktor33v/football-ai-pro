from datetime import date
import unittest
from unittest.mock import patch

from smart import collect_history


def finished(match_id, day, half=0):
    return {
        "id": match_id, "utcDate": day + "T12:00:00Z", "status": "FINISHED",
        "competition": {"code": "PL"},
        "score": {"fullTime": {"home": 2, "away": 0}, "halfTime": {"home": half, "away": 0}},
    }


class HistoryArchiveTests(unittest.TestCase):
    def test_keeps_known_scores_and_limits_only_training(self):
        today = date(2026, 11, 28)
        cache = {
            "1": finished(1, "2025-11-28"),
            "2": finished(2, "2025-11-27"),
            "3": finished(3, "2026-11-27"),
        }
        fresh = [finished(3, "2026-11-27", None), finished(4, "2026-11-27")]
        with patch("smart.api", side_effect=lambda path: {"matches": fresh if "dateTo=2026-11-27" in path else []}) as api:
            archive, training, coverage = collect_history(today, cache)
        self.assertEqual(api.call_count, 53)
        self.assertEqual(set(archive), {1, 2, 3, 4})
        self.assertEqual(set(training), {1, 3, 4})
        self.assertEqual(training[3], cache["3"])
        self.assertEqual(coverage["usable_from_api"], 1)
        self.assertEqual(coverage["usable_from_archive"], 2)
