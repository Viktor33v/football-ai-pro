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

    def test_terminal_espn_status_overrides_scheduled_name(self):
        match = {"id": 1, "competition": {"code": "PL"},
                 "homeTeam": {"name": "Arsenal"}, "awayTeam": {"name": "Chelsea"}}
        kickoff = datetime(2026, 11, 28, 15, tzinfo=timezone.utc)
        competitors = [{"homeAway": side, "team": {"displayName": match[side + "Team"]["name"]}}
                       for side in ("home", "away")]
        event = {"competitions": [{"date": kickoff.isoformat(), "competitors": competitors}]}
        for status in ({"name": "STATUS_SCHEDULED", "completed": True},
                       {"name": "STATUS_CANCELED"}, {"name": "STATUS_POSTPONED"}):
            event["status"] = {"type": status}
            result = verify([(match, kickoff)], reader=lambda *_: [event])
            self.assertEqual(result[1]["status"], "inactive")

    def test_primary_and_secondary_exclusions_also_block_csv_keys(self):
        from schedule import csv_schedule_key, screen_fixtures

        fixture = {"id": 1, "competition": {"code": "PL"}, "status": "CANCELLED",
                   "utcDate": "2026-11-28T15:00Z", "homeTeam": {"name": "Arsenal FC"},
                   "awayTeam": {"name": "Chelsea FC"}}
        now = datetime(2026, 11, 28, 14, tzinfo=timezone.utc)
        csv_row = {"league": "ENG_1_premier-league", "date": "2026-11-28",
                   "home": "Arsenal", "away": "Chelsea"}
        for status in ("CANCELLED", "FINISHED", "TIMED"):
            active, _, blocked = screen_fixtures([dict(fixture, status=status)], now,
                                                     verifier=lambda fixtures: {
                                                         match["id"]: {"status": "inactive"}
                                                         for match, _ in fixtures})
            self.assertEqual(active, [])
            self.assertEqual(blocked, [csv_schedule_key(csv_row)])

    def test_undetermined_cup_participant_does_not_abort_schedule(self):
        from schedule import screen_fixtures

        now = datetime(2026, 11, 28, 14, tzinfo=timezone.utc)
        match = {"id": 1, "competition": {"code": "PL"}, "status": "TIMED",
                 "utcDate": "2026-11-28T15:00Z", "homeTeam": {"name": "Arsenal"},
                 "awayTeam": {"name": "Chelsea"}}
        incomplete = dict(match, id=2, awayTeam={"id": None, "name": None})
        active, evidence, blocked = screen_fixtures(
            [incomplete, match], now,
            verifier=lambda fixtures: {fixture["id"]: {"status": "verified"} for fixture, _ in fixtures},
        )
        self.assertEqual(active, [match])
        self.assertEqual(evidence, {1: {"status": "verified"}})
        self.assertEqual(blocked, [])

    def test_broken_espn_response_keeps_fixture_unverified(self):
        from http.client import IncompleteRead

        match = {"id": 1, "competition": {"code": "PL"},
                 "homeTeam": {"name": "Arsenal"}, "awayTeam": {"name": "Chelsea"}}
        kickoff = datetime(2026, 11, 28, 15, tzinfo=timezone.utc)

        def truncated(*_):
            raise IncompleteRead(b"partial")

        for reader in (truncated, lambda *_: {"invalid": "shape"}):
            self.assertEqual(verify([(match, kickoff)], reader)[1]["status"], "unavailable")

    def test_openliga_confirms_and_can_veto_espn(self):
        from schedule import verify_independently, verify_openliga

        kickoff = datetime(2026, 11, 29, 14, 30, tzinfo=timezone.utc)
        match = {"id": 9, "competition": {"code": "BL1"},
                 "homeTeam": {"name": "SC Freiburg"}, "awayTeam": {"name": "RB Leipzig"}}
        event = {"matchDateTimeUTC": kickoff.isoformat(), "matchIsFinished": False,
                 "team1": {"teamName": "SC Freiburg"}, "team2": {"teamName": "RB Leipzig"}}
        fixtures = [(match, kickoff)]

        def reader(league, season):
            self.assertEqual((league, season), ("bl1", 2026))
            return [event]

        def openliga(items):
            return verify_openliga(items, reader)

        for espn_status, expected in (("not_found", "OpenLigaDB"), ("verified", "ESPN и OpenLigaDB")):
            result = verify_independently(fixtures, lambda _: {9: {"status": espn_status}}, openliga, lambda _: {})
            self.assertEqual(result[9], {"status": "verified" if espn_status == "verified" else "kickoff_only",
                                         "source": expected})
        event["matchIsFinished"] = True
        result = verify_independently(fixtures, lambda _: {9: {"status": "verified"}}, openliga, lambda _: {})
        self.assertEqual(result[9]["status"], "inactive")
        event["matchIsFinished"] = False
        result = verify_independently(fixtures, lambda _: {9: {"status": "time_mismatch"}}, openliga, lambda _: {})
        self.assertEqual(result[9]["status"], "time_mismatch")
