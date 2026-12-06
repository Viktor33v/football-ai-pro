from datetime import date, datetime, time, timedelta, timezone
from math import exp
from unittest import TestCase
from unittest.mock import patch

from audit_btts_v34 import END, walk
from audit_totals_v34 import ScoreLaw, TotalsHistory, historical_features
from bot import prob
from smart import goal_forecasts


class TotalsV34Tests(TestCase):
    def test_joint_distributions_match_analytic_markets(self):
        cases = (ScoreLaw((1.4, 1.1)), ScoreLaw((1.4, 1.1), "dixon_coles", rho=-.12),
                 ScoreLaw((1.4, 1.1), "gamma_poisson", shape=2),
                 ScoreLaw((1.4, 1.1), "negative_binomial", shape=2),
                 ScoreLaw((1.4, 1.1), "logistic", target=.64))
        for law in cases:
            with self.subTest(model=law.family):
                sums = [0.] * 4
                both = overlap = 0.
                for h in range(45):
                    for a in range(45):
                        p = exp(law.log_score(h, a))
                        sums[min(3, h + a)] += p
                        both += p if h and a else 0.
                        overlap += p if h and a and h + a >= 3 else 0.
                totals, btts, joint, p11 = law.markets()
                for estimated, exact in zip(sums, totals):
                    self.assertAlmostEqual(estimated, exact, places=10)
                self.assertAlmostEqual(sum(totals), 1.)
                self.assertAlmostEqual(both, btts, places=10)
                self.assertAlmostEqual(overlap, joint, places=10)
                self.assertAlmostEqual(btts - joint, p11)
                self.assertLessEqual(joint, totals[3])

    def test_dixon_coles_changes_btts_but_not_over_25(self):
        poisson = ScoreLaw((2.1, 1.2)).markets()
        corrected = ScoreLaw((2.1, 1.2), "dixon_coles", rho=-.1).markets()
        self.assertAlmostEqual(poisson[0][3], prob(3.3, 3))
        self.assertAlmostEqual(poisson[0][3], corrected[0][3])
        self.assertNotEqual(poisson[1], corrected[1])

    def test_shared_frailty_differs_from_independent_negative_binomials(self):
        shared = ScoreLaw((1.6, 1.1), "gamma_poisson", shape=4)
        independent = ScoreLaw((1.6, 1.1), "negative_binomial", shape=4)
        self.assertNotEqual(shared.markets()[0][0], independent.markets()[0][0])
        for family in ("gamma_poisson", "negative_binomial"):
            self.assertEqual(ScoreLaw((1.6, 1.1), family).markets(), ScoreLaw((1.6, 1.1)).markets())

    def test_logistic_reallocation_preserves_relative_probabilities_in_each_band(self):
        original = ScoreLaw((2.1, 1.2))
        adjusted = ScoreLaw((2.1, 1.2), "logistic", target=.72)
        self.assertEqual(adjusted.markets()[0][3], .72)
        for first, second in (((1, 1), (0, 2)), ((4, 0), (1, 2))):
            self.assertAlmostEqual(original.log_score(*first) - original.log_score(*second),
                                   adjusted.log_score(*first) - adjusted.log_score(*second))

    def test_reference_and_pre_match_embargo_match_production(self):
        archive = {}
        start = date(2026, 10, 1)
        for i in range(40):
            day = start + timedelta(days=i)
            h, a = i % 4, (i // 2) % 3
            match = dict(id=i, utcDate=datetime.combine(day, time(20), timezone.utc).isoformat(),
                         status="FINISHED", competition={"id": 4, "code": "PL"},
                         homeTeam={"id": i % 2}, awayTeam={"id": 1 - i % 2},
                         score={"duration": "REGULAR", "fullTime": {"home": h, "away": a},
                                "halfTime": {"home": 0, "away": 0}})
            archive[str(i)] = match
        with patch("smart.assess", return_value=(None, {})), patch(
                "smart.validate_walk_forward", side_effect=lambda rows: (float, rows, {})):
            _, production, _, _ = goal_forecasts(list(archive.values()), [],
                                                  datetime.combine(END, time(), timezone.utc))
        rows, _ = walk(archive, history=TotalsHistory(), extra_features=historical_features)
        self.assertEqual(len(rows), len(production[2]))
        for row, (day, p, baseline, _) in zip(rows, production[2]):
            self.assertEqual(str(row["day"]), day)
            self.assertAlmostEqual(row["v33_raw"], p)
            self.assertAlmostEqual(row["league_over"], baseline)
        archive["31"]["score"]["fullTime"]["home"] = 8
        changed, _ = walk(archive, history=TotalsHistory(), extra_features=historical_features)
        old, new = ({r["id"]: r for r in batch} for batch in (rows, changed))
        for i in (30, 31, 32):
            self.assertEqual(old[i]["rates"], new[i]["rates"])
            self.assertEqual(old[i]["v33_raw"], new[i]["v33_raw"])
        self.assertNotEqual(old[33]["v33_raw"], new[33]["v33_raw"])
