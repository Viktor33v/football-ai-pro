from datetime import date, timedelta
from unittest import TestCase

from audit_totals_v34 import rows_for, total_probability
from audit_xg_v34 import aggregate


class V34TotalsTests(TestCase):
    def test_dixon_coles_correction_cancels_for_over_two_and_a_half(self):
        for rates in ((1.5, 1.1), (.9, 3.), (3., 3.)):
            for rho in (-.15, -.05, .025):
                self.assertAlmostEqual(total_probability(rates, rho), total_probability(rates), places=14)

    def test_totals_releases_result_after_the_following_day(self):
        start = date(2020, 8, 1)
        games = [(start+timedelta(days=i), "2020-21", "en.1", "A", "B",
                  (2, 1), (1, 0)) for i in range(26)]
        altered = list(games)
        altered[22] = (*altered[22][:-2], (0, 0), (0, 0))
        original = {r.day: r for r in rows_for(games)}
        changed = {r.day: r for r in rows_for(altered)}
        for i in (22, 23):
            day = str(games[i][0])
            self.assertEqual(original[day].features, changed[day].features)
            self.assertEqual(original[day].v33, changed[day].v33)
        day = str(games[24][0])
        self.assertNotEqual(original[day].features, changed[day].features)

    def test_xg_requires_every_shot_and_keeps_periods_separate(self):
        events = [dict(id=1, periodId=1, squadId=11, actionType="SHOT"),
                  dict(id=2, periodId=2, squadId=22, actionType="SHOT")]
        kpis = [dict(eventId=1, kpiId=82, value=.8), dict(eventId=2, kpiId=82, value=.3)]
        result = aggregate(events, kpis)
        self.assertEqual(result["first_half_shot_count"], 1)
        self.assertEqual(result["squads"][11], {"xg":.8, "xga":.3, "xg_1h":.8, "xga_1h":0.})
        with self.assertRaisesRegex(ValueError, "do not match"):
            aggregate(events, kpis[:1])
