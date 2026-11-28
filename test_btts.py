import unittest

from btts import evaluate


class BttsEvaluationTests(unittest.TestCase):
    def test_late_period_can_reject_early_winner(self):
        early = [(f"{day:03}", .9, .5, 1) for day in range(200)]
        late = [(f"{day:03}", .9, .5, 0) for day in range(200, 300)]
        result = evaluate(early + late)
        self.assertEqual((result["train_n"], result["n"], result["weight"]), (200, 100, 1))
        self.assertGreater(result["model"], result["baseline"])
        self.assertFalse(result["enabled"])

    def test_late_gain_must_clear_existing_threshold(self):
        records = [(f"{day:03}", .5001, .5, 1) for day in range(300)]
        self.assertFalse(evaluate(records)["enabled"])

    def test_individual_forecast_responds_to_venue_defence(self):
        from bot import prob
        from btts import individual_model

        home = [(2, 1, 0, 0, 1)] * 20
        strong_away_defence = [(1, 0, 0, 0, 0)] * 20
        weak_away_defence = [(1, 3, 0, 0, 0)] * 20
        self.assertLess(individual_model(home, strong_away_defence, 1.5, 1.2, prob),
                        individual_model(home, weak_away_defence, 1.5, 1.2, prob))

    def test_dixon_coles_changes_only_low_scores_and_conserves_mass(self):
        from math import exp
        from btts import btts_probability, dixon_coles_factor

        home, away, rho = 1.7, 1.2, -.08
        joint = lambda h, a: exp(-home-away) * home ** h * away ** a
        delta = sum(joint(h, a) * (dixon_coles_factor(h, a, home, away, rho)-1)
                    for h in (0, 1) for a in (0, 1))
        self.assertAlmostEqual(delta, 0)
        self.assertEqual(dixon_coles_factor(2, 1, home, away, rho), 1)
        self.assertAlmostEqual(btts_probability((home, away), rho),
                               btts_probability((home, away)) - rho * joint(1, 1))

    def test_late_results_cannot_change_selected_configuration(self):
        from btts import compare_models

        rates = {key: (1.4, 1.1) for key in (5, 10, 20, "ensemble")}
        records = [(f"{day:03}", rates, .5, 1, 1) for day in range(300)]
        result = compare_models(records)
        flipped = compare_models(records[:200] + [(day, rates, base, 0, 0)
                                 for day, rates, base, _, _ in records[200:]])
        self.assertEqual((result["train_n"], result["tune_n"], result["n"]), (100, 100, 100))
        self.assertEqual(result["selected"], flipped["selected"])
        for name in result["models"]:
            for key in ("window", "rho", "weight", "bias", "tune_brier"):
                self.assertEqual(result["models"][name][key], flipped["models"][name][key])
        self.assertNotEqual(result["model"], flipped["model"])

    def test_recent_form_and_opponent_strength_affect_intensities(self):
        from btts import matchup_rates

        away = [(1, 1, 0, 0, 0, 0)] * 20
        home = [(0, 1, 0, 0, 1, 0)] * 15 + [(2, 1, 0, 0, 1, 0)] * 5
        rates = matchup_rates(home, away, 1.5, 1.2)
        self.assertGreater(rates[5][0], rates[20][0])
        strong_opponents = [(*game[:5], 2) for game in home]
        self.assertGreater(matchup_rates(strong_opponents, away, 1.5, 1.2)[20][0], rates[20][0])

    def test_previous_candidate_remains_eligible_for_early_selection(self):
        from btts import compare_models

        rates = dict({key: (.1, .1) for key in (5, 10, 20, "ensemble")}, v30_previous=.9)
        results = compare_models([(f"{day:03}", rates, .5, 1, 1) for day in range(300)])
        self.assertEqual(results["selected"], "v30_previous")
        self.assertTrue(results["enabled"])
