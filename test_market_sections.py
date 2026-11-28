from datetime import datetime, timedelta, timezone
from unittest import TestCase
from unittest.mock import patch

import commands


class MarketSectionTests(TestCase):
    def setUp(self):
        now = datetime.now(timezone.utc)
        kickoff = now + timedelta(hours=1)
        self.snapshot = {
            "created": now.isoformat(), "rows": [], "diagnostics": {},
        }
        for i, market in enumerate(commands.MARKET_ORDER):
            group = "corners" if market in commands.CORNER_MARKETS else "goals"
            self.snapshot["rows"].append(dict(
                home=f"Home {i}", away=f"Away {i}", kickoff=kickoff.isoformat(),
                date=kickoff.date().isoformat(), p=.96 if market in commands.HANDICAP_MARKETS else .74,
                market=market, group=group, sample=[16, 16], selected=True,
                schedule={"status": "verified"},
                bookmaker_quote=dict(source="The Odds API", bookmaker="Test Book", market=market,
                                     price=1.8, kickoff=kickoff.isoformat(), updated_at=now.isoformat()),
            ))
            self.snapshot["diagnostics"][market] = {"n": 200, "model": .22, "baseline": .25}

    def test_buttons_have_independent_market_sections(self):
        with patch.object(commands, "local_load", return_value=self.snapshot):
            for button, markets in (("Голы", commands.GOAL_MARKETS[:2]),
                                    ("Угловые", commands.CORNER_MARKETS),
                                    ("Фора", commands.HANDICAP_MARKETS)):
                output = commands.answer(button)
                self.assertIn("Football AI PRO V29", output)
                for market in markets:
                    self.assertIn(f"\n{market}\n", output)
                self.assertEqual(output.count("Время начала подтверждено ESPN."), len(markets))

    def test_shortlist_prioritizes_main_markets_over_higher_handicap_probabilities(self):
        with patch.object(commands, "local_load", return_value=self.snapshot):
            output = commands.shortlist()
        for market in commands.MARKET_ORDER:
            self.assertIn(f"{market}:", output)
        self.assertLess(output.index("ЖК ТБ 3.5:"), output.index("Ф1 +1.5:"))

    def test_forecast_views_hide_inactive_matches(self):
        row = self.snapshot["rows"][0]
        row["schedule"]["status"] = "inactive"
        with patch.object(commands, "local_load", return_value=self.snapshot):
            for cmd in ("/goals", "/all", "/analyze Home 0", "/shortlist", "/today"):
                self.assertNotIn("Home 0", commands.answer(cmd))
