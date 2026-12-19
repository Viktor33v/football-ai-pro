"""Post-freeze validation. Rebuild expected decisions without V5 scoring helpers."""
from collections import defaultdict
from itertools import groupby
import json
import math
import unittest

import selective as s
import selective_data as d
from selective_report import evaluate


def targets(path):
    h1, a1, h2, a2 = path
    h, a = h1+h2, a1+a2
    result = 1 if h == a else (0 if h > a else 2)
    yes = (result == 0, result == 1, result == 2, h1+a1 >= 1, h1+a1 >= 2,
           h2+a2 >= 2, min(h1+a1, h2+a2) >= 1, min(h, a) >= 1, h+a >= 3,
           h-a > 1.5, h-a > -1.5, a-h > 1.5, a-h > -1.5)
    return (result, *map(int, yes))


def alternate(row, plan):
    # Integrate each model separately over score paths, then average at market level.
    # The production calculation in this research branch averages the joint laws first.
    paths = list(map(targets, d.SCORES))
    values = []
    for j, market in enumerate(d.MARKETS):
        prior = plan["base"][j]
        m = d.SOURCES.index(plan["champion"][market])
        cols = [[], [], []]
        for k, ref in enumerate(prior):
            probabilities = [math.fsum(v for v, path in zip(law, paths) if path[j] == k)
                             for law in row.laws]
            for col, name, p in ((0, "ensemble", math.fsum(probabilities)/3),
                                 (1, d.SOURCES[m], probabilities[m])):
                w = plan["shrinkage"][name]
                cols[col].append(ref + w*(p-ref))
            cols[2].append(ref)
        values.append(cols)
    return values


class SecondHalf(unittest.TestCase):
    def test_one_goal(self):
        for path in ((1,0,1,0), (0,2,0,1), (0,0,1,0)):
            self.assertEqual(d.settle(path)[6], 0)


class Replay(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.plan = json.loads((s.HERE/"selective_plan.json").read_text())
        cls.tables, cls.seals = evaluate()
        cls.agree = []
        cls.raw = defaultdict(list)
        for i in range(6520,8080):
            y = targets(d.result(i).score)
            row = d.forecast(i)
            columns_by_market = alternate(row, cls.plan)
            ok = True
            for k in range(3):
                raw = [sum(v for v, path in zip(law, d.SCORES) if targets(path)[0] == k)
                       for law in row.laws]
                base = cls.plan["base"][0][k]
                calibrated = [base + (v-base)*cls.plan["shrinkage"][name]
                              for name, v in zip(d.SOURCES, raw)]
                for values in (raw, calibrated):
                    ok &= max(values)-min(values) <= .08
                    ok &= all(abs(v-columns_by_market[0][0][k]) <= .08 for v in values)
            cls.agree.append(ok)
            for j, columns in enumerate(columns_by_market):
                for m, name in enumerate(("ensemble", "best_train", "league")):
                    p = columns[m]
                    cls.raw[d.MARKETS[j],name].append((p, p.index(max(p)), y[j]))

    def test_seals(self):
        self.assertEqual(self.seals["holdout_labels"],
                         "237cb1c2cd75f063fb56a9c4cddbce8d22ea73a36acc2674cd7608a32c3c8e77")
        self.assertEqual(self.seals["actions"],
                         "f51f4bfdb1f747d479e31c07e2677a8a529ae08f2611b0659483031394b46f6e")

    def test_every_threshold(self):
        self.assertEqual(len(self.tables["thresholds"]),1032)
        seen = set()
        for r in self.tables["thresholds"]:
            key = (r["market"], r["method"], r["layer"], r["side"], r["threshold"])
            self.assertNotIn(key, seen)
            seen.add(key)
            j = d.MARKETS.index(r["market"])
            level = self.plan["thresholds"].index(r["threshold"])
            accepted = self.plan["gates"][j][level]
            sides = ("1","X","2") if j == 0 else ("NO","YES")
            hits = [choice == y for i, (p, choice, y) in enumerate(self.raw[key[:2]])
                    if p[choice] >= r["threshold"]/100
                    and (r["side"] == "ALL" or r["side"] == sides[choice])
                    and (r["layer"] != "policy" or j > 3 or self.agree[i])
                    and (r["layer"] != "policy" or accepted[choice] == "eligible")]
            n = len(hits)
            self.assertEqual((r["n"], r["correct"], r["incorrect"], r["coverage"]),
                             (n, sum(hits), n-sum(hits), n/1560), key)
            if n:
                self.assertEqual(r["accuracy"], sum(hits)/n)
                self.assertTrue(0 <= r["ci95_low"] <= r["accuracy"] <= r["ci95_high"] <= 1)
            else:
                self.assertEqual((r["ci95_low"],r["ci95_high"],r["accuracy"]),(None,None,None))

    def test_metrics(self):
        self.assertEqual(len(self.tables["metrics"]),42)
        for r in self.tables["metrics"]:
            rows = self.raw[r["market"],r["method"]]
            ll, bs = [], []
            bins = [0.]*10
            for p, choice, y in rows:
                bs.append(sum(x*x for x in p) - 2*p[y]+1)
                ll.append(-math.log(p[y]))
                bins[min(int(max(p)*10),9)] += (choice == y)-max(p)
            self.assertAlmostEqual(r["brier"],sum(bs)/len(rows)/(2 if len(p)==2 else 1),12)
            self.assertAlmostEqual(r["log_loss"],sum(ll)/len(rows),12)
            self.assertAlmostEqual(r["ece"],sum(map(abs,bins))/len(rows),12)

    def test_area(self):
        groups = self.tables["risk_coverage"]
        for r, (key, group) in zip(self.tables["metrics"],groupby(groups,
                lambda row:(row["market"],row["method"])), strict=True):
            self.assertEqual((r["market"],r["method"]),key)
            total = 0
            area = 0.
            previous = math.inf
            for point in group:
                self.assertLess(point["confidence"],previous)
                previous = point["confidence"]
                self.assertGreater(point["n"],total)
                area += (point["n"]-total)*point["errors"]/point["n"]
                total = point["n"]
            self.assertEqual(total,1560)
            self.assertAlmostEqual(area/1560,r["aurc"],12)

    def test_counts_and_refusals(self):
        self.assertEqual(len(self.tables["refusals"]),84)
        for r in self.tables["refusals"]:
            self.assertEqual(r["selected"]+r["below_threshold"]+r["insufficient_blocks"]
                             +r["lower_bound"]+r["disagreement"]+r["pool_conflict"],1560)
            if r["threshold"] >= 90:
                self.assertEqual(r["selected"],0)

    def test_paired(self):
        brier = {(r["market"],r["method"]):r["brier"] for r in self.tables["metrics"]}
        self.assertEqual(len(self.tables["paired"]),28)
        for r in self.tables["paired"]:
            delta = brier[r["market"],"ensemble"]-brier[r["market"],r["competitor"]]
            self.assertAlmostEqual(r["delta_brier"],delta,12)
            width = (4 if r["market"]=="1X2" else 2)*math.sqrt(math.log(1120)/312)
            self.assertAlmostEqual(r["simultaneous_high"],delta+width,12)

    def test_calibration_rules(self):
        self.assertEqual(len(self.tables["calibration"]),174)
        for r in self.tables["calibration"]:
            lo = max(0, r["cal_correct"]/r["cal_n"]-math.sqrt(math.log(3480)/(2*r["cal_effective"])))
            code = ("insufficient_blocks" if r["cal_effective"]<284 else
                    "eligible" if lo >= r["threshold"]/100 else "lower_bound")
            self.assertEqual(r["reason"],code)
