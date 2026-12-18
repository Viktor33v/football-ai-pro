"""Independent finite score space, calculated half marginals and pool-specific checks."""
from decimal import Decimal as D
from numeric import decimal_scope
from itertools import combinations_with_replacement, permutations, product
import math
import unittest

import panel
import prematch
from quality import (Reject, check_draw, check_halves, within)
from tasks import Snapshot, football, gol, tactic, poisson_tail
from test_audit59 import inputs, encode


def possible_counts(n):
    """Construct matches with integer goals per team and non-empty halves.

    A goal in both halves needs >=2 goals. With no individual half score
    markets, assigning the first goal and then the rest realizes each split.
    Four goals suffice to represent every category above over 3.5.
    """
    events = set()
    for h, a in product(range(5), repeat=2):
        for first in range(h+a+1):
            events.add((min(h+a, 4), int(h == a), int(h*a > 0),
                        int(first > 0), int(first < h+a)))
    return {(tuple(sorted(totals)), sum(draws), sum(both), sum(first), sum(second))
            for sample in combinations_with_replacement(events, n)
            for totals, draws, both, first, second in [zip(*sample)]}


def accepted(n):
    result = set()
    for counts in combinations_with_replacement(range(5), n):
        m = {"o%d5" % k: sum(t > k for t in counts)/n for k in range(4)}
        draws, halves = [], []
        for a, b in product(range(n+1), repeat=2):
            try:
                check_draw(dict(m, btts=b/n), a/n, "draw")
            except Reject:
                pass
            else:
                draws.append((a,b))
            try:
                check_halves(dict(m, first_o05=a/n, second_o05=b/n), "half", 0)
            except Reject:
                pass
            else:
                halves.append((a,b))
        for (d,bt),(f,s) in product(draws,halves):
            result.add((counts,d,bt,f,s))
    return result


def half_scan():
    """Compare the real reference to a direct decimal probability of no goal."""
    with decimal_scope(60):
        for h,a in ((0,0),(0,1),(1,0),(1.6,1.1),(.5,.5),(2,3),(5,2),(10,10)):
            home, away = D(str(h)), D(str(a))
            total = home + away
            zero = (-total).exp() * (1 + home*away/D(20))
            full = 1-zero
            over15 = full - (-total).exp()*(total-home*away/D(10))
            for k in range(101):
                first = total * k / 100
                second = total - first
                xs = Snapshot(h,a,9.5,3.2,float(first),float(second))
                estimates = {"football":football(xs), "gol":gol(xs), "tactic":tactic(xs)}
                estimates["tactic"]["corners_over85"] = poisson_tail(xs.corners, 9)
                ref = prematch._references(xs, estimates)
                f, s = 1-(-first).exp(), 1-(-second).exp()
                # A nonnegative 2x2 table for score/no score in each half.
                table = (zero, full-s, full-f, f+s-full)
                feasible = min(table) >= 0 and table[3] <= over15
                try:
                    check_halves(ref, "half", 0)
                    actual = True
                except Reject:
                    actual = False
                errors = [abs(D.from_float(ref[key])-v) for key,v in
                          (("first_o05",f), ("second_o05",s), ("o05",full), ("o15",over15))]
                yield (h,a,k), feasible, actual, max(errors)


class Mathematics(unittest.TestCase):
    def test_discrete_joint_law(self):
        expected, actual = possible_counts(4), accepted(4)
        self.assertEqual(len(actual - expected), 0)
        self.assertEqual(len(expected - actual), 0)

    def test_half_probabilities(self):
        for key, feasible, actual, error in half_scan():
            with self.subTest(key=key):
                self.assertEqual(feasible, actual)
                self.assertLess(error, D("1e-14"))

    def test_half_intersection(self):
        # Goal in both halves is a subset of at least two goals.
        m = dict(first_o05=.6, second_o05=.6, o05=.8, o15=.4)
        check_halves(m, "half", 0)
        for update in (dict(o15=.3999999999), dict(first_o05=.1999999999),
                       dict(first_o05=.8000000001, second_o05=.1)):
            with self.assertRaises(Reject):
                check_halves(dict(m, **update), "half", 0)

    def test_draw_upper_bound(self):
        m = dict(o05=.90,o15=.75,o25=.72,o35=.02,btts=.55)
        check_draw(m,.15,"draw")
        with self.assertRaises(Reject):
            check_draw(m,.151,"draw")


class Output(unittest.TestCase):
    def test_linear_alone(self):
        # Linear X=0.4228100, log X=0.4228298. The necessary lower bound is 0.42282.
        row,_ = inputs("output-join")
        row["snapshot"]["markets"].update(btts=.13062,no_btts=.86938)
        for order in permutations(row["responses"]):
            result = panel.decide(encode(dict(row,responses=order)))
            self.assertEqual(result, dict(status="ABSTAIN",reason="linear_market_conflict"))

    def test_log_alone(self):
        # Linear X=0.4190390, log X=0.4189442. Only log violates X>=0.419.
        row,feeds = inputs("output-join")
        row["snapshot"]["markets"].update(btts=.1268,no_btts=.8732)
        for r,x in zip(row["responses"], (.40,.44,.42)):
            r["probabilities"] = {"1":(1-x)/2,"X":x,"2":(1-x)/2}
        for order in permutations(row["responses"]):
            raw = encode(dict(row,responses=order))
            expected = dict(status="ABSTAIN",reason="log_market_conflict")
            self.assertEqual(panel.decide(raw), expected)
            self.assertEqual(prematch.audit(raw,encode(feeds)), expected)

    def test_reference_only(self):
        row,feeds = inputs("output-join")
        row["snapshot"]["markets"].update(btts=.123,no_btts=.877)
        feeds["football"]["goals"]["p"]["3"] = .123
        self.assertEqual(panel.decide(encode(row))["status"], "SHADOW_ONLY")
        self.assertEqual(prematch.audit(encode(row),encode(feeds)),
                         dict(status="ABSTAIN",reason="linear_market_conflict"))

    def test_feed_only(self):
        row,feeds = inputs("output-join")
        for r in row["responses"]:
            r["probabilities"] = {"1":.27, "X":.46, "2":.27}
        self.assertEqual(prematch.audit(encode(row),encode(feeds))["status"], "SHADOW_ONLY")
        feeds["football"]["goals"]["p"]["3"] = .18
        self.assertEqual(prematch.audit(encode(row),encode(feeds)),
                         dict(status="ABSTAIN",reason="linear_market_conflict"))

    def test_no_partial_output_for_half_failure(self):
        for key in ("halves-first-02", "halves-second-02"):
            row,feeds = inputs(key)
            self.assertEqual(prematch.audit(encode(row),encode(feeds)),
                             dict(status="ABSTAIN",reason="half_reference_conflict"))


class NumericBoundary(unittest.TestCase):
    def test_wire_gap(self):
        row,feeds = inputs("corners-58-+0")
        a,b = encode(row),encode(feeds)
        self.assertEqual(prematch.audit(a,b)["status"],"SHADOW_ONLY")
        # Each substitution is invisible after conversion to binary64.
        for panel_bytes, feed_bytes in (
                (a.replace(b'"corners_o85": 0.66', b'"corners_o85": 0.6600000000000000001'), b),
                (a, b.replace(b'"p": 0.58', b'"p": 0.5799999999999999999'))):
            self.assertEqual(prematch.audit(panel_bytes,feed_bytes),
                             dict(status="ABSTAIN",reason="feed_deviation"))

    def test_ulp(self):
        for start,end in ((.58,.66),(.56,.64),(.40,.48)):
            self.assertTrue(within(.08, start, end))
            self.assertTrue(within(.08, end, start))
            self.assertFalse(within(.08, start, math.nextafter(end, math.inf)))
            self.assertTrue(within(.08, start, math.nextafter(end, 0)))

    def test_rates_on_both_sides(self):
        row,feeds = inputs("base")
        feeds["gol"]["rates"]["first"] = 1.1500005
        self.assertEqual(prematch.audit(encode(row),encode(feeds))["status"], "SHADOW_ONLY")
        feeds["gol"]["rates"]["first"] = 1.15000050001
        self.assertEqual(prematch.audit(encode(row),encode(feeds)),
                         dict(status="ABSTAIN",reason="half_rates"))
