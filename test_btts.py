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
