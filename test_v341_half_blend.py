from unittest import TestCase
from unittest.mock import patch

from research.v341_half_blend import probabilities, select_weight


class HalfBlendTests(TestCase):
    def test_weight_selection_uses_only_given_tuning_rows(self):
        rows = [{"reference": .4, "goals": 1}, {"reference": .6, "goals": 0}]
        lock = {"parameters": {}}
        with patch("research.v341_half_blend.distribution", side_effect=[
                (.2, .4, .4), (.8, .1, .1)] * 5):
            self.assertEqual(select_weight(rows, lock), 1)

    def test_weight_zero_keeps_reference(self):
        with patch("research.v341_half_blend.distribution", return_value=(.2, .4, .4)):
            self.assertEqual(probabilities({"reference": .6}, {"parameters": {}}, 0), .6)
