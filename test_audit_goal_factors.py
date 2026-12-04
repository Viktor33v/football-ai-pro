from datetime import date, timedelta
from unittest import TestCase

from audit_goal_factors import CONFIRMATION, SEASONS, build_rows, evaluate


class GoalFactorTests(TestCase):
    def test_same_and_previous_day_outcomes_do_not_enter_either_model(self):
        start = date(2014, 8, 1)
        games = [(start+timedelta(days=i), SEASONS[0], "en.1", "A", "B", (1, 1), (0, 1))
                 for i in range(26)]
        changed = list(games)
        changed[22] = (*changed[22][:-2], (4, 1), (3, 1))
        before = list(build_rows(games))
        after = list(build_rows(changed))
        def inputs(rows):
            return [(season, market, prior, ref[0] if market == "BTTS" else ref, features)
                    for season, market, prior, ref, features, _ in rows]

        # The last four days emit both markets.
        self.assertEqual(inputs(before[-8:-4]), inputs(after[-8:-4]))
        self.assertNotEqual(inputs(before[-4:]), inputs(after[-4:]))

    def test_confirmation_labels_cannot_change_calibration_selection(self):
        rows = []
        for season in (*SEASONS, CONFIRMATION):
            for i in range(12):
                scored = int(i % 2 == 0)
                rows.extend(((season, "BTTS", .51, ((1.2, 1.3), (scored, scored)), [float(i)], scored),
                             (season, "ТБ 0.5 1Т", .62, .64, [float(i)], scored)))
        first = evaluate(rows, CONFIRMATION)
        changed = [(*r[:-1], 0) if r[0] == CONFIRMATION else r for r in rows]
        second = evaluate(changed, CONFIRMATION)
        for market in first:
            for field in ("penalty", "weight"):
                self.assertEqual(first[market][field], second[market][field])
            self.assertNotEqual(first[market]["scores"]["ridge"]["log_loss"],
                                second[market]["scores"]["ridge"]["log_loss"])
        self.assertEqual(first["ТБ 0.5 1Т"]["ridge_on_v33"], second["ТБ 0.5 1Т"]["ridge_on_v33"])
