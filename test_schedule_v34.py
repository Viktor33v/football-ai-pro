from datetime import datetime, timedelta, timezone
from unittest import TestCase
from unittest.mock import patch
from urllib.error import HTTPError

from commands import fixture_key
from schedule import (same_kickoff_minute, verify_independently, verify_openliga,
                      verify_sportsdb)
from schedule_public import verify_public
from soccersapi import FreeSoccer


class ScheduleV34Tests(TestCase):
    kickoff = datetime(2026, 12, 8, 23, 45, tzinfo=timezone.utc)

    def setUp(self):
        self.match = dict(id=10, competition={"code": "ELC"}, utcDate=self.kickoff.isoformat(),
                          homeTeam={"name": "Burnley FC", "shortName": "Burnley"},
                          awayTeam={"name": "Preston North End FC", "shortName": "Preston"})
        self.fixtures = [(self.match, self.kickoff)]
        self.event = dict(idEvent="123", idLeague="4329", strSport="Soccer", strHomeTeam="Burnley",
                          strAwayTeam="Preston North End", strStatus="NS", strPostponed="no",
                          strTimestamp="2026-12-09T00:45:59+01:00")

    def test_raw_aliases_and_offset_independently_confirm_the_same_minute(self):
        for fields, status in (
            ({}, "verified"),
            ({"strTimestamp": "2026-12-08T23:45:00"}, "verified"),
            ({"strTimestamp": "2026-12-09T00:44:59+01:00"}, "time_mismatch"),
            ({"strTimestamp": "2026-12-09T00+01:00"}, "unavailable"),
            ({"strHomeTeam": "Burnley U21"}, "not_found"),
            ({"strAwayTeam": "Burnley"}, "not_found"),
            ({"idLeague": "4328"}, "not_found"),
            ({"strPostponed": "yes"}, "inactive"),
        ):
            with self.subTest(fields=fields):
                actual = verify_sportsdb(self.fixtures, lambda *_: [dict(self.event, **fields)])
                self.assertEqual(actual[10]["status"], status)
        self.assertFalse(same_kickoff_minute(self.kickoff, self.kickoff.replace(tzinfo=None)))

    def test_identical_provider_repeats_collapse_but_conflicts_and_distinct_ids_block(self):
        for fields, status in (({}, "verified"), ({"idEvent": "124"}, "ambiguous"),
                               ({"strPostponed": "yes"}, "ambiguous"),
                               ({"strTimestamp": "2026-12-09T01:45:00+01:00"}, "ambiguous")):
            with self.subTest(fields=fields):
                response = [self.event, dict(self.event, **fields)]
                actual = verify_sportsdb(self.fixtures, lambda *_: response)
                self.assertEqual(actual[10]["status"], status)

    def test_cached_adjacent_page_vetoes_stale_event_without_extra_request(self):
        tomorrow = self.kickoff + timedelta(hours=20)
        another = dict(self.match, id=11, homeTeam={"name": "Watford"})
        requests = []

        def read(day, league):
            requests.append((day, league))
            if day == self.kickoff.date():
                return [self.event]
            return [dict(self.event, strTimestamp=(self.kickoff + timedelta(hours=2)).isoformat())]

        fixtures = [*self.fixtures, (another, tomorrow)]
        result = verify_sportsdb(fixtures, read)
        self.assertEqual(result[10]["status"], "ambiguous")
        self.assertEqual(len(requests), 2)

    def test_sportsdb_distinguishes_capped_page_and_rate_limit(self):
        def limited(*_):
            raise HTTPError("https://example.com", 429, "rate limit", {}, None)

        full = [dict(self.event, idEvent=str(i), strHomeTeam="Watford") for i in range(3)]
        evidence = verify_sportsdb(self.fixtures, lambda *_: full)
        self.assertEqual(evidence[10]["reason"], "free_page_limit")
        tomorrow = self.kickoff + timedelta(days=1)
        stopped = verify_sportsdb([*self.fixtures, (dict(self.match, id=11), tomorrow)], limited)
        self.assertEqual([stopped[i]["reason"] for i in (10, 11)], ["http_429", "skipped_rate_limit"])

    def test_complete_public_pagination_required_after_duplicate_or_conflict(self):
        event = dict(id=123, tournamentId=190200, sportId=1, teamHome="Burnley",
                     teamAway="Preston North End", startsAt=self.kickoff.isoformat(), category="upcoming")

        for tail, expected in (
            ({"data": [dict(event)]}, "verified"),
            ({"data": [dict(event, category="cancelled")]}, "ambiguous"),
            ({"data": [], "nextCursor": "still-incomplete"}, None),
        ):
            with self.subTest(expected=expected):
                calls = []

                def read(tournament, day, limit, cursor=None):
                    calls.append((tournament, day, limit, cursor))
                    return tail if cursor else {"data": [event], "nextCursor": "second"}

                found = verify_public(self.fixtures, read)
                self.assertEqual(found.get(10, {}).get("status"), expected)
                self.assertEqual(calls, [(190200, self.kickoff.date(), 10, None),
                                         (190200, self.kickoff.date(), 10, "second")])

    def test_openliga_time_is_only_corroboration_and_cannot_clear_postponement(self):
        match = dict(self.match, competition={"code": "PL"})
        fixture = [(match, self.kickoff)]
        event = dict(matchID=4, leagueShortcut="pl", leagueSeason="2026",
                     team1={"teamName": "Burnley"}, team2={"teamName": "Preston North End"},
                     matchDateTimeUTC=self.kickoff.isoformat(), matchIsFinished=False)

        def openliga(items):
            return verify_openliga(items, lambda *_: [event, dict(event)])

        def sportsdb(items):
            return verify_sportsdb(items, lambda *_: [dict(self.event, idLeague="4328", strPostponed="yes")])

        self.assertEqual(openliga(fixture)[10]["status"], "kickoff_only")
        verdict = verify_independently(fixture, openliga=openliga, sportsdb=sportsdb,
                                       public=lambda _: {}, soccer=lambda _: {})
        self.assertEqual(verdict[10]["status"], "inactive")

    def test_soccersapi_schedule_keeps_status_and_uses_short_primary_name(self):
        with patch.dict("os.environ", SOCCERSAPI_FREE_KEY="mock", SOCCERSAPI_LEAGUES='{"ELC":10}'):
            soccer = FreeSoccer()
        event = dict(id=22, league={"id": 10}, time={"timestamp": int(self.kickoff.timestamp())},
                     teams={"home": {"name": "Burnley"}, "away": {"name": "Preston"}},
                     status_name="scheduled")
        duplicate = dict(event)
        with patch.object(soccer, "read", return_value=[event, duplicate]):
            self.assertEqual(soccer.verify(self.fixtures)[10]["status"], "verified")
            event["status_name"] = "suspended"
            self.assertEqual(soccer.verify(self.fixtures)[10]["status"], "ambiguous")
            duplicate["status_name"] = "suspended"
            self.assertEqual(soccer.verify(self.fixtures)[10]["status"], "inactive")

    def test_display_groups_the_same_id_at_equivalent_kickoff(self):
        first = dict(fixture_id=558503, competition="SA", home="ACF Fiorentina", away="Cagliari Calcio",
                     kickoff="2026-12-07T19:45:00+00:00")
        second = dict(first, home="Fiorentina", away="Cagliari", kickoff="2026-12-07T19:45:00Z")
        self.assertEqual(fixture_key(first), fixture_key(second))
        self.assertNotEqual(fixture_key(first), fixture_key(dict(second, fixture_id=14)))
