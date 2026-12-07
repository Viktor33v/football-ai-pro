from model_versions import VERSION
from copy import deepcopy
from datetime import datetime, timedelta, timezone
from unittest import TestCase
from unittest.mock import patch

from bookmaker import attach_quotes
from forward28 import archive, settle
from model_versions import tag_legacy
from priced_audit import capture, minimum_profitable, strict_priced_journal, summary
from schedule import verify_independently, verify_sportsdb
from smart import reconcile_pending_results


class V32AuditTests(TestCase):
    def setUp(self):
        self.now = datetime(2026, 11, 30, 12, tzinfo=timezone.utc)
        self.kickoff = self.now + timedelta(hours=1)
        self.row = dict(fixture_id=73, market="Ф1 +1.5", home="Arsenal", away="Chelsea",
                        kickoff=self.kickoff.isoformat(), date=str(self.kickoff.date()),
                        competition="PL", p=.8, selected=True, group="goals",
                        schedule={"status": "verified"})
        self.match = dict(id=73, competition={"code": "PL"},
                          homeTeam={"name": "Arsenal"}, awayTeam={"name": "Chelsea"})

    def priced_rows(self, checked=None):
        event = dict(id="match", home_team="Arsenal", away_team="Chelsea",
                     commence_time=self.kickoff.isoformat(), sport_key="soccer_epl")
        offer = dict(key="alternate_spreads", last_update=self.now.isoformat(),
                     outcomes=[dict(name="Arsenal", point=1.5, price=1.5)])
        response = dict(event, bookmakers=[dict(key="book", markets=[offer])])
        audit = {}
        with patch.dict("os.environ", ODDS_API_KEY="dummy", ODDS_BOOKMAKER_KEY="book"):
            count = attach_quotes([self.row], self.now, lambda path, *_args, **params:
                                  response if params else [event], clock=lambda: checked or self.now,
                                  diagnostics=audit)
        return count, audit

    def test_pre_match_capture_is_immutable_and_uses_actual_receipt(self):
        observed = self.now + timedelta(seconds=12)
        self.assertEqual(self.priced_rows(observed)[0], 1)
        journal = archive({}, [self.row], self.now)
        entry = next(iter(journal.values()))
        capture(entry, self.row, observed, True)
        original = deepcopy(entry["priced_forecast"])
        self.row["bookmaker_quote"]["price"] = 1.6
        capture(entry, self.row, observed, True)
        self.assertEqual(entry["priced_forecast"], original)
        self.assertEqual(original["received_at"], observed.isoformat())
        self.assertEqual(original["provider_market_key"], "alternate_spreads")
        self.assertEqual(self.priced_rows(self.kickoff)[0], 0)

    def test_roi_requires_strict_quality_enough_settled_and_exact_kickoff(self):
        self.priced_rows()
        entry = next(iter(archive({}, [self.row], self.now).values()))
        capture(entry, self.row, self.now, True)
        entry.update(result=1, actual_kickoff=self.kickoff.isoformat())
        journal = {str(i): deepcopy(entry) for i in range(30)}
        for i, row in enumerate(journal.values()):
            row["fixture_id"] = i
        journal["0"]["actual_kickoff"] = (self.kickoff + timedelta(hours=1)).isoformat()
        metrics = summary(journal)[VERSION][self.row["market"]]
        self.assertEqual(metrics["settled"], 29)
        self.assertNotIn("roi", metrics)
        self.assertAlmostEqual(metrics["expected_roi"], .2)
        self.assertAlmostEqual(metrics["mean_break_even"], 1.25)
        journal["0"]["actual_kickoff"] = self.kickoff.isoformat()
        self.assertAlmostEqual(summary(journal)[VERSION][self.row["market"]]["roi"], .5)
        journal["0"]["priced_forecast"]["qualified"] = False
        self.assertNotIn("expected_roi", summary(journal)[VERSION][self.row["market"]])
        self.assertEqual(str(minimum_profitable(.8)), "1.26")

    def test_archived_low_price_does_not_count_as_qualified(self):
        self.priced_rows()
        entry = next(iter(archive({}, [self.row], self.now).values()))
        capture(entry, self.row, self.now, True)
        entry["priced_forecast"].update(price=1.19, p=.95, qualified=True)
        archive_rows = {"fixture": entry}
        self.assertEqual(summary(archive_rows)[VERSION][self.row["market"]]["qualified"], 0)
        self.assertFalse(strict_priced_journal(archive_rows)["fixture"]["priced_forecast"]["qualified"])
        self.assertTrue(entry["priced_forecast"]["qualified"])

    def test_handicap_settles_without_half_time_and_rejects_extra_time(self):
        journal = archive({}, [self.row, dict(self.row, market="ТБ 0.5 1Т")], self.now)
        result = dict(id=73, utcDate=self.kickoff.isoformat(), status="FINISHED",
                      score={"duration": "EXTRA_TIME", "fullTime": {"home": 1, "away": 2}})
        end = self.kickoff + timedelta(hours=3)
        self.assertEqual(settle(journal, {"73": result}, end), 0)
        result["score"]["duration"] = "REGULAR"
        self.assertEqual(settle(journal, {"73": result}, end), 1)
        records = {row["market"]: row for row in journal.values()}
        self.assertEqual(records["Ф1 +1.5"]["result"], 1)
        self.assertEqual(records["ТБ 0.5 1Т"]["settlement_issue"], "missing_half_score")

    def test_independent_fallback_cannot_override_existing_conflict(self):
        fixtures = [(self.match, self.kickoff)]
        event = dict(idLeague="4328", strHomeTeam="Arsenal", strAwayTeam="Chelsea",
                     strStatus="NS", strTimestamp=self.kickoff.replace(tzinfo=None).isoformat())
        fallback = lambda rows: verify_sportsdb(rows, lambda *args: [event])
        missing = lambda rows: {73: {"status": "not_found"}}
        conflicted = lambda rows: {73: {"status": "time_mismatch"}}
        self.assertEqual(verify_independently(fixtures, missing, lambda _: {}, fallback)[73]["status"], "verified")
        self.assertEqual(verify_independently(fixtures, conflicted, lambda _: {}, fallback)[73]["status"], "time_mismatch")
        event["strTimestamp"] = event["strTimestamp"][:10]
        self.assertEqual(fallback(fixtures)[73]["status"], "unavailable")

    def test_version_keys_and_targeted_lookup(self):
        legacy = {"a": {"created": "2026-11-28T19:00:00Z"},
                  "b": {"created": "2026-11-29T17:30:00Z"}, "c": {"model_version": "V32"}}
        tag_legacy(legacy)
        self.assertEqual([row["model_version"] for row in legacy.values()], ["V30", "V31", "V32"])
        journal = archive({}, [dict(self.row, model_version="V32"), self.row], self.now)
        self.assertEqual(len(journal), 2)
        results = {}
        fetched = dict(id=73, utcDate=self.kickoff.isoformat(), status="FINISHED",
                       score={"fullTime": {"home": 2, "away": 1}})
        calls = []
        def read(path):
            calls.append(path)
            return fetched
        reconcile_pending_results(self.kickoff + timedelta(hours=4), results, journal.values(), read)
        self.assertEqual(calls, ["matches/73"])
        self.assertEqual(results, {73: fetched})

    def test_unauthorized_scoreboard_is_not_called_and_exact_alias_is_scoped(self):
        from schedule import league_team_key

        with (patch.dict("os.environ", ESPN_SCOREBOARD_AUTHORIZED=""),
              patch("schedule.verify", side_effect=AssertionError("unexpected provider call"))):
            result = verify_independently([(self.match, self.kickoff)], openliga=lambda _: {},
                                          sportsdb=lambda _: {})
        self.assertEqual(result[73]["status"], "not_found")
        self.assertEqual(league_team_key("BSA", "CA Mineiro"), league_team_key("BSA", "Atlético-MG"))
        self.assertNotEqual(league_team_key("PL", "CA Mineiro"), league_team_key("PL", "Atlético-MG"))
