from datetime import datetime, timedelta, timezone
import unittest

from schedule import BISHKEK, screen_fixtures, verify_sportsdb, verify_openliga
from schedule_public import verify_public


class ScheduleV331Test(unittest.TestCase):
    def setUp(self):
        self.kickoff = datetime(2026, 12, 4, 19, 30, tzinfo=timezone.utc)
        self.match = dict(id=1, competition={"code": "BL1"},
                          homeTeam={"name": "FC Bayern München", "shortName": "Bayern"},
                          awayTeam={"name": "SC Paderborn 07", "shortName": "Paderborn"},
                          utcDate=self.kickoff.isoformat(), status="TIMED")
        self.fixtures = [(self.match, self.kickoff)]

    def test_sportsdb_exact_utc_minute_order_and_league(self):
        event = dict(idLeague="4331", strHomeTeam="Bayern Munich",
                     strAwayTeam="Paderborn", strTimestamp="2026-12-04T20:30:59+01:00",
                     strStatus="NS")
        variations = (
            ({}, "verified"), ({"strStatus": "postponed"}, "inactive"),
            ({"strStatus": "suspended"}, "inactive"),
            ({"strTimestamp": "2026-12-04T19:29:59Z"}, "time_mismatch"),
            ({"strTimestamp": "2026-12-04"}, "unavailable"),
            ({"idLeague": "4399"}, "not_found"),
            ({"strHomeTeam": "Paderborn", "strAwayTeam": "Bayern Munich"}, "not_found"),
            ({"strHomeTeam": "Bayern Munich II"}, "not_found"),
        )
        for fields, expected in variations:
            with self.subTest(fields=fields):
                actual = verify_sportsdb(self.fixtures, lambda *_: [dict(event, **fields)])
                self.assertEqual(actual[1]["status"], expected)

    def test_primary_deduplication_and_conflicts(self):
        def reader(fixtures):
            return {m["id"]: {"status": "verified"} for m, _ in fixtures}

        now = self.kickoff - timedelta(hours=1)
        active, _, _ = screen_fixtures([self.match, dict(self.match)], now, reader)
        self.assertEqual(active, [self.match])
        for other in (dict(self.match, id=2), dict(self.match, status="CANCELLED"),
                      dict(self.match, utcDate=(self.kickoff+timedelta(days=3)).isoformat())):
            active, evidence, blocked = screen_fixtures([self.match, other], now, reader)
            self.assertEqual(active, [])
            self.assertTrue(blocked)
            self.assertTrue(all(e["status"] == "ambiguous" for e in evidence.values()))

    def test_source_scope_and_bishkek_rollover(self):
        self.assertEqual(self.kickoff.astimezone(BISHKEK).strftime("%d.%m %H:%M %z"),
                         "05.12 01:30 +0600")
        event = dict(team1={"teamName": "Bayern Munich"}, team2={"teamName": "Paderborn"},
                     matchDateTimeUTC=self.kickoff.isoformat(), matchIsFinished=False,
                     leagueShortcut="bl2", leagueSeason=2026)
        self.assertEqual(verify_openliga(self.fixtures, lambda *_: [event]), {})
        event["leagueShortcut"] = "bl1"
        self.assertEqual(verify_openliga(self.fixtures, lambda *_: [event])[1]["status"],
                         "kickoff_only")
        english = dict(self.match, competition={"code": "ELC"},
                       homeTeam={"name": "Coventry City"}, awayTeam={"name": "Hull City"})
        public = dict(tournamentId=190200, sportId=1, teamHome="Coventry City",
                      teamAway="Hull City", startsAt=self.kickoff.isoformat(), category="cancelled")
        fixtures = [(english, self.kickoff)]
        self.assertEqual(verify_public(fixtures, lambda *_: {"data": [public]})[1]["status"], "inactive")
        self.assertEqual(verify_public(fixtures, lambda *_: {"data": [dict(public, sportId=2)]}), {})
