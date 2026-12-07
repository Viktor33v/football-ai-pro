from copy import deepcopy
from datetime import datetime, timedelta, timezone
from unittest import TestCase
from unittest.mock import patch

import commands
from bookmaker import attach_quotes, current_quote


class BookmakerTests(TestCase):
    def setUp(self):
        self.now = datetime.now(timezone.utc)
        kickoff = self.now + timedelta(hours=3)
        self.row = dict(home="Paris Saint-Germain FC", away="FC Lorient",
                        competition="FL1", market="Ф1 +1.5", p=.943, sample=[20, 20],
                        date=kickoff.date().isoformat(), kickoff=kickoff.isoformat(),
                        fixture_id=1, selected=True, group="goals", schedule={"status": "verified"})
        self.event = dict(id="psg-lorient", home_team=self.row["home"],
                          away_team=self.row["away"], commence_time=self.row["kickoff"])
        self.response = dict(self.event, bookmakers=[dict(key="test_book", title="Test Book", markets=[
            dict(key="alternate_spreads", last_update=self.now.isoformat(), outcomes=[
                dict(name=self.row["away"], point=1.5, price=1.91),
                dict(name=self.row["home"], point=-1.5, price=2.1),
            ])
        ])])

    def attach(self):
        def provider(path, key, **params):
            if not params:
                return [self.event]
            self.assertEqual(params["bookmakers"], "test_book")
            return self.response

        with patch.dict("os.environ", ODDS_API_KEY="test-key", ODDS_BOOKMAKER_KEY="test_book"):
            return attach_quotes([self.row], self.now, provider)

    def test_psg_math_only_when_the_exact_line_is_missing(self):
        self.assertEqual(self.attach(), 0)
        snapshot = {"created": self.now.isoformat(), "rows": [self.row],
                    "diagnostics": {"Ф1 +1.5": {"n": 200, "model": .18, "baseline": .2}}}
        with patch.object(commands, "local_load", return_value=snapshot):
            output = commands.answer("Фора")
            self.assertIn("94.3%", output)
            self.assertIn("линия и коэффициент не подтверждены", output)
            self.assertNotIn("ПСЖ", commands.shortlist())
        self.assertFalse(commands.eligible(self.row, snapshot))

    def test_exact_fresh_offer_uses_the_reported_price_and_expires(self):
        market = self.response["bookmakers"][0]["markets"][0]
        market["outcomes"].append(dict(name=self.row["home"], point=1.5, price=1.17))
        self.assertEqual(self.attach(), 1)
        self.assertEqual(current_quote(self.row, self.now)["price"], 1.17)
        quote = self.row["bookmaker_quote"]
        self.assertEqual((quote["fixture_id"], quote["source_event_id"], quote["side"], quote["line"]),
                         (1, "psg-lorient", "home_team", 1.5))
        self.assertEqual((quote["provider_kickoff"], quote["provider_sport_key"]),
                         (self.event["commence_time"], "soccer_france_ligue_one"))
        self.assertEqual((quote["provider_home"], quote["provider_away"], quote["provider_outcome"]),
                         (self.event["home_team"], self.event["away_team"], self.event["home_team"]))
        from priced_audit import capture
        entry = {"created": self.now.isoformat(), "result": None}
        capture(entry, self.row, self.now, True)
        self.assertEqual(entry["priced_forecast"], dict(quote, p=.943, qualified=False))
        quote["price"] = 1.25
        capture(entry, self.row, self.now, True)
        self.assertEqual(entry["priced_forecast"]["price"], 1.17)
        self.assertIsNone(current_quote(self.row, self.now + timedelta(minutes=31)))
        self.assertIsNone(current_quote(self.row, self.now, "Ф1 -1.5"))
        snapshot = {"diagnostics": {"Ф1 +1.5": {"n": 200, "model": .18, "baseline": .2}}}
        snapshot.update(created=self.now.isoformat(),
                        calibration={"markets": {"Ф1 +1.5": [(.8, y) for y in [1]*240+[0]*60]}})
        self.assertTrue(commands.eligible(self.row, snapshot))
        self.row["sample"] = [1, 20]
        self.assertFalse(commands.eligible(self.row, snapshot))

    def test_different_bookmaker_or_moved_kickoff_cannot_confirm(self):
        self.response["bookmakers"][0]["markets"][0]["outcomes"].append(
            dict(name=self.row["home"], point=1.5, price=1.17))
        original = deepcopy(self.response)
        self.response["bookmakers"][0]["key"] = "other"
        self.assertEqual(self.attach(), 0)
        self.response = original
        self.response["commence_time"] = (self.now + timedelta(hours=4)).isoformat()
        self.assertEqual(self.attach(), 0)

    def test_targeted_btts_quote_does_not_admit_league_baseline(self):
        self.row.update(market="Обе забьют", selected=False, btts_source="league")
        self.response["bookmakers"][0]["markets"] = [
            dict(key="btts", last_update=self.now.isoformat(),
                 outcomes=[dict(name="Yes", price=1.91)])
        ]
        requested = []

        def provider(path, key, **params):
            if not params:
                return [self.event]
            requested.append(params["markets"])
            return self.response

        with patch.dict("os.environ", ODDS_API_KEY="test-key", ODDS_BOOKMAKER_KEY="test_book"):
            self.assertEqual(attach_quotes([self.row], self.now, provider, audit_key="btts",
                                           credit_limit=1), 1)
        self.assertEqual(requested, ["btts"])
        snapshot = {"diagnostics": {"Обе забьют": {"n": 200, "model": .18, "baseline": .2}}}
        self.assertEqual(set(commands.rejection_reasons(self.row, snapshot, self.now)), {"quality"})

    def test_without_configuration_no_provider_call_is_made(self):
        with patch.dict("os.environ", ODDS_API_KEY="", ODDS_BOOKMAKER_KEY=""):
            self.assertEqual(attach_quotes([self.row], self.now, lambda *_: self.fail()), 0)

    def test_wrong_period_and_conflicting_prices_are_rejected(self):
        self.row["market"] = "ТБ 0.5 1Т"
        self.response["bookmakers"][0]["markets"] = [
            dict(key="totals", last_update=self.now.isoformat(),
                 outcomes=[dict(name="Over", point=.5, price=1.6)])
        ]
        self.assertEqual(self.attach(), 0)
        offer = self.response["bookmakers"][0]["markets"][0]
        offer["key"] = "totals_h1"
        offer["outcomes"].append(dict(name="Over", point=.5, price=1.65))
        self.assertEqual(self.attach(), 0)

    def test_schedule_quality_and_market_rejections_are_independent(self):
        snapshot = {"diagnostics": {"Ф1 +1.5": {"n": 200, "model": .18, "baseline": .2}}}
        self.row["schedule"] = {"status": "unavailable"}
        self.row["sample"] = [2, 20]
        self.assertEqual(set(commands.rejection_reasons(self.row, snapshot, self.now)),
                         {"schedule", "quality", "market"})
        self.row["schedule"] = {"status": "verified"}
        self.row["sample"] = [20, 20]
        self.assertEqual(set(commands.rejection_reasons(self.row, snapshot, self.now)), {"market"})

    def test_strict_rejection_categories_individually_block_valid_rows(self):
        self.response["bookmakers"][0]["markets"][0]["outcomes"].append(
            dict(name=self.row["home"], point=1.5, price=1.30))
        self.assertEqual(self.attach(), 1)
        stats = {"n": 200, "model": .18, "baseline": .20}
        snapshot = {"created": self.now.isoformat(), "rows": [self.row],
                    "diagnostics": {"Ф1 +1.5": stats},
                    "calibration": {"markets": {"Ф1 +1.5": [(.8, y) for y in [1]*240+[0]*60]}}}
        with patch.object(commands, "local_load", return_value=snapshot):
            self.assertIn("ПСЖ", commands.shortlist())
            for expected, changes in (
                ("schedule", {"schedule": None}),
                ("quality", {"sample": [2, 20]}),
                ("market", {"bookmaker_quote": None}),
            ):
                with self.subTest(category=expected), patch.dict(self.row, changes):
                    self.assertEqual(set(commands.rejection_reasons(self.row, snapshot, self.now)),
                                     {expected})
                    output = commands.shortlist()
                    self.assertNotIn("ПСЖ", output)
                    self.assertIn(f"{commands.REJECTION_LABELS[expected]}: 1", output)
            for invalid in (None, float("nan"), -0.1, 1.1, "0.18"):
                with self.subTest(metric=invalid), patch.dict(stats, model=invalid):
                    self.assertEqual(set(commands.rejection_reasons(self.row, snapshot, self.now)),
                                     {"quality"})
                    self.assertNotIn("ПСЖ", commands.shortlist())

    def test_publication_rejects_low_price_and_nonpositive_edge(self):
        self.response["bookmakers"][0]["markets"][0]["outcomes"].append(
            dict(name=self.row["home"], point=1.5, price=1.001))
        self.assertEqual(self.attach(), 1)
        snapshot = {"diagnostics": {"Ф1 +1.5": {"n": 200, "model": .18, "baseline": .20}}}
        for price, p in ((1.001, .9999), (1.19, .95), (1.20, .80), (1.25, .80)):
            with self.subTest(price=price, p=p), patch.dict(self.row, p=p), patch.dict(self.row["bookmaker_quote"], price=price):
                self.assertIn("market", commands.rejection_reasons(self.row, snapshot, self.now))
        with patch.dict(self.row["bookmaker_quote"], price=1.20):
            self.assertFalse(commands.rejection_reasons(self.row, snapshot, self.now))

    def test_strict_views_share_minimum_and_all_gates(self):
        self.now = datetime(2026, 12, 7, 8, tzinfo=timezone.utc)
        cases = ((1.145, {}, False), (1.19, {}, False), (1.20, {}, True),
                 (None, {}, False), (1.20, {"schedule": {}}, False),
                 (1.20, {"sample": [9, 20]}, False), (1.20, {"p": .80}, False),
                 (1.20, {"p": 1/1.20}, False),
                 (1.20, {"wrong_line": True}, False),
                 (1.20, {"missing_calibration": True}, False),
                 (1.20, {"unverifiable": True}, False),
                 (1.20, {"duplicate_unpriced_first": True}, True))
        for days in (0, 1):
            kickoff = self.now + timedelta(days=days, hours=3)
            self.row.update(kickoff=kickoff.isoformat(), date=kickoff.date().isoformat())
            self.event.update(commence_time=self.row["kickoff"])
            self.response.update(commence_time=self.row["kickoff"])
            market = self.response["bookmakers"][0]["markets"][0]
            market["last_update"] = self.now.isoformat()
            market["outcomes"] = [dict(name=self.row["home"], point=1.5, price=1.20)]
            self.assertEqual(self.attach(), 1)
            confirmed = self.row["bookmaker_quote"]
            for price, overrides, expected in cases:
                with self.subTest(days=days, price=price, overrides=overrides):
                    row = dict(self.row, **overrides)
                    quote = dict(confirmed, price=price)
                    if overrides.get("wrong_line"):
                        quote["line"] = 2.5
                    if overrides.get("unverifiable"):
                        quote = {key: quote[key] for key in
                                 ("source", "market", "bookmaker", "kickoff", "updated_at", "price")}
                    row["bookmaker_quote"] = quote if price is not None else None
                    snapshot = {"created": self.now.isoformat(), "rows": [row],
                                "diagnostics": {"Ф1 +1.5": {"n": 200, "model": .18, "baseline": .2}},
                                "calibration": {"markets": {"Ф1 +1.5": [(.8, y) for y in [1]*240+[0]*60]}}}
                    if overrides.get("duplicate_unpriced_first"):
                        snapshot["rows"].insert(0, dict(row, bookmaker_quote=None))
                    if overrides.get("missing_calibration"):
                        snapshot.pop("calibration")
                    with (patch.object(commands, "load", return_value=snapshot),
                          patch.object(commands, "datetime", wraps=datetime) as clock):
                        clock.now.return_value = self.now
                        self.assertEqual("ПСЖ" in commands.answer("Завтра" if days else "Сегодня"), expected)
                        self.assertEqual("ПСЖ" in commands.answer("/shortlist"), expected)
                        if not days:
                            self.assertEqual("ПСЖ" in commands.answer("/best"), expected)
                        if price is None:
                            self.assertIn("ПСЖ", commands.answer("Фора"))
