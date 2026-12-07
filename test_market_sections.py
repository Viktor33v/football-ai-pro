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
                self.assertIn("Football AI PRO V34", output)
                for market in markets:
                    self.assertIn(f"\n{market}\n", output)
                self.assertEqual(output.count("Время начала подтверждено ESPN."), len(set(markets) - commands.UNAVAILABLE_MARKETS.keys()))

    def test_runtime_identity_and_snapshot_version_are_independent(self):
        with patch.object(commands, "load", return_value=self.snapshot), patch.object(
                commands, "runtime_revision", return_value="a" * 40):
            names = [item["text"] for row in commands.keyboard()["keyboard"] for item in row]
            for version in ("V32", "V33", "V33.1"):
                self.snapshot["model_version"] = version
                with self.subTest(version=version):
                    status = commands.answer("/status")
                    self.assertIn("Football AI PRO V34", status)
                    self.assertIn(f"Версия снимка: {version}", status)
                    self.assertIn(f"Коммит приложения: {'a' * 40}", status)
                    for name in names:
                        self.assertIn("Football AI PRO V34", commands.answer(name))
                    corners = commands.answer("Угловые")
                    self.assertIn(f"Версия снимка: {version}", corners)
                    self.assertIn("Временно недоступно: отсутствует достоверная статистика", corners)
                    self.assertNotIn("Home 4", corners)

    def test_corners_reports_unavailable_market_even_without_a_usable_snapshot(self):
        for snapshot in ({}, {"created": "invalid"}):
            with patch.object(commands, "load", return_value=snapshot):
                result = commands.answer("Угловые")
                self.assertIn("Football AI PRO V34", result)
                self.assertIn("Временно недоступно: отсутствует достоверная статистика", result)

    def test_shortlist_prioritizes_main_markets_over_higher_handicap_probabilities(self):
        with (patch.object(commands, "local_load", return_value=self.snapshot),
              patch.object(commands, "strict_rejection_reasons", return_value={})):
            output = commands.shortlist()
        for market in commands.MARKET_ORDER:
            if market in commands.UNAVAILABLE_MARKETS:
                self.assertNotIn(f"{market}:", output)
            else:
                self.assertIn(f"{market}:", output)
        self.assertLess(output.index("ЖК ТБ 3.5:"), output.index("Ф1 +1.5:"))

    def test_forecast_views_hide_inactive_matches(self):
        row = self.snapshot["rows"][0]
        row["schedule"]["status"] = "inactive"
        with patch.object(commands, "local_load", return_value=self.snapshot):
            for cmd in ("/goals", "/all", "/analyze Home 0", "/shortlist", "/today"):
                self.assertNotIn("Home 0", commands.answer(cmd))

    def test_tomorrow_reserves_space_for_every_market(self):
        tomorrow = datetime.now(timezone(timedelta(hours=6))) + timedelta(days=1)
        kickoff = tomorrow.replace(hour=21, minute=0, second=0, microsecond=0)
        for row in self.snapshot["rows"]:
            row["kickoff"] = kickoff.isoformat()
            row["bookmaker_quote"]["kickoff"] = kickoff.isoformat()
        for i in range(12):
            self.snapshot["rows"].append(dict(self.snapshot["rows"][-1], home=f"High {i}", p=.99))
        with (patch.object(commands, "local_load", return_value=self.snapshot),
              patch.object(commands, "strict_rejection_reasons", return_value={})):
            output = commands.answer("Завтра")
        for market in commands.MARKET_ORDER:
            self.assertIn(f"\n{market}\n", output)
        self.assertIn("Home 0", output)
        self.assertLess(output.index("ЖК ТБ 3.5"), output.index("Ф1 +1.5"))
        self.assertEqual(output.count("High "), 2)

    def test_btts_displays_probability_source_and_keeps_baseline_out_of_strict_picks(self):
        row = next(row for row in self.snapshot["rows"] if row["market"] == "Обе забьют")
        row["btts_source"] = "league"
        with (patch.object(commands, "local_load", return_value=self.snapshot),
              patch.object(commands, "history_summary", return_value="История")):
            btts = commands.answer("/btts")
            self.assertEqual(btts, commands.answer("Обе забьют"))
            self.assertIn("Средняя частота лиги по текущему снимку", btts)
            self.assertIn("74.0%", btts)
            for command in ("/all " + row["home"], "/analyze " + row["home"]):
                self.assertIn("74.0% (средняя частота лиги)", commands.answer(command), command)
        self.assertFalse(commands.eligible(row, self.snapshot))
        self.assertIn("индивидуальная модель", commands.displayed_probability(dict(row, btts_source="individual")))
        row.pop("btts_source")
        self.assertIn("источник оценки не указан", commands.displayed_probability(row))

    def test_btts_button_groups_old_v32_league_baseline(self):
        self.snapshot["model_version"] = "V32"
        market = "Обе забьют"
        self.snapshot["diagnostics"][market] = {"n": 777, "model": .244, "baseline": .244}
        base = next(row for row in self.snapshot["rows"] if row["market"] == market)
        self.snapshot["rows"] = [dict(base, home=f"Home {i}", competition="DED", p=.651)
                                 for i in range(9)]
        with patch.object(commands, "local_load", return_value=self.snapshot):
            result = commands.answer("/btts")
            self.assertEqual(result, commands.answer("Обе забьют"))
        self.assertEqual(result.count("65.1%"), 1)
        self.assertIn("матчей с этой оценкой: 9", result)
        self.assertIn("Нет прогнозов, прошедших строгий отбор.", result)
        self.assertIn("Качество модели недостаточно: 9", result)
        self.assertIn("Исследовательские оценки", result)

    def test_btts_renders_frozen_demo_probabilities_without_promoting_them(self):
        from btts_demo_status import DEMO_JOURNAL, DEMO_LOCK
        now = datetime.now(timezone.utc)
        row = next(row for row in self.snapshot["rows"] if row["market"] == "Обе забьют")
        row.update(fixture_id=321, competition="DED", btts_source="league")
        row.pop("bookmaker_quote")
        demo = dict(row, model_lock=DEMO_LOCK, created=(now-timedelta(minutes=1)).isoformat(),
                    baseline=.651, predictions={"dixon_coles":.612,"gamma":.638}, result=None)
        def data(path, default):
            return {"rows":{"321":demo}} if path == DEMO_JOURNAL else self.snapshot
        with patch.object(commands, "load", side_effect=data):
            output = commands.answer("/btts")
            self.assertEqual(output, commands.answer("Обе забьют"))
            self.assertIn("Dixon–Coles 61.2% (режим расчёта не записан) · Gamma–Poisson 63.8%", output)
            self.assertIn("Замороженная база исследования (частота лиги на момент записи): 65.1%", output)
            self.assertIn("Средняя частота лиги по текущему снимку", output)
            self.assertIn("Бишкек |", output)
            self.assertIn("Время начала подтверждено", output)
            self.assertIn("Точная свежая котировка не подтверждена", output)
            self.assertIn("преимущество исследовательской модели не подтверждено", output)
            self.assertIn("Нет прогнозов, прошедших строгий отбор.", output)
            with patch.object(commands, "CL_DIXON_BASELINE_RECORDS", {321: demo["created"]}):
                row["competition"] = demo["competition"] = "CL"
                self.assertIn("подставлена база турнира", commands.answer("/btts"))
                row["competition"] = demo["competition"] = "DED"
            demo["kickoff"] = (datetime.fromisoformat(row["kickoff"])+timedelta(minutes=1)).isoformat()
            self.assertNotIn("61.2%", commands.answer("/btts"))

    def test_btts_pages_include_each_available_match_once(self):
        from btts_demo_status import DEMO_JOURNAL, DEMO_LOCK
        prior = next(row for row in self.snapshot["rows"] if row["market"] == "Обе забьют")
        self.snapshot["rows"] = []
        entries = {}
        for i in range(7):
            row = dict(prior, home=f"Home {i}", fixture_id=i, competition="DED", btts_source="league")
            self.snapshot["rows"].append(row)
            entries[str(i)] = dict(row, model_lock=DEMO_LOCK, created=self.snapshot["created"],
                                   baseline=.55, predictions={"gamma":.60}, result=None)
        with patch.object(commands, "load", side_effect=lambda p,d: {"rows":entries} if p==DEMO_JOURNAL else self.snapshot):
            first = commands.answer("/btts")
            last = commands.answer("/btts 2")
        self.assertEqual(first.count("Gamma–Poisson 60.0%"), 6)
        self.assertIn("Дальше: /btts 2", first)
        self.assertEqual(last.count("Gamma–Poisson 60.0%"), 1)
        self.assertIn("Матчи 7–7 из 7", last)
