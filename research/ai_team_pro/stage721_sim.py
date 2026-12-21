"""Deterministic fault injection in disposable offline files only."""
from collections import Counter, defaultdict
from datetime import timedelta as td
from pathlib import Path
import json
import random
import shutil
import tempfile
import sys

from stage721 import OfflineTrial, ROOTS, STAGES, ATTEMPTS
from stage721_store import Ledger, digest, utc
from stage721_stats import assess
from stage72 import old
from functools import lru_cache

START=utc('2027-01-04T18:00:00Z')


class Clock:
    def __init__(self):
        self.origin = self.t = START-td(days=7)
        self.drift = 0
        self.boot = 'simulation'

    def __call__(self):
        return self.t+td(seconds=self.drift),int((self.t-self.origin).total_seconds()*1e9),self.boot


def game(i, week):
    return dict(id=f'fd:{100000+i}',home=f'Home {i}',away=f'Away {i}',
                kick=(START+td(weeks=week)).isoformat())


def manifest():
    rows = []
    for week,n in enumerate([24]+[17]*6+[16]*11):
        for _ in range(n):
            rows.append(game(len(rows),week))
    a = game(900,0)
    b = dict(a,id='fd:100901',home=a['away'],away=a['home'],kick=(START+td(hours=72)).isoformat())
    rows.extend([a,b,dict(rows[1])])
    random.Random(721).shuffle(rows)
    return rows


def report(g,source,status,score,hours=3):
    return dict(source=source,upstream={'score-a':'provider-A','score-b':'provider-B'}[source],
                game=g,status=status,score=score,duration='REGULAR' if score is not None else None,
                issued=(utc(g['kick'])+td(hours=hours)).isoformat(),reason='synthetic '+status)


def exports(rows):
    files = {r:{} for r in ROOTS}
    for g in rows:
        i = int(g['id'].split(':')[1])-100000
        state = {4:'POSTPONED',5:'ABANDONED',6:'VOID'}.get(i,'FINISHED')
        score = [[1,0],[0,0],[0,2],[2,1],[1,1]][i%5] if state=='FINISHED' else None
        for source in ROOTS:
            values = [report(g,source,state,score)]
            if i==7:
                values.append(report(g,source,'FINISHED',[2,0],24))
                values[1]['reason']='official score correction'
            if i==8 and source==ROOTS[1]:
                values[0]['score']=[0,3]
            files[source][g['id']]=values
    return files


@lru_cache(maxsize=16)
def synthetic_markets(i):
    # Include both favourites and close games to exercise calibration bins.
    x,y=[(.6,1.8),(1.15,1.05),(2.6,.55),(3.4,.45),(4.4,.25),
         (1.75,1.3),(.5,2.3),(1.3,1.5)][i]
    _,h,a=old.law(x,y)
    return dict(zip(('ТБ 0.5 1Т','ТБ 2.5','Обе забьют','Ф1 -1.5','Ф2 -1.5','Ф1 +1.5','Ф2 +1.5'),
                    (old.over(.45*(x+y),.5),old.over(x+y,2.5),old.over(x,.5)*old.over(y,.5),
                     h,a,1-a,1-h)))


def shot(g,now):
    markets = synthetic_markets(int(g['id'][3:])%8)
    data = dict(game=g,source='Football',model='V33.1',observed=now.isoformat(),
                available=now.isoformat(),markets=markets)
    return dict(data,sha256=digest(data))


def run(folder):
    clock = Clock()
    path,book = folder/'events.db',folder/'custodian'/'receipts.db'
    rows = manifest()
    sources = exports(rows)
    args = rows,sources
    log = Ledger(path,book,clock,create=True)
    trial = OfflineTrial(log,*args)
    by_week = defaultdict(list)
    for g in trial.games.values():
        by_week[utc(g['kick'])].append(g['id'])
    assert len(trial.games)==300 and len(by_week)==18 and max(map(len,by_week.values()))==22

    def reader(g,stage,n):
        i = int(g['id'].split(':')[1])-100000
        if i%47==0 or (i%11==0 and n==1):
            raise TimeoutError
        return shot(g,clock.t-td(seconds=130 if i%83==0 else 0))

    def restart():
        nonlocal log,trial
        head = log.receipt
        log.close()
        log = Ledger(path,book,clock,checkpoint=head)
        trial = OfflineTrial(log,*args)

    for w,(kick,games) in enumerate(sorted(by_week.items())):
        if w==1:
            shutil.copyfile(path,folder/'old.db')
            shutil.copyfile(book,folder/'custodian'/'old.db')
        for stage in STAGES:
            for offset in ATTEMPTS:
                if w==3 and stage==10:  # offline for the whole checkpoint
                    continue
                clock.t = kick-td(minutes=stage,seconds=offset)
                trial.tick(reader)
                if (w,stage,offset)==(2,30,120):
                    restart()
        clock.t = kick+td(hours=3)
        trial.tick(reader)
        for fid in games:
            try:
                trial.ingest(fid,0)
            except ValueError as exc:
                assert fid=='fd:100008' and str(exc)=='result_review'
        if w==0:
            clock.t = kick+td(days=1)
            trial.ingest('fd:100007',1)
    clock.t +=td(days=8)
    restart()
    output = dict(weeks=list(map(len,by_week.values())),reviews=trial.info['skipped'],
                  duplicates=trial.info['repeats'],attempts=sum(trial.attempts.values()),
                  health=trial.health,events=Counter(r['kind'] for r in log.rows),
                  stages={s:assess(trial,s) for s in STAGES},head=log.receipt)
    assert len(trial.slots)==900 and output['events']['amend']==1
    assert all(r['status']=='INTEGRITY_HOLD' for r in output['stages'].values())
    clock.drift=120
    try:
        log.verify()
    except ValueError as exc:
        assert str(exc)=='clock_jump'
        output['clock_jump']='detected'
    else:
        raise AssertionError
    clock.drift=0
    head=log.receipt
    log.close()
    errors=[]
    for a,b in [(folder/'old.db',book),(path,folder/'custodian'/'old.db'),
                (folder/'old.db',folder/'custodian'/'old.db')]:
        try:
            Ledger(a,b,clock,checkpoint=head)
        except ValueError as exc:
            errors.append(str(exc))
    assert len(errors)==3
    output['rollbacks_detected']=errors
    return output


if __name__=='__main__':
    with tempfile.TemporaryDirectory() as directory:
        root=Path(directory)
        result=run(root)
        if len(sys.argv)>1:
            export=Path(sys.argv[1])
            export.mkdir(exist_ok=False)
            for name in ('events.db','custodian/receipts.db'):
                shutil.copyfile(root/name,export/Path(name).name)
            (export/'checkpoint.json').write_text(json.dumps(result['head'])+'\n')
        print(json.dumps(result,sort_keys=True,indent=2,allow_nan=False))
