from datetime import date, timedelta
from unittest import TestCase

from audit_btts_seasons import SEASONS, TeamRatings, evaluate, walk_matches


class MultiSeasonBTTSAuditTests(TestCase):
    def test_elo_and_attack_defence_update_from_observed_scores(self):
        ratings = TeamRatings()
        self.assertGreater(ratings.elo_expectation("A", "B"), .5)
        ratings.update_day([("A", "B", 3, 0)], (1.5, 1.2))
        self.assertGreater(ratings.elo["A"], ratings.elo["B"])
        self.assertGreater(ratings.rates("A", "B", (1.5, 1.2))[0], 1.5)
        self.assertGreater(ratings.bayes_rates("A", "B", (1.5, 1.2), 6)[0],
                           ratings.bayes_rates("A", "B", (1.5, 1.2), 24)[0])

    def test_walk_forward_embargo_and_final_labels_do_not_select_models(self):
        start = date(2020, 8, 1)
        matches = [(start + timedelta(days=i), SEASONS[min(i // 90, 4)],
                    [("A", "B", i % 2, 1)]) for i in range(450)]
        rows = list(walk_matches(matches, "test"))
        day, season, _ = matches[100]
        matches[100] = day, season, [("A", "B", 5, 1)]
        changed = {r[0]: r[3:7] for r in walk_matches(matches, "test")}
        before = {r[0]: r[3:7] for r in rows}
        for offset in (0, 1):
            when = day + timedelta(days=offset)
            self.assertEqual(before[when], changed[when])
        self.assertNotEqual(before[day + timedelta(days=2)], changed[day + timedelta(days=2)])

        report = evaluate(rows)
        flipped = list(rows)
        index = next(i for i, row in enumerate(rows) if row[1] == SEASONS[-1])
        flipped[index] = (*rows[index][:-2], 1, 1)
        comparison = evaluate(flipped)
        self.assertEqual(report["choices"], comparison["choices"])
        self.assertEqual(report["selected"], comparison["selected"])
        self.assertNotEqual(report["final"]["league"]["brier"], comparison["final"]["league"]["brier"])
        self.assertEqual(report["min_gain"], .002)
