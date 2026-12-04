from datetime import date, timedelta
from unittest import TestCase

from audit_btts_leagues import FINAL, GammaStrength, evaluate, interval, walk


class LeagueBTTSTests(TestCase):
    def test_promoted_team_resets_and_returning_team_retains_half_evidence(self):
        model = GammaStrength((.96, 6, 24, 1.))
        model.observe([("A", "B", 3, 0)], (1.5, 1.2))
        attack = model.attack["A"]
        model.season_boundary({"A"})
        self.assertEqual(model.attack["A"], tuple(x/2 for x in attack))
        self.assertEqual(model.attack["B"], (0., 0.))
        self.assertEqual(model.defence["B"], (0., 0.))

    def test_final_results_do_not_change_per_league_selection(self):
        config = ((.96, 6, 24, .5),)
        seasons = []
        for year, season in ((2021, "2021-22"), (2023, "2023-24"), (2025, FINAL)):
            first = date(year, 8, 1)
            matches = [(first + timedelta(days=i), [("A", "B", i % 2, 1)]) for i in range(42)]
            seasons.append((season, {"A", "B"}, matches, 0))
        rows = list(walk(seasons, "test", config))
        report = evaluate(rows, config)
        altered = list(rows)
        index = next(i for i, row in enumerate(rows) if row[1] == FINAL and row[2] != .5)
        flipped = int(min(rows[index][-2:]) == 0)
        altered[index] = (*rows[index][:-2], flipped, flipped)
        comparison = evaluate(altered, config)
        self.assertEqual(report["tune_choices"], comparison["tune_choices"])
        self.assertEqual(report["selected"], comparison["selected"])
        self.assertFalse(report["confirmed"])  # Fewer than 100 final matches.
        self.assertNotEqual(report["scores"]["league"]["brier"],
                            comparison["scores"]["league"]["brier"])

    def test_interval_preserves_coupled_match_days(self):
        days = ["2025-09-01", "2025-09-01", "2025-09-16", "2025-09-16"]
        self.assertEqual(interval(days, [.01, -.01, .02, -.02]), (0., 0.))
