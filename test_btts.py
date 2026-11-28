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
