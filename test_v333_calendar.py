from datetime import datetime, timedelta, timezone
from unittest import TestCase
from unittest.mock import patch

import commands
from bookmaker import current_quote, exact_quote_identity
from smart import load_upcoming
from snapshot import publication_funnel


class DecemberCalendarTests(TestCase):
    def setUp(self):
        self.now = datetime(2026, 12, 16, 17, tzinfo=timezone.utc)
        self.kickoff = self.now + timedelta(minutes=30)
        self.market = "Ф2 +1.5"

    def test_api_requests_all_utc_dates_and_excludes_both_outside_boundaries(self):
        dates = ["2026-12-15T17:59:59Z", "2026-12-15T18:00:00Z",
                 "2026-12-22T17:59:59Z", "2026-12-22T18:00:00Z", "not-a-date"]
        requested = []

        def read(path):
            requested.append(path)
            return {"matches": [{"utcDate": value} for value in dates]}

        rows, counts = load_upcoming(self.now, read)
        self.assertEqual(requested, ["matches?dateFrom=2026-12-15&dateTo=2026-12-22"])
        self.assertEqual([row["utcDate"] for row in rows], dates[1:3])
        self.assertEqual((counts["api_rows"], counts["valid_kickoff"], counts["in_local_window"]), (5, 4, 2))

    def row(self, home, fixture, kickoff=None):
        return dict(fixture_id=fixture, home=home, away="Chelsea", competition="PL",
                    kickoff=(kickoff or self.kickoff).isoformat(), date="2026-12-16",
                    market=self.market, p=.9, sample=[20, 20], selected=True,
                    schedule={"status": "verified"})

    def quote(self, row, age):
        updated = (self.now - age).isoformat()
        return dict(source="The Odds API", bookmaker="Pinnacle", price=1.20, market=self.market,
                    updated_at=updated, received_at=updated, kickoff=row["kickoff"],
                    fixture_id=row["fixture_id"], provider_kickoff=row["kickoff"],
                    provider_sport_key="soccer_epl", source_event_id="event",
                    updated_at_scope="market", provider_market_key="alternate_spreads",
                    provider_home=row["home"], provider_away=row["away"], provider_outcome=row["away"],
                    side="away_team", line=1.5)

    def test_buttons_split_research_and_strict_at_bishkek_midnight(self):
        strict = self.row("Alpha", 1)
        strict["bookmaker_quote"] = self.quote(strict, timedelta(minutes=30))
        research = self.row("Bravo", 2)
        research["bookmaker_quote"] = self.quote(research, timedelta(minutes=30, seconds=1))
        uncertain = self.row("Hidden", 3)
        uncertain["schedule"]["status"] = "kickoff_only"
        tomorrow = self.row("Charlie", 4, self.now + timedelta(hours=1))
        snapshot = dict(created=self.now.isoformat(), rows=[strict, research, uncertain, tomorrow],
                        diagnostics={self.market: dict(n=300, model=.19, baseline=.21)},
                        calibration={"markets": {self.market: [(.8, y) for y in [1]*240+[0]*60]}})
        with (patch.object(commands, "load", return_value=snapshot),
              patch.object(commands, "datetime", wraps=datetime) as clock):
            clock.now.return_value = self.now
            today = commands.answer("Сегодня")
            next_day = commands.answer("Завтра")
        confirmed, demo = today.split("Исследовательские прогнозы")
        self.assertIn("Alpha", confirmed)
        self.assertNotIn("Alpha", demo)
        self.assertIn("Bravo", demo)
        self.assertIn("котировка истекла", demo)
        self.assertNotIn("Hidden", today)
        self.assertIn("без подтверждённого времени", today)
        self.assertNotIn("Charlie", today)
        self.assertIn("Charlie", next_day)
        self.assertIn("коэффициент не подтверждён", next_day)
        self.assertEqual(publication_funnel(snapshot["rows"], snapshot, self.now)["strict_positive_ev"], 1)

    def test_exact_away_handicap_rejects_changed_line_and_side(self):
        row = self.row("Arsenal", 9)
        quote = self.quote(row, timedelta())
        self.assertTrue(exact_quote_identity(row, quote))
        for changes in ({"line": -1.5}, {"side": "home_team"}, {"provider_outcome": "Arsenal"},
                        {"fixture_id": 11}):
            with self.subTest(changes=changes):
                self.assertIsNone(current_quote(dict(row, bookmaker_quote=dict(quote, **changes)), self.now))
