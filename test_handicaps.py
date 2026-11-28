import unittest

from handicaps import outcomes, probabilities


class HandicapTests(unittest.TestCase):
    def test_outcomes_at_one_and_two_goal_margins(self):
        self.assertEqual(outcomes(2, 1), {5: 1, 6: 0, 7: 1, 8: 0})
        self.assertEqual(outcomes(1, 3), {5: 0, 6: 0, 7: 1, 8: 1})

    def test_opposing_lines_are_complements(self):
        tied = probabilities(0, 0)
        self.assertEqual(tied, {5: 1, 6: 0, 7: 1, 8: 0})
        predicted = probabilities(2.0, 0.8)
        self.assertAlmostEqual(predicted[5] + predicted[8], 1)
        self.assertAlmostEqual(predicted[6] + predicted[7], 1)
        self.assertGreater(predicted[6], predicted[8])
