from collections import Counter
from datetime import timedelta as td
from pathlib import Path
import shutil
import sqlite3
import tempfile
import unittest

from stage71 import Pair, utc
from stage721 import canon, calendar, verified_result, snapshot, OfflineTrial, ROOTS
from stage721_store import Ledger, digest
from stage721_sim import START, Clock, shot, game, manifest, exports, report
from stage721_stats import differences, separate, totals, intervals, sensitivity


class Calendar(unittest.TestCase):
    def select(self,rows):
        return calendar(rows,digest(rows),START-td(days=1))

    def test_iso_cap_and_order(self):
        rows=manifest()
        selected=self.select(rows)['selected']
        self.assertEqual(selected,self.select(rows[::-1])['selected'])
        self.assertEqual(len(selected),300)
        by_week=Counter(utc(g['kick']).isocalendar()[:2] for g in selected)
        self.assertEqual(max(by_week.values()),22)
        self.assertEqual(len(by_week),18)
        self.assertEqual(selected[21]['id'],'fd:100021')
        self.assertEqual(selected[22]['id'],'fd:100024')

    def test_side_swap_boundary_and_repeats(self):
        data=self.select(manifest())
        self.assertEqual(data['repeats'],1)
        self.assertEqual(len([x for x in data['skipped'] if x['reason']=='REVIEW_REQUIRED']),2)
        rows=manifest()+[game(800,20)]
        rows.append(dict(rows[-1],kick=(START+td(weeks=21)).isoformat()))
        self.assertEqual(len([x for x in self.select(rows)['skipped'] if x['reason']=='REVIEW_REQUIRED']),4)

    def test_outside_window(self):
        rows=manifest()
        for g in rows:
            if g['id']=='fd:100901':
                g['kick']=(START+td(hours=72,seconds=1)).isoformat()
        self.assertFalse(any(x['reason']=='REVIEW_REQUIRED' for x in self.select(rows)['skipped']))

    def test_unsupported_calendar(self):
        for fid in ('ol:1','bsd:1','fd:0','abc','fd:-2'):
            with self.assertRaises(ValueError):
                self.select([dict(game(1,0),id=fid)]+manifest())

    def test_late_small_mutated(self):
        rows=manifest()
        with self.assertRaisesRegex(ValueError,'calendar_changed'):
            calendar(rows[:-1],digest(rows),START-td(days=1))
        with self.assertRaisesRegex(ValueError,'late_calendar'):
            calendar(rows,digest(rows),START-td(minutes=62))
        with self.assertRaisesRegex(ValueError,'insufficient_calendar'):
            self.select([game(i,i%12) for i in range(300)])


class Settlement(unittest.TestCase):
    def setUp(self):
        self.g=canon(game(1,0))
        self.t=START+td(hours=4)
        self.e=[report(self.g,r,'FINISHED',[2,1]) for r in ROOTS]

    def test_two_independent_confirmations(self):
        self.assertEqual(verified_result(self.g,self.e,self.t,None)[0],'settle')
        for data in [self.e[:1],[self.e[0]]*2]:
            with self.assertRaises(ValueError):
                verified_result(self.g,data,self.t,None)

    def test_mismatch(self):
        for field,value in [('score',[3,1]),('score',[True,1]),('duration','PENALTY'),
                            ('upstream','provider-A'),('status','LIVE'),('reason',''),
                            ('game',game(2,0)),('issued',(START+td(hours=1)).isoformat())]:
            with self.subTest(field=field),self.assertRaises(ValueError):
                verified_result(self.g,[self.e[0],dict(self.e[1],**{field:value})],self.t,None)

    def test_corrections(self):
        _,prior=verified_result(self.g,self.e,self.t,None)
        revised=[report(self.g,r,'FINISHED',[0,1],6) for r in ROOTS]
        self.assertEqual(verified_result(self.g,revised,START+td(hours=7),prior)[0],'amend')
        self.assertEqual(prior['score'],[2,1])
        with self.assertRaisesRegex(ValueError,'expired'):
            verified_result(self.g,revised,START+td(days=7,seconds=1),prior)
        with self.assertRaisesRegex(ValueError,'stale_revision'):
            verified_result(self.g,self.e,self.t,prior)

    def test_no_veto_of_loss(self):
        _,prior=verified_result(self.g,self.e,self.t,None)
        for state in ['VOID','ABANDONED','POSTPONED']:
            data=[report(self.g,r,state,None,4) for r in ROOTS]
            self.assertEqual(verified_result(self.g,data,self.t,None)[0],state.lower())
            with self.assertRaisesRegex(ValueError,'selective_exclusion'):
                verified_result(self.g,data,self.t,prior)


class Files(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.a=Path(tmp.name)/'trial.db'
        self.b=self.a.parent/'separate'/'proof.db'
        self.clock=Clock()
        self.ledger=Ledger(self.a,self.b,self.clock,create=True)
        self.addCleanup(self.ledger.close)
        self.rows=manifest()
        self.sources=exports(self.rows)

    def trial(self):
        return OfflineTrial(self.ledger,self.rows,self.sources)

    def test_calendar_or_result_substitution(self):
        self.rows.pop()
        with self.assertRaisesRegex(ValueError,'calendar_changed'):
            self.trial()
        self.rows=manifest()
        self.sources[ROOTS[0]].clear()
        with self.assertRaisesRegex(ValueError,'evidence_pin'):
            self.trial()

    def test_stale_head_and_replacement(self):
        before=self.ledger.receipt
        self.trial()
        with self.assertRaisesRegex(ValueError,'checkpoint'):
            Ledger(self.a,self.b,self.clock,checkpoint=before)
        with self.assertRaises(ValueError):
            Ledger(self.a,self.a,self.clock,create=True)
        for sql in ['DELETE FROM events','UPDATE proof.receipts SET head="x"',
                    'INSERT OR REPLACE INTO events SELECT * FROM events']:
            with self.assertRaises(sqlite3.IntegrityError):
                self.ledger.db.execute(sql)

    def test_rollback(self):
        self.trial()
        old=self.a.with_suffix('.old')
        shutil.copyfile(self.a,old)
        self.ledger.append('review','fd:1',{})
        with self.assertRaises(ValueError):
            Ledger(old,self.b,self.clock,checkpoint=self.ledger.receipt)

    def test_clock_restart_and_drift(self):
        self.trial()
        for drift in (-3,3,3600):
            self.clock.drift=drift
            with self.assertRaisesRegex(ValueError,'clock_jump'):
                self.ledger.verify()
        self.clock.drift=0
        self.clock.boot='reboot'
        with self.assertRaisesRegex(ValueError,'clock_jump'):
            self.ledger.verify()

    def test_failed_first_attempt_restart(self):
        t=self.trial()
        self.clock.t=START-td(minutes=62)
        def down(*args):
            raise TimeoutError
        t.tick(down)
        self.assertEqual(sum(t.attempts.values()),22)
        ledger=Ledger(self.a,self.b,self.clock,checkpoint=self.ledger.receipt)
        self.addCleanup(ledger.close)
        resumed=OfflineTrial(ledger,self.rows,self.sources)
        read=lambda g,s,n:shot(g,self.clock.t)
        resumed.tick(read)
        self.assertFalse(resumed.slots)
        self.clock.t+=td(seconds=45)
        resumed.tick(read)
        self.assertEqual(len(resumed.slots),22)
        resumed.tick(read)
        self.assertEqual(sum(resumed.attempts.values()),44)
        with self.assertRaisesRegex(ValueError,'parallel'):
            self.ledger.append('review','key',{})

    def test_missed_window(self):
        t=self.trial()
        self.clock.t=START-td(minutes=59)
        t.tick(lambda *args:self.fail('late read'))
        self.assertEqual(t.health['miss'],22)
        with self.assertRaisesRegex(ValueError,'open_trial'):
            t.closed_pairs(30)

    def test_invalid_data(self):
        g=canon(game(1,0))
        end=START-td(minutes=30)
        with self.assertRaisesRegex(ValueError,'stale'):
            snapshot(g,shot(g,end-td(seconds=121)),end,end)
        with self.assertRaisesRegex(ValueError,'fixture'):
            snapshot(g,shot(game(2,0),end),end,end)
        with self.assertRaisesRegex(ValueError,'hash'):
            snapshot(g,dict(shot(g,end),sha256='0'*64),end,end)

    def test_amend_persistence_and_conflict(self):
        t=self.trial()
        self.clock.t=START+td(days=1)
        t.ingest('fd:100007',0)
        t.ingest('fd:100007',1)
        with self.assertRaisesRegex(ValueError,'result_review'):
            t.ingest('fd:100008',0)
        with self.assertRaisesRegex(ValueError,'revision_sequence'):
            t.ingest('fd:100007',1)
        self.ledger.verify()
        self.assertEqual(self.ledger.rows[1]['data']['score'],[0,2])
        self.assertEqual(self.trial().results['fd:100007']['data']['score'],[2,0])
        self.assertIn('fd:100008',self.trial().blocks)


class Robustness(unittest.TestCase):
    def pairs(self):
        return [Pair(f'fd:{i+1}',None,START+td(weeks=i),None,
                     (.5,.25,.25),(.7,.15,.15),0) for i in range(12)]

    def test_bounds_and_recomputed_ece(self):
        pairs=self.pairs()
        r=sensitivity(pairs,12)
        self.assertAlmostEqual(r['observed']['ece'],-.2)
        self.assertAlmostEqual(r['observed']['brier'],.135-.375)
        self.assertGreater(r['adverse_10pct_upper']['log_loss'],0)
        self.assertEqual(r['adverse_actual_upper'],r['observed'])
        ci=intervals(pairs)
        self.assertAlmostEqual(ci['ece'][0],-.2)
        self.assertAlmostEqual(ci['brier'][1],-.24)

    def test_no_weekly_pseudoreplication(self):
        with self.assertRaisesRegex(ValueError,'few_weeks'):
            intervals(self.pairs()[:-1]*30)

    def test_bin_cancellation(self):
        a=Pair('fd:1',None,START,None,(.5,.25,.25),(.8,.1,.1),0)
        b=Pair('fd:2',None,START,None,(.5,.25,.25),(.8,.1,.1),1)
        self.assertAlmostEqual(differences(totals([v for _,v in separate([a,b])]))['ece'],.3)
