"""Offline V5 protocol tests. No holdout outcomes needed for these checks."""
from dataclasses import replace
import json
import math
import socket
import unittest
from unittest.mock import patch

import selective as s
import selective_data as d
import selective_stats as st
import selective_report as report
from quality import Reject
from transport import Stop


def point(x, hit=True, week=0, case="sim-a"):
    return st.Point(week, (1-x, x), int(hit), case)


class Markets(unittest.TestCase):
    def test_flags(self):
        self.assertEqual(d.settle((1, 0, 1, 1)), (0, 1,0,0, 1,0,1,1,1,1, 0,1,0,1))
        self.assertEqual(d.settle((0, 0, 0, 0)), (1, 0,1,0, 0,0,0,0,0,0, 0,1,0,1))
        self.assertEqual(d.settle((0, 2, 1, 1)), (2, 0,0,1, 1,1,1,1,1,1, 0,0,1,1))

    def test_handicap_boundaries(self):
        for margin in range(-3, 4):
            bets = d.settle((max(0, margin), max(0, -margin), 0, 0))[-4:]
            self.assertEqual(bets, tuple(map(int, (margin-1.5>0, margin+1.5>0,
                                                   -margin-1.5>0, -margin+1.5>0))))

    def test_every_score_atom(self):
        for i, score in enumerate(d.SCORES):
            p = d.project(tuple(float(i==k) for k in range(len(d.SCORES))))
            for row, y in zip(p, d.settle(score), strict=True):
                self.assertEqual(row[y], 1)

    def test_joint_calibration(self):
        p = d.project(d.forecast(12).laws[0])
        q = d.project(d.forecast(13).laws[1])
        for weight in (0., .1, .9, 1.):
            v = s.shrink(p, q, weight)
            for j in range(3):
                self.assertAlmostEqual(v[0][j], v[j+1][1])
            self.assertAlmostEqual(v[10][1]+v[13][1], 1.)
            self.assertAlmostEqual(v[11][1]+v[12][1], 1.)
            self.assertLessEqual(v[7][1], v[4][1])

    def test_bad_score(self):
        for bad in ((0,0,1,True), (-1,0,0,0), (0,0), (1.,1,0,0)):
            with self.assertRaises(Reject):
                d.settle(bad)

    def test_joint_invalid(self):
        for bad in (True, math.nan, math.inf, -1., 10**5000, .1):
            with self.assertRaises(ValueError):
                d.project((bad,)+(0.,)*(len(d.SCORES)-1))


class Statistics(unittest.TestCase):
    def test_binary(self):
        z = st.scores([point(.8), point(.8, False)])
        self.assertAlmostEqual(z["brier"], .34)
        self.assertAlmostEqual(z["ece"], .30)
        self.assertAlmostEqual(z["log_loss"], -math.log(.16)/2)

    def test_multiclass(self):
        z = st.scores([st.Point(3, (.1, .7, .2), 2, "a")])
        self.assertAlmostEqual(z["brier"], 1.14)
        self.assertAlmostEqual(z["ece"], .7)
        self.assertAlmostEqual(z["log_loss"], -math.log(.2))

    def test_binned_ece(self):
        self.assertAlmostEqual(st.scores([point(.91),point(.72, False)])["ece"], .405)

    def test_clipped_log(self):
        z = st.scores([point(1., False)])
        self.assertEqual(z["clipped"], 1)
        self.assertAlmostEqual(z["log_loss"], 15*math.log(10))

    def test_reject_bad_point(self):
        for p, y in [((.4,.5),1), ((.5,.5), True), ((1.,0.),2), ((.8, math.nan),0)]:
            with self.assertRaises(ValueError):
                st.Point(0,p,y,"a")

    def test_tied_aurc(self):
        a, b, c = point(.9), point(.9,False), point(.7)
        curve, area = st.risk_curve([a,b,c])
        self.assertEqual([p["n"] for p in curve], [2,3])
        self.assertEqual((curve, area), st.risk_curve([c,b,a]))
        self.assertAlmostEqual(area, 4/9)

    def test_nonmonotone(self):
        curve, area = st.risk_curve([point(.95), point(.85,False), point(.75)])
        self.assertEqual([p["risk"] for p in curve], [0, .5, 1/3])
        self.assertAlmostEqual(area, 5/18)

    def test_empty(self):
        z = st.accuracy([], range(4), 4)
        self.assertEqual((z["n"],z["accuracy"],z["ci95_low"],z["ci95_high"]), (0,None,None,None))
        self.assertEqual(st.risk_curve([]), ([], None))

    def test_small_sample(self):
        z = st.accuracy([point(.99)], range(40), 400)
        self.assertEqual(z["coverage"], 1/400)
        self.assertEqual((z["ci95_low"],z["ci95_high"]), (0,1))
        self.assertIsNone(z["boot_low"])

    def test_resample_blocks_not_games(self):
        rows = [point(.9), point(.75), point(.8,False,1)]
        n, y = st.blocks(rows, range(2))
        self.assertEqual((n,y), ((2,1), (2,0)))
        self.assertAlmostEqual(st.effective(n), 1.8)
        self.assertEqual(st.bootstrap(n,y), (0,1,2000))
        self.assertEqual(st.draws(2),st.draws(2))

    def test_ratio_of_totals(self):
        with patch.object(st,"draws",return_value=((0,1),)*2000):
            self.assertEqual(st.bootstrap((8,1),(8,0)), (8/9,8/9,2000))

    def test_blocks_not_rows(self):
        a = st.evidence([point(.99)]*800,range(1))
        self.assertEqual(a["cal_effective"], 1)
        self.assertEqual(st.gate_reason(a,70),"insufficient_blocks")

    def test_bonferroni(self):
        self.assertEqual((st.GATE_FAMILY,st.PAIRS,st.MIN_EFFECTIVE),(174,28,284))
        self.assertGreater(st.radius(283,174,tails=1), .12)
        self.assertLess(st.radius(284,174,tails=1), .12)
        rows = [point(.98,week=i) for i in range(300)]
        g = st.evidence(rows,range(300))
        self.assertAlmostEqual(g["cal_lower"], 1-math.sqrt(math.log(3480)/600))
        self.assertEqual(st.gate_reason(g,90),"lower_bound")
        self.assertEqual(st.gate_reason(g,85),"eligible")

    def test_pair_order(self):
        a, b = point(.9),point(.6)
        self.assertAlmostEqual(st.paired([a],[b],range(1))["delta_brier"], -.15)
        for invalid in (replace(b,case="x"), replace(b,week=1), replace(b,y=0)):
            with self.assertRaises(Reject):
                st.paired([a],[invalid],range(1))

    def test_paired_cancellation(self):
        a = [point(.8, week=w) for w in range(20)]
        p = st.paired(a, a, range(20))
        self.assertEqual((p["boot_low"],p["boot_high"],p["superiority"]),(0,0,False))


class Cohort(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.batch = s.inputs("train")
        cls.labels = tuple(map(d.result,d.indices("train")))

    def reject(self, code, row):
        with self.assertRaisesRegex(Reject, code):
            d.verify_forecasts("train", (row,)+self.batch[1:])

    def test_replay_id(self):
        a,b = self.batch[:2]
        self.reject("replay", replace(a, requests=(a.requests[1],)*3))
        self.reject("unsealed", replace(a, case=b.case))

    def test_clone(self):
        a = self.batch[0]
        self.reject("provenance", replace(a,sources=(d.SOURCES[0],)*3))
        self.reject("unsealed", replace(a,laws=(a.laws[0],)*3))

    def test_window(self):
        with self.assertRaisesRegex(Reject,"cohort_size"):
            d.verify_forecasts("train",self.batch+self.batch)
        with self.assertRaisesRegex(Reject,"cohort_size"):
            d.verify_forecasts("train",self.batch[:-1])
        with self.assertRaisesRegex(Reject,"duplicate_fixture"):
            d.verify_forecasts("train",(self.batch[0],)*len(self.batch))

    def test_late(self):
        a = self.batch[0]
        self.reject("future_data", replace(a,available=a.decision))
        self.reject("late", replace(a,cutoff=a.created))
        self.reject("late", replace(a,decision=a.kickoff))
        self.reject("stale", replace(a,created=a.kickoff-5000))

    def test_future_labels(self):
        a = self.labels[0]
        for code, row in (("future_result", replace(a,available=s.inputs("cal_fit")[0].cutoff)),
                          ("join",self.labels[1]),("unsealed",replace(a,score=(8,0,8,0)))):
            with self.assertRaisesRegex(Reject, code):
                d.verified_results("train",self.batch,(row,)+self.labels[1:])

    def test_windows_disjoint(self):
        groups = list(d.WINDOWS)
        for left,right in zip(groups, groups[1:]):
            i,j = max(d.indices(left)),min(d.indices(right))
            self.assertEqual(i+1,j)
            self.assertLess(d.result(i).available,d.forecast(j).cutoff)

    def test_constant_shrinkage(self):
        row = self.batch[0]
        climate = d.project(row.laws[0])
        we = s.fit_weights([row],[(0,)*14],climate)
        self.assertEqual(we[1],0.)

    def test_baseline(self):
        p = s.climate([d.settle((1,0,0,0)), d.settle((0,1,0,0))])
        self.assertEqual(p[0],(.5,0,.5))
        self.assertEqual(p[4],(0.,1.))


class Protocol(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        original = d.result
        def guard(i):
            if i in d.indices("holdout"):
                raise AssertionError("holdout touched during fit")
            return original(i)
        s._prepared.cache_clear()
        with patch.object(d,"result",guard):
            cls.policy, cls.gates = s._locked()

    def test_precommit(self):
        self.assertEqual(len(self.gates),174)
        self.assertEqual(st.THRESHOLDS,(70,75,80,85,90,95))
        self.assertEqual(len(s._prepared()[2]), len((s.HERE/"selective_plan.json").read_text()))

    def test_mutated_plan(self):
        with patch.object(s.Path,"read_text",return_value="{}"):
            self.assertEqual(s.predict(d.forecast(6520),"1X2",70),
                             {"status":"ABSTAIN","reason":"plan_changed"})

    def test_no_outcome_access(self):
        with patch.object(d,"result",side_effect=AssertionError):
            for m in d.MARKETS:
                z = s.predict(d.forecast(6520),m,95)
                self.assertEqual(set(z),{"status","reason"})
                self.assertEqual(z["status"],"ABSTAIN")

    def test_offline(self):
        with patch.object(s,"_locked",side_effect=lambda: socket.socket()):
            with self.assertRaisesRegex(Stop,"offline_io_denied"):
                s.predict(d.forecast(6520),"P1",70)

    def test_unsupported(self):
        r = d.forecast(6520)
        for sample,m,t in ((r,"BTTS",70),(r,"X",91),(r,"X",70.),(d.forecast(0),"P2",70),
                           (replace(r, available=r.decision),"X",70),(None,"X",70)):
            z = s.predict(sample,m,t)
            self.assertEqual(set(z),{"status","reason"})
            self.assertEqual(z["status"],"ABSTAIN")

    def test_threshold_boundary(self):
        policy = s.Policy((),(),(),(tuple(("eligible",)*3 for _ in range(6)),))
        for t in st.THRESHOLDS:
            for p, status in ((t/100,"SHADOW_ONLY"), (math.nextafter(t/100,0.),"ABSTAIN")):
                self.assertEqual(s.decide(policy,0,t,(p,1-p,0.))["status"], status)

    def test_actions_consistent(self):
        rows = tuple(d.forecast(i) for i in range(6520,6530))
        preds, actions = report.select(self.policy, rows)
        statuses = set()
        for a, row in zip(actions, rows):
            for j,m in enumerate(d.MARKETS):
                for level,t in enumerate(st.THRESHOLDS):
                    out = s.predict(row,m,t)
                    self.assertEqual(out,a[j][level])
                    statuses.add(out["status"])
                    if out["status"]=="ABSTAIN":
                        self.assertEqual(set(out),{"status","reason"})
        self.assertEqual(statuses,{"ABSTAIN","SHADOW_ONLY"})
