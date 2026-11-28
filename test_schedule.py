from datetime import datetime, timezone
import unittest

from schedule import verify


class ScheduleTests(unittest.TestCase):
    def test_confirmation_requires_unique_scheduled_match_at_same_time(self):
        match = {"id": 1, "competition": {"code": "PL"},
                 "homeTeam": {"name": "Manchester United FC"},
                 "awayTeam": {"name": "Brentford FC"}}
        kickoff = datetime(2026, 11, 28, 15, tzinfo=timezone.utc)
        event = {
            "status": {"type": {"name": "STATUS_SCHEDULED"}},
            "competitions": [{
                "date": "2026-11-28T15:00Z",
                "competitors": [
                    {"homeAway": "home", "team": {"displayName": "Manchester United FC"}},
                    {"homeAway": "away", "team": {"displayName": "Brentford FC"}},
                ],
            }],
        }
        for events, expected in (([event], "verified"), ([], "not_found"),
                                 ([event, event], "ambiguous")):
            with self.subTest(expected=expected):
                result = verify([(match, kickoff)], reader=lambda *_: events)
                self.assertEqual(result[1]["status"], expected)
        event["competitions"][0]["date"] = "2026-11-28T16:00Z"
        self.assertEqual(verify([(match, kickoff)], reader=lambda *_: [event])[1]["status"], "time_mismatch")
