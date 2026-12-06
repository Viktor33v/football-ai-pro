from datetime import date, datetime, time, timedelta, timezone
from math import exp
from unittest import TestCase

from audit_btts_v34 import (FINAL, TUNE, bivariate_log_score, btts_mass, confidence,
                            marginals, profile, score_grid, split, tilt_btts, walk)
from btts_v31 import MatchHistory


class BTTSV34Tests(TestCase):
    def test_score_probabilities_and_btts_total_overlap(self):
        rates = (2.2, 1.1)
        results = {}
        for family, parameter in (("poisson", 0.), ("dixon_coles", -.15), ("bivariate", .35)):
            with self.subTest(family=family):
                grid, tail = score_grid(rates, family, parameter)
                both, over, total = marginals(grid)
                results[family] = (both, over)
                self.assertAlmostEqual(sum(total), 1.)
                self.assertTrue(all(p >= 0 for row in grid for p in row))
                self.assertLess(abs(tail), 1e-10)
                self.assertAlmostEqual(both, btts_mass(rates, family, parameter))
                overlap = sum(p for h, row in enumerate(grid) for a, p in enumerate(row)
                              if h > 0 and a > 0 and h + a >= 3)
                self.assertAlmostEqual(overlap, both - grid[1][1])
                self.assertLessEqual(overlap, over)
        self.assertNotEqual(results["poisson"][0], results["dixon_coles"][0])
        self.assertAlmostEqual(results["poisson"][1], results["dixon_coles"][1])

    def test_bivariate_likelihood_preserves_marginal_means(self):
        rates = (2.1, 1.4)
        grid, tail = score_grid(rates, "bivariate", .4)
        self.assertAlmostEqual(grid[3][2] * (1 - tail), exp(bivariate_log_score(rates, (3, 2), .4)))
        for side, expected in enumerate(rates):
            self.assertAlmostEqual(sum((h, a)[side] * p for h, row in enumerate(grid)
                                       for a, p in enumerate(row)), expected)
        poisson, _ = score_grid(rates, "poisson")
        independent, _ = score_grid(rates, "bivariate", 0.)
        self.assertEqual(independent, poisson)

    def test_logistic_target_reweights_both_markets_coherently(self):
        original, _ = score_grid((1.3, 1.2), "poisson")
        target = .72
        adjusted = tilt_btts(original, target)
        both, over, total = marginals(adjusted)
        self.assertAlmostEqual(both, target)
        self.assertAlmostEqual(sum(total), 1.)
        self.assertLessEqual(both - adjusted[1][1], over)
        for (h, a), (i, j) in (((1, 1), (2, 1)), ((0, 0), (0, 2))):
            self.assertAlmostEqual(adjusted[h][a] / adjusted[i][j], original[h][a] / original[i][j])

    def test_latest_venue_window_filters_before_taking_last_n(self):
        history = MatchHistory()
        history.teams[1] = [(3, 0, 1, .3)] * 10 + [(0, 2, 0, -.4)] * 10
        overall, venue = profile(history, 1, 1, 5, (1.2, 1.5))
        self.assertEqual((overall[-1], venue[-1]), (5, 5))
        self.assertLess(overall[0], venue[0])
        self.assertGreater(overall[2], venue[2])
        self.assertLess(overall[3], venue[3])
        self.assertLess(overall[4], venue[4])
        self.assertLess(overall[5], venue[5])
        self.assertEqual(profile(history, 1, 0, 20, (1.2, 1.5))[1][-1], 10)

    def test_walk_uses_only_results_available_before_utc_embargo(self):
        end = date(2026, 12, 6)
        start = end - timedelta(days=36)

        def matches(change):
            result = {}
            for i in range(35):
                day = start + timedelta(days=i)
                score = 4 if i == change else 1
                result[str(i)] = dict(id=i, utcDate=datetime.combine(day, time(20), timezone.utc).isoformat(),
                                      status="FINISHED", competition={"id": 7, "code": "PL"},
                                      homeTeam={"id": 1}, awayTeam={"id": 2},
                                      score={"duration": "REGULAR", "fullTime": {"home": score, "away": 1},
                                             "halfTime": {"home": 0, "away": 0}})
            return result

        normal = {r["id"]: r for r in walk(matches(None), end)[0]}
        changed = {r["id"]: r for r in walk(matches(28), end)[0]}
        for i in (27, 28, 29):
            self.assertEqual(normal[i]["inputs"], changed[i]["inputs"])
            self.assertEqual(normal[i]["baseline"], changed[i]["baseline"])
        self.assertNotEqual(normal[30]["inputs"], changed[30]["inputs"])

    def test_holdout_starts_after_fit_selection_and_embargo(self):
        train, tune, final = split([{"day": day} for day in
            (TUNE - timedelta(days=2), TUNE - timedelta(days=1), TUNE,
             FINAL - timedelta(days=1), FINAL, FINAL + timedelta(days=1))])
        self.assertEqual([len(train), len(tune), len(final)], [1, 1, 2])
        ci, blocks = confidence(final, [.1, -.1], 36)
        self.assertEqual((ci, blocks), (None, 1))
