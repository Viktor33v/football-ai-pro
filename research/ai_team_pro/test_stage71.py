from dataclasses import replace
from datetime import timedelta
import math
import unittest

from stage71 import (utc, Pair, compare, family, holm, bootstrap, binary, INSUFFICIENT,
                     calibration, vector, Point)

END = utc('2026-10-01T00:00:00Z')


def sample(n=300, classes=3):
    pairs=[]
    for i in range(n):
        kick = END-timedelta(days=i%120+1)
        y = i%classes
        a = (1/classes,)*classes
        b = tuple(.995 if j==y else .005/(classes-1) for j in range(classes))
        pairs.append(Pair(f'fd:{i+1}',kick-timedelta(hours=1),kick,kick+timedelta(hours=2),a,b,y))
    return pairs


class Statistics71(unittest.TestCase):
    def test_offset_and_inclusive_cutoff(self):
        x = replace(sample(1)[0],predicted_at='2026-10-01T01:00:00+06:00',
                    kickoff='2026-09-30T22:00:00Z',result_known_at='2026-10-01T06:00:00+06:00')
        self.assertEqual(compare('1X2',[x],1,END)['baseline']['n'],1)
        for row in (replace(x,predicted_at=x.kickoff),replace(x,result_known_at=x.kickoff),
                    replace(x,result_known_at=END+timedelta(microseconds=1))):
            with self.assertRaisesRegex(ValueError,'chronology'):
                compare('1X2',[row],1,END)

    def test_invalid_time(self):
        for t in ('2026-01-01','2026-01-01T00:00:00','2026-01-01T00:00:00-00:00',
                  '2026-01-01T00:00:00+00:60',END.replace(tzinfo=None)):
            with self.assertRaises(ValueError):
                utc(t)

    def test_alias_duplicate(self):
        x = sample(1)[0]
        with self.assertRaisesRegex(ValueError,'duplicate_fixture'):
            compare('1X2',[x,replace(x,fixture=' FD:00001 ')],2,END)

    def test_invalid_probability(self):
        for v in (-.1,1.1,True,float('inf'),float('nan'),'0.3'):
            with self.assertRaises(ValueError):
                binary(v)
            with self.assertRaises(ValueError):
                vector((0.,v,.5),3)
        with self.assertRaises(ValueError):
            vector((.2,.4,.5),3)

    def test_calibration_gap(self):
        # One correct, one wrong. Mean absolute error would give a different answer.
        r = calibration([Point(0,binary(.8),1,'a'),Point(1,binary(.7),0,'b')])
        self.assertEqual(r['gap'],.25)

    def test_binary_scores_thresholds(self):
        a,b = sample(2,2)
        r = compare('binary',[replace(a,challenger=binary(.7)),
                              replace(b,challenger=binary(.95))],4,END)['challenger']
        self.assertAlmostEqual(r['brier'],(.7**2+.05**2)/2)
        self.assertAlmostEqual(r['log_loss'],-math.log(.3*.95)/2)
        self.assertAlmostEqual(r['ece'],.375)
        self.assertEqual(r['thresholds']['70']['coverage'],.5)
        self.assertEqual(r['thresholds']['95']['coverage'],.25)
        self.assertEqual(r['thresholds']['95']['status'],INSUFFICIENT)

    def test_holm_stepdown(self):
        adjusted = holm(dict(a=.011,b=.012,c=.04,d=.1))
        self.assertAlmostEqual(adjusted['a'],.044)
        self.assertEqual(adjusted['a'],adjusted['b'])
        self.assertAlmostEqual(adjusted['c'],.08)
        self.assertGreater(holm(dict(a=.03,b=1.))['a'],.05)

    def test_cluster_weights(self):
        r = bootstrap({i:([1.]*11 if i==0 else [-1.]) for i in range(12)})
        self.assertEqual(r['delta'],0)
        self.assertGreater(r['upper95'],0)

    def test_no_false_admission(self):
        x = sample()
        for pairs in (x[:269], [replace(r,outcome=1) for r in x],
                      [replace(x[0],fixture=r.fixture) for r in x], []):
            self.assertEqual(family({'m':('1X2',300)},{'m':pairs},END)['m']['status'],INSUFFICIENT)
        for pairs in ([replace(r,challenger=r.baseline) for r in x],
                      [replace(r,challenger=r.baseline,baseline=r.challenger) for r in x]):
            self.assertEqual(family({'m':('1X2',300)},{'m':pairs},END)['m']['status'],'NO_IMPROVEMENT')

    def test_positive_control(self):
        r = family({'m':('1X2',300),'b':('binary',100)},{'m':sample(),'b':sample(100,2)},END)
        self.assertEqual([r[k]['status'] for k in ('m','b')],['RESEARCH_PASS']*2)

    def test_ece_veto_despite_better_log_loss(self):
        rows = [replace(r,challenger=tuple(.95 if j==r.outcome else .025 for j in range(3)))
                for r in sample()]
        r = family({'m':('1X2',300)},{'m':rows},END)['m']
        self.assertLess(r['bootstrap']['upper95'],0)
        self.assertEqual(r['status'],'NO_IMPROVEMENT')

    def test_incomplete_family_not_dropped(self):
        r = family({'m':('1X2',300),'missing':('binary',100)}, {'m':sample()}, END)
        self.assertEqual(r['missing']['holm_p'],1)
        self.assertEqual(r['missing']['status'],INSUFFICIENT)
        self.assertEqual(r['m']['holm_p'],2*r['m']['bootstrap']['p'])
