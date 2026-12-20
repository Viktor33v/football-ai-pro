import math
import unittest
from unittest.mock import patch
import stage6 as s
from stage6_check import arithmetic, locked_plan
from quality import Reject


class Stage6(unittest.TestCase):
    def test_freeze(self):
        self.assertEqual(locked_plan()['plan']['n'],122)

    def test_recover_rates(self):
        expected,a,b = s.law(1.9,.8)
        m = {'ТБ 2.5':s.over(2.7,2.5),'Ф1 -1.5':a,'Ф2 -1.5':b,
             'Ф1 +1.5':1-b,'Ф2 +1.5':1-a}
        for x,y in zip(expected,s.football(m)):
            self.assertAlmostEqual(x,y,11)
        self.assertAlmostEqual(s.law(.8,1.9)[0][2],expected[0])
        with self.assertRaisesRegex(Reject,'handicap_identity'):
            s.football(dict(m, **{'Ф1 +1.5':.1}))

    def test_simplex(self):
        for v in ((.3,.2,.4), (math.nan,.2,.8), (-.1,.2,.9), (True,0,0)):
            with self.assertRaises(ValueError):
                s.vector(v)

    def test_proper_scores(self):
        r = arithmetic([((.5,.25,.25),0)])
        self.assertEqual(r['brier'],.375)
        self.assertAlmostEqual(r['log_loss'],math.log(2))
        self.assertEqual(r['ece'],.5)
        self.assertEqual(arithmetic([])['ece'],None)

    def test_deviation(self):
        p = (.5,.25,.25)
        self.assertEqual(len(s.pools(p,(.58,.17,.25))),2)
        self.assertFalse(s.pools(p,(.58000001,.16999999,.25)))
        self.assertFalse(s.pools(p,(.5,.15,.35)))

    def test_chronology(self):
        game = ('2026-12-01T00:00:00+00:00','a','b')
        for t in (game[0],s.CUT.isoformat()):
            with self.assertRaisesRegex(Reject,'future_result'):
                s.outcome(game,['a'],{'a':dict(available=t,ht_ft='0 0 1 1')},True)

    def test_training_reads_only_train(self):
        calls = []
        def restricted(folder,name):
            calls.append(name)
            if name not in ('train.csv','train_labels.csv'):
                raise AssertionError('leak')
            return []
        with patch.object(s,'read',restricted), self.assertRaisesRegex(Reject,'training_support'):
            s.fit(None)
        self.assertEqual(calls,['train.csv','train_labels.csv'])

    def test_no_version_vote(self):
        def row(m,p,model):
            return dict(archive='Tactic_demo',fixture='x',kickoff='2026-12-14T00:00:00Z',
                        known='2026-12-13T00:00:00Z',home='a',away='b',market=m,
                        model=model,p=p,id=m+model)
        rows = [row(k,p,v) for v in ['v2','v1'] for k,p in
                [('home',.2),('draw',.5),('away',.3)]]
        g = s.groups(rows,False)
        self.assertEqual(len(next(iter(g.values()))),1)
        with self.assertRaisesRegex(Reject,'duplicate_market'):
            s.groups(rows+rows,False)

    def test_zero_coverage(self):
        self.assertIsNone(s.scores([])['brier'])

    def test_tactic_passthrough(self):
        p = (.1,.3,.6)
        r = s.predict({'Tactic_demo':(None,None,None,p)},locked_plan()['plan'])
        self.assertEqual(r['tactic'],p)
        self.assertNotIn('linear',r)
