from datetime import datetime, timedelta, timezone
from unittest import TestCase
from unittest.mock import patch

from bookmaker import MARKETS, attach_quotes, current_quote, extract_quote, request_jobs
from commands import rejection_reasons
from test_odds_quota import Ledger


class OddsV34Tests(TestCase):
    now = datetime(2026, 12, 6, 6, tzinfo=timezone.utc)

    def setUp(self):
        kickoff = (self.now + timedelta(hours=5)).isoformat()
        self.row = dict(competition="PL", fixture_id=12, home="Wolves", away="Chelsea",
                        date=kickoff[:10], kickoff=kickoff, market="Ф1 +1.5", selected=True,
                        schedule={"status": "verified"}, p=.95, sample=[20, 20])
        self.event = dict(id="match", sport_key="soccer_epl", commence_time=kickoff,
                          home_team="Wolverhampton Wanderers", away_team="Chelsea FC")
        self.env = patch.dict("os.environ", {"ODDS_API_KEY": "offline", "ODDS_BOOKMAKER_KEY": "book",
                                            "ODDS_WORKING_COMPARISON": "0",
                                            "ODDS_COMPARE_ALTERNATES": "0", "ODDS_MAX_EVENTS": "1"})
        self.env.start()
        self.addCleanup(self.env.stop)

    def line(self, key, name, point, price=1.8):
        outcome = dict(name=name, price=price)
        if point is not None:
            outcome["point"] = point
        return dict(key=key, last_update=self.now.isoformat(), outcomes=[outcome])

    def test_exact_market_side_and_point_for_all_supported_markets(self):
        expected = {
            "ТБ 0.5 1Т": ("alternate_totals_h1", "Over", .5),
            "ТБ 2.5": ("totals", "Over", 2.5),
            "Обе забьют": ("btts", "Yes", None),
            "Ф1 +1.5": ("alternate_spreads", "Wolves", 1.5),
            "Ф1 -1.5": ("spreads", "Wolves", -1.5),
            "Ф2 +1.5": ("spreads", "Chelsea", 1.5),
            "Ф2 -1.5": ("alternate_spreads", "Chelsea", -1.5),
            "Угловые ТБ 8.5": ("totals_corners", "Over", 8.5),
        }
        self.assertEqual(set(expected), set(MARKETS))
        for label, (key, name, point) in expected.items():
            with self.subTest(market=label):
                line = self.line(key, name, point)
                event = dict(self.event, bookmakers=[dict(key="book", markets=[line])])
                quote = extract_quote(event, label, "book", self.now, {key}, competition="PL")
                self.assertEqual((quote["price"], quote["provider_outcome"]), (1.8, name))
                wrong_side = {"Over": "Under", "Yes": "No", "Wolves": "Chelsea", "Chelsea": "Wolves"}
                line["outcomes"][0]["name"] = wrong_side[name]
                self.assertIsNone(extract_quote(event, label, "book", self.now, {key}, competition="PL"))
                line["outcomes"][0].update(name=name, point=-point if point is not None else 0)
                self.assertIsNone(extract_quote(event, label, "book", self.now, {key}, competition="PL"))
                self.assertIsNone(extract_quote(event, label, "book", self.now, {"unrequested"}, competition="PL"))

    def test_duplicate_provider_id_is_rejected_before_any_paid_request(self):
        audit = {}
        calls = []

        def read(path, token, **params):
            self.assertFalse(params)
            calls.append(path)
            return [self.event, dict(self.event, home_team="Arsenal")], (0, 500, 0)

        self.assertEqual(attach_quotes([self.row], self.now, read, ledger=Ledger(),
                                       diagnostics=audit, optimize=True), 0)
        self.assertEqual(calls, ["soccer_epl/events"])
        self.assertEqual(audit["credits_requested"], 0)
        self.assertTrue(audit["market_coverage"][self.row["market"]]["discovery_duplicate_event_id"])

    def test_one_credit_gets_fallback_at_minimum_and_next_run_reuses_it(self):
        old_row = dict(self.row)
        ledger = Ledger()
        lines = [dict(key=key, markets=[self.line("spreads", "Wolves", 1.5, price)])
                 for key, price in (("book", 1.19), ("onexbet", 1.20))]
        calls = []

        def read(path, token, **params):
            calls.append(path)
            if not params:
                return [self.event], (0, 500, 0)
            self.assertEqual(params["markets"], "spreads")
            self.assertIn("onexbet", params["bookmakers"].split(","))
            return [dict(self.event, bookmakers=lines)], (1, 499, 1)

        with patch.dict("os.environ", ODDS_WORKING_COMPARISON="1"):
            audit = {}
            self.assertEqual(attach_quotes([old_row], self.now, read, ledger=ledger,
                                           optimize=True, credit_limit=1, diagnostics=audit), 1)
            quote = current_quote(old_row, self.now)
            self.assertEqual((quote["price"], quote["bookmaker_key"]), (1.20, "onexbet"))
            self.assertEqual(audit["credits_charged"], 1)
            snapshot = {"diagnostics": {old_row["market"]: {"n": 200, "model": .18, "baseline": .20}}}
            self.assertFalse(rejection_reasons(old_row, snapshot, self.now))
            with patch.dict(quote, price=1.19):
                self.assertIn("market", rejection_reasons(old_row, snapshot, self.now))

            audit = {}
            now = self.now + timedelta(minutes=10)
            attach_quotes([self.row], now, read, ledger=ledger, optimize=True,
                          previous_rows=[old_row], diagnostics=audit)
            self.assertEqual(len(calls), 2)
            self.assertEqual(audit["credits_requested"], 0)
            self.assertEqual(audit["market_coverage"][self.row["market"]]["reused"], 1)
            self.assertEqual(self.row["bookmaker_quote"], quote)
            self.assertIsNot(self.row["bookmaker_quote"], quote)

    def test_cached_price_expires_and_cannot_transfer_to_another_fixture(self):
        row = dict(self.row)

        def read(path, token, **params):
            if not params:
                return [self.event]
            book = dict(key="book", markets=[self.line("spreads", "Wolves", 1.5)])
            return [dict(self.event, bookmakers=[book])]

        attach_quotes([row], self.now, read, optimize=True, credit_limit=1)
        self.assertIsNotNone(current_quote(row, self.now))
        for modified in (dict(row, fixture_id=13), dict(row, home="Chelsea", away="Wolves")):
            self.assertIsNone(current_quote(modified, self.now))
        partial = dict(row["bookmaker_quote"])
        partial.pop("provider_home")
        self.assertIsNone(current_quote(dict(row, bookmaker_quote=partial), self.now))
        self.assertIsNone(current_quote(row, self.now + timedelta(minutes=31)))
        for new_row, now in ((dict(self.row, fixture_id=13), self.now),
                             (dict(self.row), self.now + timedelta(minutes=31))):
            attach_quotes([new_row], now, read, optimize=True, previous_rows=[row], credit_limit=0)
            self.assertNotIn("bookmaker_quote", new_row)

    def test_single_event_slot_rotates_through_previously_starved_markets(self):
        candidates = [(self.row, [{"market": market} for market in MARKETS])]
        first_event_keys = set()
        for slot in range(20):
            jobs = request_jobs(candidates, self.now + timedelta(hours=6 * slot), True, None)
            first_event_keys.add(next(keys[0] for _, _, keys, batch in jobs if not batch))
        self.assertEqual(first_event_keys, {key for spec in MARKETS.values() for key in spec[0]}
                         - {"totals", "spreads"})

    def test_diagnostics_distinguish_unverified_unsupported_and_not_requested(self):
        btts = dict(self.row, market="Обе забьют")
        corner = dict(self.row, market="Угловые ТБ 8.5", schedule={"status": "not_found"})
        cards = dict(self.row, market="ЖК ТБ 3.5")
        audit = {}
        attach_quotes([btts, corner, cards], self.now, lambda *_: self.fail("provider call"),
                      credit_limit=0, diagnostics=audit)
        counts = audit["market_coverage"]
        self.assertEqual(counts[btts["market"]]["not_requested"], 1)
        self.assertEqual(counts[corner["market"]]["schedule_unverified"], 1)
        self.assertEqual(counts[cards["market"]]["unsupported_market"], 1)
