from datetime import timedelta
from decimal import Decimal, localcontext
import math
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import stage72 as s
import stage72_forward as fw
from stage71 import utc, INSUFFICIENT

KICK = utc('2027-03-01T18:00:00Z')
M = dict(zip(('ТБ 0.5 1Т','ТБ 2.5','Обе забьют','Ф1 -1.5','Ф2 -1.5','Ф1 +1.5','Ф2 +1.5'),
             (.6,.52,.48,.25,.14,.86,.75)))


def oracle(h,a,rho):
    """Direct high precision bivariate PMF, no Stage 6 helpers."""
    with localcontext() as ctx:
        ctx.prec=55
        h,a,rho=map(lambda v:Decimal(str(v)),(h,a,rho))
        corr={(0,0):1-h*a*rho,(0,1):1+h*rho,(1,0):1+a*rho,(1,1):1-rho}
        p=[Decimal(0)]*3
        z=(-h-a).exp()
        def terms(rate):
            return [Decimal(1)]+[rate**i/math.factorial(i) for i in range(1,90)]
        away=terms(a)
        for i,x in enumerate(terms(h)):
            for j,y in enumerate(away):
                p[1+(j>i)-(i>j)]+=z*x*y*corr.get((i,j),1)
        return tuple(map(float,p))


def archive_rows(minutes,version):
    when=(KICK-timedelta(minutes=minutes)).isoformat()
    return [dict(archive=s.F,fixture='fd:99',home='A',away='B',known=when,created=when,
                 first_commit=when,kickoff=KICK.isoformat(),model=version,id=version+k,
                 market=k,p=v,forecast_url='https://github.com/Viktor33v/football-ai-pro/blob/'
                 +'a'*40+'/state/forward28.json') for k,v in M.items()]


class Models(unittest.TestCase):
    def test_poisson_dc_reference(self):
        for x,y in [(0,0),(.1,2.3),(1.1,1.1),(6,6),(12,0),(2.5,1.3)]:
            base=s.old.law(x,y)[0]
            for rho in (0,-.05,.01):
                p=s.dc(x,y,base,rho)
                for observed,expected in zip(p,oracle(x,y,rho)):
                    self.assertAlmostEqual(observed,expected,13)
        with self.assertRaisesRegex(ValueError,'dc_factors'):
            s.dc(6,6,(.3,.4,.3),.1)

    def test_log_pool(self):
        for a,b in [((.4,.3,.3),(.45,.25,.3)),((0,.5,.5),(0,.55,.45)),
                    ((1e-250,.5,.5),(1e-250,.5,.5))]:
            p=s.old.pools(a,b)['log']
            expected=[math.sqrt(x)*math.sqrt(y) for x,y in zip(a,b)]
            self.assertAlmostEqual(sum(p),1,14)
            for x,y in zip(p,expected):
                self.assertTrue(math.isclose(x,y/sum(expected),rel_tol=1e-12))

    def test_odds_and_provenance(self):
        self.assertAlmostEqual(s.margin([2,3,5]),1/30)
        with self.assertRaisesRegex(ValueError,'margin'):
            s.model_vector((.5,1/3,.2),'poisson')
        with self.assertRaisesRegex(ValueError,'unknown'):
            s.model_vector((.5,.25,.25),'bookmaker')
        rows=archive_rows(30,'V32')
        rows[0]['forecast_url']='https://example.invalid/odds'
        with self.assertRaisesRegex(ValueError,'provenance'):
            s.latest(rows)

    def test_crosswalk(self):
        for fd,ol,league,t,h,a in s.PAIRS:
            self.assertEqual(s.identity(fd,t,h,a),s.identity(ol,t,h,a))
            with self.assertRaisesRegex(ValueError,'conflict'):
                s.identity(ol,t,a,h)
            with self.assertRaisesRegex(ValueError,'conflict'):
                s.identity(fd,utc(t)+timedelta(seconds=1),h,a)
        self.assertEqual(s.identity(' OL:083273 ','2026-12-19T01:30:00+06:00',
                                    ' Bayern   Munich ','Werder Bremen')[0],'fd:565894')

    def test_latest_complete_asof(self):
        rows=archive_rows(60,'V32')+archive_rows(30,'V33')+archive_rows(29,'V33.1')
        self.assertEqual(s.latest(rows)['fd:99'][s.F]['model'],'V33')
        self.assertEqual(s.latest(rows[::-1],60)['fd:99'][s.F]['model'],'V32')
        self.assertEqual(s.latest(rows[:-1],10)['fd:99'][s.F]['model'],'V33')
        with self.assertRaisesRegex(ValueError,'duplicate'):
            s.latest(rows+rows)
        rows[-1]['kickoff']=(KICK+timedelta(minutes=5)).isoformat()
        with self.assertRaisesRegex(ValueError,'change'):
            s.latest(rows)

    def test_paired_tamper(self):
        with patch.object(s.stage6_check,'replay',return_value={}):
            with self.assertRaisesRegex(ValueError,'paired_changed'):
                s.verify_stage6(None)


class Journal(unittest.TestCase):
    def setUp(self):
        tmp=TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path=Path(tmp.name)/'trial.db'
        self.start=fw.create(self.path)
        with patch.object(fw,'clock',return_value=KICK-timedelta(days=1)):
            self.head=fw.register(self.path,self.start,'fd:42',KICK,'A','B')

    def snapshot(self,t):
        data=dict(fixture='fd:42',kickoff=KICK.isoformat(),home='A',away='B',
                  observed=t.isoformat(),available=t.isoformat(),markets=dict(M),
                  model='V33.1',source='Football')
        return dict(data,evidence_sha256=fw.digest(data))

    def test_all_stages_and_result(self):
        for stage in (60,30,10):
            t=KICK-timedelta(minutes=stage)
            with patch.object(fw,'clock',return_value=t):
                self.head=fw.record(self.path,self.head,stage,self.snapshot(t))
                with self.assertRaisesRegex(ValueError,'duplicate_prediction'):
                    fw.record(self.path,self.head,stage,self.snapshot(t))
        t=KICK+timedelta(hours=2)
        result=dict(fixture='fd:42',kickoff=KICK.isoformat(),home='a',away='b',score=(1,0),
                    known=t.isoformat(),status='FINISHED',duration='REGULAR')
        with patch.object(fw,'clock',return_value=t):
            args=('fd:42',KICK,'A','B',(1,0),t,fw.digest(result))
            self.head=fw.settle(self.path,self.head,*args)
            with self.assertRaisesRegex(ValueError,'duplicate_result'):
                fw.settle(self.path,self.head,*args)
            self.assertEqual(fw.assess(self.path,self.head)['status'],INSUFFICIENT)
            with fw.session(self.path,self.head) as (_,state,_seq):
                self.assertEqual([len(state[k]) for k in fw.TABLES],[1,3,1])

    def test_tamper_and_backfill(self):
        t=KICK-timedelta(minutes=30)
        x=self.snapshot(t)
        with patch.object(fw,'clock',return_value=t+timedelta(seconds=1)):
            with self.assertRaisesRegex(ValueError,'outside_window'):
                fw.record(self.path,self.head,30,x)
            x['markets']['ТБ 2.5']=.3
            with self.assertRaisesRegex(ValueError,'snapshot_hash'):
                fw.record(self.path,self.head,30,x)
            with self.assertRaisesRegex(ValueError,'result_clock'):
                fw.settle(self.path,self.head,'fd:42',KICK,'A','B',(0,0),t,
                          fw.digest(dict(fixture='fd:42',kickoff=KICK.isoformat(),home='a',
                                         away='b',score=(0,0),known=t.isoformat(),
                                         status='FINISHED',duration='REGULAR')))

    def test_chain_and_sql(self):
        with self.assertRaises(FileExistsError):
            fw.create(self.path)
        with self.assertRaisesRegex(ValueError,'stale'):
            fw.assess(self.path,self.start)
        db=sqlite3.connect(self.path)
        self.addCleanup(db.close)
        for stmt in ('UPDATE fixtures SET body="x"','DELETE FROM fixtures',
                     'INSERT OR REPLACE INTO fixtures SELECT * FROM fixtures'):
            with self.assertRaises(sqlite3.IntegrityError):
                db.execute(stmt)
            db.rollback()
        db.execute('DROP TRIGGER fixtures_DELETE')
        db.execute('DELETE FROM fixtures')
        db.commit()
        with self.assertRaisesRegex(ValueError,'truncated'):
            fw.assess(self.path,self.head)

    def test_duplicate_registration_and_time_shift(self):
        t=KICK-timedelta(hours=3)
        with patch.object(fw,'clock',return_value=t):
            for fid,kick in [('fd:0042',KICK+timedelta(hours=1)),('fd:43',KICK)]:
                with self.assertRaisesRegex(ValueError,'duplicate_fixture'):
                    fw.register(self.path,self.head,fid,kick,'A','B')
            with self.assertRaisesRegex(ValueError,'registration_closed'):
                fw.register(self.path,self.head,'fd:44',t+timedelta(minutes=62),'C','D')

    def test_forward_refuses_stale_or_invalid_data(self):
        t=KICK-timedelta(minutes=30)
        with patch.object(fw,'clock',return_value=t):
            with self.assertRaisesRegex(ValueError,'outside_window'):
                fw.record(self.path,self.head,30,self.snapshot(t-timedelta(seconds=121)))
            snap=self.snapshot(t)
            snap.pop('evidence_sha256')
            snap['markets']['Обе забьют']=1.01
            snap['evidence_sha256']=fw.digest(snap)
            with self.assertRaises(ValueError):
                fw.record(self.path,self.head,30,snap)
            self.assertEqual(fw.assess(self.path,self.head)['registered'],1)
