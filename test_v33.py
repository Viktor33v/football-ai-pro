from datetime import date, datetime, timedelta, timezone
from unittest import TestCase
from unittest.mock import patch

from bookmaker import attach_quotes
from calibration import available_days, validate_walk_forward
from commands import reconcile
from forward28 import report
from schedule_public import verify_public
from snapshot import settle_extra
from test_odds_quota import Ledger


class V33Tests(TestCase):
    now = datetime(2026, 11, 30, 12, tzinfo=timezone.utc)

    def test_one_featured_credit_covers_multiple_matches_and_exact_market_only(self):
        kickoff = self.now + timedelta(hours=1)
        rows = [dict(home=name, away="Chelsea", market="ТБ 2.5", competition="PL",
                     fixture_id=i, kickoff=kickoff.isoformat(), date=str(kickoff.date()), selected=True,
                     schedule={"status": "verified"}) for i, name in enumerate(("Arsenal", "Liverpool"), 1)]
        events = [dict(id=str(row["fixture_id"]), sport_key="soccer_epl",
                       home_team=row["home"], away_team=row["away"], commence_time=row["kickoff"]) for row in rows]
        calls = []
        ledger = Ledger()

        def read(path, key, **params):
            calls.append(path)
            if not params:
                return events, (0, 500, 0)
            if "eventIds" not in params:
                return dict(events[0], bookmakers=[]), (1, 499, 0)
            self.assertEqual(params["eventIds"], "1,2")
            self.assertEqual(params["markets"], "totals")
            book = dict(key="book", last_update=self.now.isoformat(),
                        markets=[dict(key="totals", last_update=self.now.isoformat(),
                                      outcomes=[dict(name="Over", point=2.5, price=1.8)])])
            return [dict(event, bookmakers=[book]) for event in events], (1, 499, 1)

        audit = {}
        with patch.dict("os.environ", ODDS_API_KEY="example", ODDS_BOOKMAKER_KEY="book", ODDS_MAX_EVENTS="1"):
            hits = attach_quotes(rows, self.now, reader=read, ledger=ledger, optimize=True, diagnostics=audit)
        self.assertEqual(hits, 2)
        self.assertEqual(audit["credits_charged"], 1)
        self.assertEqual(audit["events_checked"], 2)
        self.assertEqual([r["bookmaker_quote"]["source_event_id"] for r in rows], ["1", "2"])
        self.assertTrue(all(r["bookmaker_quote"]["updated_at_scope"] == "market" for r in rows))
        self.assertIn("soccer_epl/odds/", calls)

    def test_forward_shows_future_qualified_quote_without_faking_settlement(self):
        row = dict(kickoff=(self.now + timedelta(hours=1)).isoformat(),
                   created=self.now.isoformat(), model_version="V32", market="Ф1 +1.5",
                   priced_forecast={"qualified": True, "received_at": self.now.isoformat()}, result=None)
        output = report({"a": row}, self.now, "V32")
        self.assertIn("Будущие прогнозы: 1. С котировками: 1, прошли фильтры: 1.", output)
        self.assertIn("завершено 0", output)

    def test_day_release_and_calibration_selection_are_frozen_before_final(self):
        seen = []
        days = {"2026-11-26": [1], "2026-11-27": [2], "2026-11-28": [3]}
        at = [(day, list(seen)) for day, _ in available_days(days, seen.extend, date(2026, 11, 30))]
        self.assertEqual(at, [("2026-11-26", []), ("2026-11-27", []), ("2026-11-28", [1])])
        start = date(2025, 1, 1)
        rows = [(str(start + timedelta(days=i)), .55, .7, 1) for i in range(360)]
        transform, _, audit = validate_walk_forward(rows)
        changed = [(day, p, b, 0 if day >= audit["cutoff"] else y) for day, p, b, y in rows]
        new, _, after = validate_walk_forward(changed)
        self.assertEqual(transform(.55), new(.55))
        self.assertEqual(audit["tune_gain"], after["tune_gain"])
        self.assertNotEqual(audit["model"]["brier"], after["model"]["brier"])

    def test_independent_kickoff_can_link_csv_without_a_goal_forecast(self):
        kickoff = self.now + timedelta(days=1)
        fixture = dict(home="Arsenal", away="Chelsea", competition="PL", fixture_id=73,
                       date=str(kickoff.date()), kickoff=kickoff.isoformat(), schedule={"status": "verified"})
        row = dict(home="Arsenal", away="Chelsea", league="ENG_1_premier-league", date=str(kickoff.date()))
        self.assertEqual(reconcile([row], [fixture])[0]["fixture_id"], 73)
        self.assertNotIn("kickoff", reconcile([row], [fixture, dict(fixture, fixture_id=74)])[0])

    def test_public_schedule_rejects_incomplete_and_conflicting_matches(self):
        match = dict(id=5, competition={"code": "ELC"}, homeTeam={"name": "Coventry City"},
                     awayTeam={"name": "Hull City"})
        event = dict(tournamentId=190200, sportId=1, teamHome="Coventry City", teamAway="Hull City",
                     category="upcoming", startsAt=self.now.isoformat())
        fixtures = [(match, self.now)]
        self.assertEqual(verify_public(fixtures, lambda *_: {"data": [event]})[5]["status"], "verified")
        self.assertEqual(verify_public(fixtures, lambda *_: {"data": [event], "nextCursor": "x"}), {})
        event["category"] = "postponed"
        self.assertEqual(verify_public(fixtures, lambda *_: {"data": [event]})[5]["status"], "inactive")

    def test_extra_settlement_checks_actual_kickoff_and_source_agreement(self):
        kickoff = self.now - timedelta(days=1)
        entry = dict(home="Arsenal", away="Chelsea", date=str(kickoff.date()), fixture_id=73,
                     kickoff=kickoff.isoformat(), created=(kickoff-timedelta(hours=2)).isoformat(),
                     model_version="V33", competition="PL", group="corners", index=0)
        fixture = dict(status="FINISHED", utcDate=kickoff.isoformat(), score={
            "duration": "REGULAR", "fullTime": {"home": 2, "away": 0}})
        csv = {(entry["date"], "Arsenal", "Chelsea"): dict(home_corners="5", away_corners="4", ft_home="2", ft_away="0")}
        class Soccer:
            def match_stats(self, *_):
                return {"corners": (4, 4)}
        settler = Soccer()
        settle_extra(entry, csv, set(), {"73": fixture}, settler, self.now, "fixture_not_found")
        self.assertEqual(entry["settlement_issue"], "conflicting_stats")
        settler.match_stats = lambda *_: {"corners": (5, 4)}
        settle_extra(entry, {}, set(), {"73": fixture}, settler, self.now, "fixture_not_found")
        self.assertEqual((entry["result"], entry["result_source"]), (1, "SoccersAPI"))
        fixture["utcDate"] = (kickoff + timedelta(hours=1)).isoformat()
        settle_extra(entry, csv, set(), {"73": fixture}, settler, self.now, "fixture_not_found")
        self.assertEqual(entry["settlement_issue"], "unconfirmed_result_fixture")


    def test_deprecated_bookmaker_timestamp_cannot_replace_market_freshness(self):
        from bookmaker import extract_quote
        event = {"bookmakers": [{"key": "book", "last_update": self.now.isoformat(),
                 "markets": [{"key": "totals", "outcomes": [{"name": "Over", "point": 2.5, "price": 1.8}]}]}]}
        self.assertIsNone(extract_quote(event, "ТБ 2.5", "book", self.now, ["totals"]))

    def test_forward_does_not_count_rows_or_quotes_from_after_requested_time(self):
        future = (self.now+timedelta(hours=1)).isoformat()
        base = dict(kickoff=future, created=self.now.isoformat(), model_version="V33", market="Ф1 +1.5",
                    result=None, priced_forecast={"qualified":True, "received_at":future})
        after = dict(base, created=future)
        output = report({"known":base, "unknown":after}, self.now, "V33")
        self.assertIn("Будущие прогнозы: 1. С котировками: 0, прошли фильтры: 0.", output)
        historical = dict(base, kickoff=(self.now-timedelta(hours=1)).isoformat(),
                          created=(self.now-timedelta(hours=2)).isoformat(), result=1,
                          settled_at=future, p=.8)
        self.assertIn("завершено 0, ожидают 1", report({"past":historical}, self.now, "V33"))

    def test_extra_csv_score_must_match_primary_result_before_settlement(self):
        kickoff = self.now - timedelta(days=1)
        record = dict(home="Arsenal", away="Chelsea", date=str(kickoff.date()), fixture_id=73, index=0,
                      group="corners", model_version="V33", created=(kickoff-timedelta(hours=1)).isoformat(),
                      kickoff=kickoff.isoformat())
        fixture = dict(status="FINISHED", utcDate=kickoff.isoformat(), score={
            "duration":"REGULAR", "fullTime":{"home":1, "away":0}})
        csv = {(record["date"], "Arsenal", "Chelsea"): dict(ft_home="2", ft_away="0",
                                                           home_corners="5", away_corners="4")}
        settle_extra(record, csv, set(), {"73":fixture}, None, self.now, "fixture_not_found")
        self.assertEqual(record["settlement_issue"], "conflicting_regular_score")
        self.assertNotIn("result", record)

    def test_diagnostics_distinguish_market_freshness_side_line_and_price(self):
        from bookmaker import extract_quote
        now = self.now
        event = {"home_team":"A", "bookmakers":[{"key":"book","markets":[
            {"key":"spreads","last_update":now.isoformat(),"outcomes":[
                {"name":"B","point":1.5,"price":2},
                {"name":"A","point":2.5,"price":2},
                {"name":"A","point":1.5,"price":1},
            ]},
            {"key":"alternate_spreads","last_update":(now-timedelta(hours=1)).isoformat(),"outcomes":[]}
        ]}]}
        reasons = []
        self.assertIsNone(extract_quote(event, "Ф1 +1.5", "book", now, rejected=reasons))
        self.assertEqual(reasons, ["wrong_side", "wrong_line", "invalid_price", "stale_market_timestamp"])

    def test_prior_observed_special_market_gets_one_attempt_before_batches(self):
        from bookmaker import request_jobs
        fixtures = [(dict(competition="SA", fixture_id=123), [{"market":"Ф1 +1.5"}]),
                    (dict(competition="PL", fixture_id=124), [{"market":"ТБ 2.5"}])]
        jobs = list(request_jobs(fixtures, self.now, True, None,
                                 {("soccer_italy_serie_a", "alternate_spreads")}))
        self.assertEqual((jobs[0][0], jobs[0][2], jobs[0][3]),
                         ("soccer_italy_serie_a", ["alternate_spreads"], False))
        self.assertTrue(any(job[3] for job in jobs[1:]))

    def test_discovery_preserves_order_unique_identity_and_utc_minute(self):
        from bookmaker import discover_event
        fixture = dict(competition="PL", home="Arsenal FC", away="Chelsea FC",
                       kickoff="2026-12-02T01:00:00+00:00")
        event = dict(id="event", home_team="Arsenal", away_team="Chelsea",
                     commence_time="2026-12-02T07:00:42+06:00")
        self.assertEqual(discover_event(fixture, [event]), (event, None))
        self.assertEqual(discover_event(fixture, [event, dict(event, id="other")]),
                         (None, "discovery_ambiguous_event"))
        self.assertEqual(discover_event(fixture, [dict(event, commence_time="2026-12-02T07:01:00+06:00")]),
                         (None, "discovery_kickoff_mismatch"))
        self.assertEqual(discover_event(fixture, [dict(event, home_team="Chelsea", away_team="Arsenal")]),
                         (None, "discovery_teams_not_found"))

    def test_priority_budget_explores_both_alternate_line_families(self):
        from bookmaker import request_jobs
        fixtures = [(dict(competition="SA", fixture_id=123), [{"market": "Ф1 +1.5"}]),
                    (dict(competition="PL", fixture_id=124), [{"market": "ТБ 0.5 1Т"}]),
                    (dict(competition="PD", fixture_id=125), [{"market": "ТБ 2.5"}])]
        jobs = list(request_jobs(fixtures, self.now, True, None))
        self.assertEqual({job[2][0] for job in jobs[:3]},
                         {"alternate_spreads", "alternate_totals_h1", "spreads"})
        self.assertTrue(jobs[0][3])

    def test_alternate_first_half_requires_exact_period_side_and_line(self):
        from bookmaker import extract_quote
        market = dict(key="alternate_totals_h1", last_update=self.now.isoformat(),
                      outcomes=[{"name": "Over", "point": .5, "price": 1.9}])
        event = {"bookmakers": [{"key": "pinnacle", "markets": [market]}]}
        quote = extract_quote(event, "ТБ 0.5 1Т", "pinnacle", self.now,
                              requested=["alternate_totals_h1"])
        self.assertEqual(quote["price"], 1.9)
        for changes in (dict(key="alternate_totals"),
                        dict(outcomes=[{"name": "Under", "point": .5, "price": 1.9}]),
                        dict(outcomes=[{"name": "Over", "point": 1.5, "price": 1.9}])):
            event["bookmakers"][0]["markets"] = [dict(market, **changes)]
            self.assertIsNone(extract_quote(event, "ТБ 0.5 1Т", "pinnacle", self.now,
                                            requested=["alternate_totals_h1"]))

    def test_provider_team_aliases_are_league_scoped_and_keep_squad_suffix(self):
        from bookmaker import discover_event
        fixture = dict(competition="PL", home="Wolverhampton Wanderers FC", away="A.F.C. Bournemouth",
                       kickoff="2026-12-02T01:00:00+00:00")
        event = dict(id="event", home_team="Wolves", away_team="Bournemouth",
                     commence_time=fixture["kickoff"])
        self.assertEqual(discover_event(fixture, [event]), (event, None))
        self.assertIsNone(discover_event(dict(fixture, competition="ELC"), [event])[0])
        self.assertIsNone(discover_event(fixture, [dict(event, away_team="Bournemouth U21")])[0])

    def test_official_short_names_keep_ambiguity_and_time_checks(self):
        from bookmaker import discover_event
        fixture = dict(competition="BL1", home="Borussia Mönchengladbach", away="1. FC Köln",
                       home_short="M'gladbach", away_short="Cologne",
                       kickoff="2026-12-02T01:00:00+00:00")
        event = dict(id="event", home_team="M'gladbach", away_team="Cologne",
                     commence_time=fixture["kickoff"])
        self.assertEqual(discover_event(fixture, [event]), (event, None))
        self.assertEqual(discover_event(fixture, [event, dict(event, id="other")]),
                         (None, "discovery_ambiguous_event"))
        self.assertIsNone(discover_event(fixture, [dict(event, commence_time="2026-12-02T01:01:00Z")])[0])

    def test_alternate_audit_retries_discovery_and_stays_in_one_credit_group(self):
        kickoff = (self.now + timedelta(hours=1)).isoformat()
        rows = [dict(fixture_id=i, home=home, away="Chelsea", competition="PL",
                     kickoff=kickoff, date=kickoff[:10], selected=True, market="Ф1 +1.5",
                     schedule={"status": "verified"}) for i, home in enumerate(("Absent", "Arsenal"), 1)]
        event = dict(id="event", home_team="Arsenal", away_team="Chelsea",
                     sport_key="soccer_epl", commence_time=kickoff)
        calls = []
        used = 0

        def reader(path, token, **params):
            nonlocal used
            if not params:
                return [event], (used, 500-used, 0)
            calls.append(params)
            used += 1
            if params["markets"] == "spreads":
                return [dict(event, bookmakers=[])], (used, 500-used, 1)
            book = dict(key="marathonbet", markets=[
                dict(key="alternate_spreads", last_update=self.now.isoformat(),
                     outcomes=[dict(name="Arsenal", point=1.5, price=1.9)])])
            return dict(event, bookmakers=[book]), (used, 500-used, 1)

        details, audit = [], {}
        with patch.dict("os.environ", ODDS_API_KEY="example", ODDS_BOOKMAKER_KEY="pinnacle",
                        ODDS_COMPARE_ALTERNATES="1", ODDS_MAX_EVENTS="2"):
            count = attach_quotes(rows, self.now, reader=reader, ledger=Ledger(), optimize=True,
                                  diagnostics=audit, details=details)
        self.assertEqual(count, 0)  # Comparison quotes do not enter the production archive.
        self.assertEqual(used, 2)
        self.assertLessEqual(len(calls[-1]["bookmakers"].split(",")), 10)
        self.assertEqual([entry["bookmaker"] for entry in audit["alternate_bookmakers"] if entry["exact"]],
                         ["marathonbet"])
        self.assertTrue(any(r.get("provider_teams_at_kickoff") for r in details))

    def test_saved_bundesliga_team_variants_resolve_without_relaxing_time(self):
        from bookmaker import discover_event
        kickoff = "2026-12-05T14:30:00Z"
        for primary, provider in (("1. FSV Mainz 05", "FSV Mainz 05"),
                                  ("1. FC Union Berlin", "Union Berlin"),
                                  ("Bayer 04 Leverkusen", "Bayer Leverkusen")):
            with self.subTest(primary=primary):
                fixture = dict(competition="BL1", home=primary, away="Hamburger SV", kickoff=kickoff)
                event = dict(home_team=provider, away_team="Hamburger SV", commence_time=kickoff)
                self.assertEqual(discover_event(fixture, [event]), (event, None))
                self.assertIsNone(discover_event(fixture, [dict(event, commence_time="2026-12-05T14:31:00Z")])[0])
                self.assertIsNone(discover_event(dict(fixture, competition="ELC"), [event])[0])

    def test_saved_eredivisie_team_variants_keep_exact_event_identity(self):
        from bookmaker import discover_event
        kickoff = "2026-12-05T20:00:00Z"
        for home, away, other_home, other_away in (
                ("AZ", "PSV", "AZ Alkmaar", "PSV Eindhoven"),
                ("Fortuna Sittard", "PEC Zwolle", "Fortuna Sittard", "FC Zwolle")):
            fixture = dict(competition="DED", home=home, away=away, kickoff=kickoff)
            event = dict(home_team=other_home, away_team=other_away, commence_time=kickoff)
            self.assertEqual(discover_event(fixture, [event]), (event, None))
            self.assertIsNone(discover_event(fixture, [event, dict(event, id="duplicate")])[0])

    def test_working_quotes_use_exact_fallback_after_schedule_and_quality(self):
        from commands import shortlist_candidates
        kickoff = (self.now + timedelta(hours=1)).isoformat()
        supported = dict(home="Arsenal", away="Chelsea", market="Ф1 +1.5", competition="PL",
                         fixture_id=1, kickoff=kickoff, date=kickoff[:10], selected=True, p=.82,
                         sample=[20, 20], schedule={"status": "verified"})
        rows = [supported, dict(supported, fixture_id=2, home="Liverpool", p=.32),
                dict(supported, fixture_id=3, home="Fulham", schedule={"status": "not_found"})]
        event = dict(id="match", sport_key="soccer_epl", home_team="Arsenal",
                     away_team="Chelsea", commence_time=kickoff)
        calls = []

        def reader(path, token, **params):
            if not params:
                return [event], (0, 500, 0)
            calls.append(params)
            self.assertEqual(params["eventIds"], "match")
            self.assertLessEqual(len(params["bookmakers"].split(",")), 10)
            self.assertIn("pinnacle", params["bookmakers"])
            self.assertIn("onexbet", params["bookmakers"])
            line = dict(key="spreads", last_update=self.now.isoformat(),
                        outcomes=[dict(name="Arsenal", point=1.5, price=1.85)])
            rejected = dict(line, outcomes=[dict(name="Arsenal", point=2.5, price=1.95)])
            books = [dict(key="pinnacle", markets=[rejected]), dict(key="onexbet", markets=[line])]
            return [dict(event, bookmakers=books)], (1, 499, 1)

        snapshot = {"rows": rows, "diagnostics": {"Ф1 +1.5": {"n": 200, "model": .21, "baseline": .24}},
                    "calibration": {"markets": {"Ф1 +1.5": [(.8, y) for y in [1]*240+[0]*60]}}}
        before, _, market = shortlist_candidates(snapshot, self.now)
        self.assertEqual(len(before), 0)
        self.assertEqual(market["Ф1 +1.5"]["market_only"], 2)
        details = []
        with patch.dict("os.environ", ODDS_API_KEY="example", ODDS_BOOKMAKER_KEY="pinnacle",
                        ODDS_WORKING_COMPARISON="1", ODDS_MAX_EVENTS="1"):
            self.assertEqual(attach_quotes(rows, self.now, reader=reader, ledger=Ledger(), optimize=True,
                                           quality=lambda row: row["p"] >= .65, details=details), 1)
        self.assertEqual(len(calls), 1)
        self.assertEqual(supported["bookmaker_quote"]["bookmaker_key"], "onexbet")
        self.assertEqual(len(shortlist_candidates(snapshot, self.now)[0]), 1)

    def test_schedule_short_names_keep_time_and_ambiguity_checks(self):
        from schedule import verify_openliga
        kickoff = self.now + timedelta(hours=1)
        match = dict(id=8, competition={"code":"PL"},
                     homeTeam={"name":"Wolverhampton Wanderers FC","shortName":"Wolves"},
                     awayTeam={"name":"Newcastle United FC","shortName":"Newcastle"})
        event = dict(team1={"teamName":"Wolves"}, team2={"teamName":"Newcastle"},
                     matchIsFinished=False, matchDateTimeUTC=kickoff.isoformat())
        def status(events):
            return verify_openliga([(match, kickoff)], lambda *_: events)[8]["status"]
        self.assertEqual(status([event]), "kickoff_only")
        self.assertEqual(status([event, event]), "ambiguous")
        self.assertEqual(status([dict(event, matchDateTimeUTC=(kickoff+timedelta(minutes=1)).isoformat())]),
                         "time_mismatch")
