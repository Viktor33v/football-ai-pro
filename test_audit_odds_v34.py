from copy import deepcopy
from unittest import TestCase

from audit_odds_v34 import archive_report, replay_quote, stored_quote_issues


class OddsResearchTests(TestCase):
    def setUp(self):
        self.fixture = dict(fixture_id=42, competition="PL", market="Ф2 +1.5",
                            home="Arsenal FC", away="Chelsea FC",
                            kickoff="2026-12-05T20:00:00+00:00", schedule={"status": "verified"})
        self.event = dict(id="ars-che", sport_key="soccer_epl",
                          home_team="Arsenal FC", away_team="Chelsea FC",
                          commence_time=self.fixture["kickoff"],
                          bookmakers=[dict(key="onexbet", title="1xBet", markets=[
                              dict(key="alternate_spreads", last_update="2026-12-05T18:50:00+00:00",
                                   outcomes=[dict(name="Chelsea FC", point=1.5, price=1.75)])])])
        self.received = "2026-12-05T19:00:00+00:00"

    def replay(self, events=None, key="alternate_spreads", received=None):
        return replay_quote(self.fixture, [self.event] if events is None else events, "onexbet",
                            key, received or self.received)

    def test_replay_retains_exact_line_and_receipt(self):
        quote, issues = self.replay()
        self.assertEqual(issues, [])
        self.assertEqual((quote["side"], quote["line"], quote["fixture_id"]), ("away_team", 1.5, 42))
        self.assertEqual(quote["price"], 1.75)
        self.assertEqual(stored_quote_issues(self.fixture, quote), [])
        moved = dict(quote, provider_kickoff="2026-12-05T20:03:00+00:00")
        self.assertEqual(stored_quote_issues(self.fixture, moved), ["provider_kickoff_mismatch"])
        legacy = {k: v for k, v in quote.items() if k not in {"side", "line", "fixture_id"}}
        report = archive_report({"row": dict(self.fixture, priced_forecast=legacy)})
        self.assertEqual(report["markets"]["Ф2 +1.5"]["incomplete_exact_line_evidence"], 1)

    def test_wrong_period_or_event_identity_is_rejected(self):
        self.assertEqual(self.replay(key="alternate_totals_h1")[1], ["market_key_mismatch"])
        swapped = dict(self.event, home_team="Chelsea FC", away_team="Arsenal FC")
        self.assertEqual(self.replay([swapped])[1], ["discovery_teams_not_found"])
        moved = dict(self.event, commence_time="2026-12-05T20:05:00+00:00")
        self.assertEqual(self.replay([moved])[1], ["discovery_kickoff_mismatch"])
        duplicate = dict(self.event, commence_time="2026-12-05T20:05:00+00:00")
        self.assertEqual(self.replay([self.event, duplicate])[1], ["duplicate_event_id"])

    def test_stale_or_late_quote_is_rejected(self):
        self.assertEqual(self.replay(received="2026-12-05T19:30:00+00:00")[1],
                         ["stale_market_timestamp"])
        self.assertEqual(self.replay(received=self.fixture["kickoff"])[1],
                         ["received_after_kickoff_or_invalid"])

    def test_wrong_side_changed_line_and_conflicting_prices(self):
        offer = self.event["bookmakers"][0]["markets"][0]
        original = deepcopy(offer["outcomes"][0])
        offer["outcomes"] = [dict(original, name="Arsenal FC"), dict(original, point=2.5)]
        self.assertEqual(self.replay()[1], ["wrong_line", "wrong_side"])
        offer["outcomes"] = [original, dict(original, price=1.82)]
        self.assertEqual(self.replay()[1], ["conflicting_prices"])
