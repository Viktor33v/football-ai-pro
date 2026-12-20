"""Offline identity resolution and fixed-grid Dixon-Coles sensitivity study."""
from collections import defaultdict
from datetime import timedelta
from hashlib import sha256
import json
import math
from pathlib import Path
import re
import sys
import unicodedata

import stage6 as old
import stage6_check
from quality import probability, require, within, MAX_DEVIATION
from stage71 import HERE, PLAN, Pair, compare, fixture_id, pinned, utc, vector

ALIASES = pinned('stage72_aliases.json','d3cd83fa8a50510500c6960ace08a8df5790d0d0571f45c3d81e5f705f730f0d')
PAIRS = pinned('stage72_pairs.json','bc1dfe5b48dbad051e10561927814a7eccc9b2d2e908c276acd5d56114f28f55')
F, T = 'Football', 'Tactic_demo'
FIELDS = {F: frozenset(('ТБ 0.5 1Т','ТБ 2.5','Обе забьют','Ф1 -1.5','Ф2 -1.5','Ф1 +1.5','Ф2 +1.5')),
          T: frozenset(('home','draw','away','over_05_first','over_25'))}
SOURCE = {F:('fd','football-ai-pro','state/forward28.json'),
          T:('ol','tactic-ai-pro','deploy/cloudflare/demo-forecast-seed.json')}


def team(s):
    require(type(s) is str and s.strip(),'team')
    name = ' '.join(unicodedata.normalize('NFKC',s).casefold().split())
    require(all(c.isprintable() for c in name),'team')
    return ALIASES.get(name,name)


def identity(fid, kickoff, home, away):
    fid = fixture_id(fid)
    game = (utc(kickoff),team(home),team(away))
    require(game[1]!=game[2],'self_match')
    for fd,ol,league,t,h,a in PAIRS:
        if fid in (fd,ol):
            require(game==(utc(t),team(h),team(a)), 'crosswalk_conflict')
            return fd,game
    return fid,game


def margin(decimal_odds):
    require(len(decimal_odds) in (2,3) and all(type(o) in (float,int)
            and math.isfinite(o) and o>1 for o in decimal_odds),'decimal_odds')
    return math.fsum(1/o for o in decimal_odds)-1


def model_vector(values, origin):
    require(origin in ('poisson','elo-poisson-demo-v1','dixon-coles'), 'unknown_or_bookmaker')
    require(len(values)==3 and abs(math.fsum(values)-1)<=1e-12,'margin_or_mass')
    return vector(values,3)


def latest(rows, minutes=30):
    """Pinned archive only. Never assemble a vector across distinct snapshots."""
    require(minutes in PLAN['checkpoints_minutes'],'checkpoint')
    buckets = defaultdict(dict)
    identities, seen, native = {}, set(), {}
    for r in rows:
        src = r['archive']
        if src not in SOURCE:
            continue
        ns,repo,path = SOURCE[src]
        fid = fixture_id(r['fixture'])
        require(fid.startswith(ns+':') and re.fullmatch(
            'https://github.com/Viktor33v/'+repo+'/blob/[0-9a-f]{40}/'+re.escape(path),
            r['forecast_url']), 'provenance')
        require(r['model'] in (('V32','V33','V33.1') if src==F else ('elo-poisson-demo-v1',)), 'model')
        case,game = identity(fid,r['kickoff'],r['home'],r['away'])
        require(identities.setdefault(case,game)==game,'kickoff_or_team_change')
        require(native.setdefault((src,game),fid)==fid,'ambiguous_match')
        created,commit,known = (utc(r[k]) for k in ('created','first_commit','known'))
        require(max(created,commit)==known<game[0], 'prediction_clock')
        require(r['id'] not in seen, 'duplicate_id')
        seen.add(r['id'])
        key = case,src,known,created,r['model'],r['forecast_url']
        market = r['market']
        require(market in FIELDS[src] and market not in buckets[key], 'duplicate_or_unknown_market')
        buckets[key][market] = probability(float(r['p'])),r['id']
    games = defaultdict(dict)
    for (case,src,known,created,model,url),items in buckets.items():
        if known>identities[case][0]-timedelta(minutes=minutes) or items.keys()!=FIELDS[src]:
            continue
        values = {m:v for m,(v,_) in items.items()}
        if src==T:
            model_vector([values[k] for k in ('home','draw','away')],model)
        existing = games[case].get(src)
        if existing:
            require(existing['known']!=known,'ambiguous_snapshot')
            if existing['known']>known:
                continue
        games[case][src] = dict(known=known, game=identities[case],model=model,
                               p=values,ids=sorted(i for v,i in items.values()))
    return dict(games)


def rates(m):
    """Same inversion as Stage 6, retaining rates for the four-cell adjustment."""
    total,left,right,hp,ap = [probability(m[k]) for k in
        ('ТБ 2.5','Ф1 -1.5','Ф2 -1.5','Ф1 +1.5','Ф2 +1.5')]
    require(within(1e-10,hp+right,1) and within(1e-10,ap+left,1)
            and left+right<=1,'handicap_identity')
    rate = old.bisect(total,12.,lambda x:old.over(x,2.5))

    def difference(x):
        _,h,a = old.law(x,rate-x)
        return h-a

    x = old.bisect(left-right,rate,difference)
    p,h,a = old.law(x,rate-x)
    require(within(MAX_DEVIATION,h,left) and within(MAX_DEVIATION,a,right),'handicap_conflict')
    return x,rate-x,p


def dc(x,y,p,rho):
    require(all(type(v) in (int,float) and math.isfinite(v) for v in (x,y,rho))
            and min(x,y)>=0 and x+y<=12.000000000001,'dc_inputs')
    require(min(1-x*y*rho,1+x*rho,1+y*rho,1-rho)>0,'dc_factors')
    h,d,a = vector(p,3)
    delta = math.exp(-x-y)*x*y*rho
    return model_vector((h+delta,d-2*delta,a+delta),'dixon-coles')


def labels(folder, split):
    rows = old.read(folder,split+'_labels.csv')
    result = {r['id']:r for r in rows}
    require(len(rows)==len(result),'duplicate_label')
    return result


def resolve(snapshot, data, cutoff):
    results = set()
    times = []
    for key in snapshot['ids']:
        r = data[key]
        t = utc(r['available'])
        require(snapshot['known']<snapshot['game'][0]<t<=utc(cutoff),'chronology')
        a,b,h,w = map(int,r['ht_ft'].split())
        require(0<=a<=h and 0<=b<=w and r['evidence']=='score','result')
        results.add((h,w))
        times.append(t)
    require(len(results)==1,'score_conflict')
    h,w = results.pop()
    return (0 if h>w else 1 if h==w else 2),max(times),(h,w)


def fit(folder):
    stage6_check.locked_plan()
    train = latest(old.read(folder,'train.csv'))
    targets = labels(folder,'train')
    samples = [(rates(v[F]['p']),resolve(v[F],targets,old.CUT)[0]) for v in train.values()]
    require(len(samples)==122,'train_population')
    losses = []
    for rho in PLAN['rho_grid']:
        try:
            loss = math.fsum(-math.log(max(dc(*r,rho)[y],1e-15)) for r,y in samples)/len(samples)
        except ValueError as exc:
            if str(exc)!='dc_factors':
                raise
            loss = None
        losses.append(loss)
    best = min((v,i) for i,v in enumerate(losses) if v is not None)[1]
    return dict(n=len(samples),rho=PLAN['rho_grid'][best],train_log_loss=losses,
                grid=PLAN['rho_grid'],cutoff=old.CUT.isoformat())


def replay(folder, lock):
    require(old.encode(fit(folder))==lock,'train_changed')
    rho = json.loads(lock)['rho']
    test = latest(old.read(folder,'test.csv'))
    require(all(r['known']>=old.CUT for v in test.values() for r in v.values()),'test_split')
    preds = {k:rates(v[F]['p']) for k,v in test.items() if F in v}
    trial = {k:dc(*r,rho) for k,r in preds.items()}
    matched = {k for k,v in test.items() if F in v and T in v}
    require(matched=={x[0] for x in PAIRS},'pair_set')
    targets = labels(folder,'test')
    cutoff = utc('2026-12-20T09:00:00Z')
    pairs = []
    for k,(x,y,p) in preds.items():
        row = test[k][F]
        outcome,when,score = resolve(row,targets,cutoff)
        if k in matched:
            require(resolve(test[k][T],targets,cutoff)[2]==score,'paired_score_conflict')
        pairs.append(Pair(k,row['known'],row['game'][0],when,p,trial[k],outcome))
    return dict(cases=len(test),matched=sorted(matched),rho=rho,
                retrospective=compare('1X2',pairs,len(preds),cutoff))


def verify_stage6(folder):
    original = (HERE/'stage6_paired.json').read_bytes().replace(b'\r\n',b'\n')
    require(sha256(original).hexdigest()=='f09c373a84e08c2b42a1ad0bf5de3834c66c7c10fd230500f5616606920ce183'
            and original==old.encode(stage6_check.replay(folder)),'stage6_paired_changed')


if __name__=='__main__':
    folder = Path(sys.argv[2])
    path = HERE/'stage72_dc.json'
    if sys.argv[1]=='fit':
        result = fit(folder)
        with path.open('xb') as f:
            f.write(old.encode(result))
    elif sys.argv[1]=='evaluate':
        report = replay(folder,path.read_bytes().replace(b'\r\n',b'\n'))
        verify_stage6(folder)
        print(old.encode(report).decode(),end='')
    else:
        raise SystemExit('fit | evaluate')
