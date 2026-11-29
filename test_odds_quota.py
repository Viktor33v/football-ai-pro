from copy import deepcopy
from datetime import datetime, timedelta, timezone
from unittest import TestCase
from unittest.mock import patch

from bookmaker import attach_quotes
from odds_quota import LIMIT, plan, receipt, reserve


class Ledger:
    def __init__(self):
        self.sha = None
        self.state = {}

    def read(self):
        return self.sha, deepcopy(self.state)

    def write(self, sha, state):
        if sha != self.sha:
            raise OSError("conflicting reservation")
        self.sha = str(int(self.sha or 0) + 1)
        self.state = deepcopy(state)


class OddsQuotaTests(TestCase):
    def setUp(self):
        self.ledger = Ledger()
        self.now = datetime(2026, 11, 29, 12, tzinfo=timezone.utc)
        self.kickoff = self.now + timedelta(hours=2)
        self.identity = ("soccer_epl", 123, "book")
        self.row = dict(fixture_id=123, home="Arsenal", away="Chelsea", competition="PL",
                        kickoff=self.kickoff.isoformat(), date=str(self.kickoff.date()),
                        selected=True, market="Ф1 +1.5", schedule={"status": "verified"})
        self.event = dict(id="event", home_team="Arsenal", away_team="Chelsea",
                          sport_key="soccer_epl", commence_time=self.row["kickoff"])

    def claim(self, used, keys, now=None, record=None):
        return reserve(self.ledger, record or self.ledger.read(), now or self.now,
                       used, self.identity, keys)

    def test_monthly_cap_uses_highest_conservative_baseline_and_rolls_over(self):
        self.assertEqual(self.claim(447, ["a", "b"])[0], ["a", "b"])
        self.assertEqual(self.claim(448, ["c", "d"])[0], ["c"])
        self.assertEqual(self.ledger.state["ceiling"], LIMIT)
        self.assertEqual(self.claim(448, ["e"], self.now + timedelta(hours=6)),
                         ([], "monthly_limit"))
        self.assertEqual(self.claim(0, ["a"], datetime(2026, 12, 1, tzinfo=timezone.utc))[0], ["a"])
        self.assertEqual(self.ledger.state["ceiling"], 1)

    def test_no_duplicate_same_slot_and_no_more_than_four_keys(self):
        self.assertEqual(self.claim(0, ["a", "b"])[0], ["a", "b"])
        self.assertEqual(self.claim(0, ["a", "b"]), ([], "already_requested"))
        self.assertEqual(self.claim(0, ["b", "c", "d", "e"])[0], ["c", "d"])
        self.assertEqual(self.claim(0, ["e"]), ([], "cycle_limit"))

    def test_competing_reservation_cannot_overwrite_existing_budget(self):
        stale = self.ledger.read()
        self.claim(448, ["a"])
        with self.assertRaises(OSError):
            self.claim(448, ["b"], record=stale)
        self.assertEqual(self.ledger.state["ceiling"], 449)

    def test_refuses_corrupt_ledger_and_near_month_boundary(self):
        self.ledger.write(None, {"ceiling": 1})
        with self.assertRaises(ValueError):
            self.claim(0, ["a"])
        boundary = datetime(2026, 11, 30, 23, 59, 50, tzinfo=timezone.utc)
        self.assertEqual(plan((None, {}), boundary, 0, self.identity, ["a"])[:2],
                         ([], "cycle_boundary"))

    def test_free_quota_requires_all_provider_headers(self):
        headers = {"x-requests-used": "449", "x-requests-remaining": "51", "x-requests-last": "1"}
        self.assertEqual(receipt(headers), (449, 51, 1))
        self.assertIsNone(receipt(dict(headers, **{"x-requests-remaining": "551"})))
        self.assertIsNone(receipt({"x-requests-used": "449"}))

    def run_attach(self, reader):
        diagnostics = {}
        with patch.dict("os.environ", ODDS_API_KEY="example", ODDS_BOOKMAKER_KEY="book"):
            attach_quotes([self.row], self.now, reader, ledger=self.ledger, diagnostics=diagnostics)
        return diagnostics

    def test_preflight_uses_account_quota_and_retries_skip_even_discovery(self):
        calls = []
        def reader(path, key, **params):
            calls.append(path)
            if not params:
                return [self.event], (448, 52, 0)
            self.assertEqual(self.ledger.state["ceiling"], 450)
            self.assertEqual(len(params["markets"].split(",")), 2)
            return dict(self.event, bookmakers=[]), (449, 51, 1)

        audit = self.run_attach(reader)
        self.assertEqual((audit["credits_requested"], audit["credits_charged"]), (2, 1))
        self.assertEqual(audit["provider_remaining"], 51)
        self.assertEqual(self.run_attach(reader)["status"], "monthly_limit")
        self.assertEqual(len(calls), 2)

    def test_missing_headers_and_unknown_charge_do_not_trigger_repeat_requests(self):
        self.assertEqual(self.run_attach(lambda *args: ([self.event], None))["status"],
                         "unverified_free_quota")
        calls = []
        def reader(path, key, **params):
            calls.append(path)
            if not params:
                return [self.event], (0, 500, 0)
            raise OSError("transmission outcome unknown")

        self.assertIsNone(self.run_attach(reader)["credits_charged"])
        self.assertEqual(self.ledger.state["ceiling"], 2)
        self.assertEqual(self.run_attach(reader)["status"], "already_requested")
        self.assertEqual(len(calls), 2)

    def test_quote_rejects_adjacent_utc_minute_even_within_sixty_seconds(self):
        from bookmaker import match_event

        fixture = dict(self.row, kickoff=self.kickoff.replace(second=59).isoformat())
        next_minute = self.kickoff + timedelta(minutes=1)
        event = dict(self.event, commence_time=next_minute.isoformat())
        self.assertIsNone(match_event(fixture, [event]))
