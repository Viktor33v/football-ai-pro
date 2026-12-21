"""Predeclared sensitivity analyses. Never upgrade Stage 7.2 eligibility."""
import math
import random
from collections import Counter, defaultdict
from statistics import NormalDist, stdev

from stage71 import PLAN, Point, family, loss, utc, INSUFFICIENT, require
from stage721_store import SPEC


def components(p,y):
    r = Point(0,tuple(p),y,'')
    bins = [0.]*10
    bins[min(9,int(10*r.confidence))] = r.hit-r.confidence
    return [r.brier,loss(r),*bins]


def separate(pairs):
    for r in pairs:
        a,b = components(r.baseline,r.outcome),components(r.challenger,r.outcome)
        yield utc(r.kickoff).isocalendar()[:2], [1,b[0]-a[0],b[1]-a[1],*a[2:],*b[2:]]


def totals(rows):
    return [math.fsum(column) for column in zip(*rows,strict=True)]


def differences(total):
    n,b,ll = total[:3]
    ece = sum(map(abs,total[13:]))-sum(map(abs,total[3:13]))
    return dict(brier=b/n,log_loss=ll/n,ece=ece/n)


def intervals(pairs):
    weeks = defaultdict(list)
    for week,row in separate(pairs):
        weeks[week].append(row)
    blocks = [totals(weeks[k]) for k in sorted(weeks)]
    require(len(blocks)>=PLAN['minimum_utc_weeks'],'few_weeks')
    rng = random.Random(PLAN['seed'])
    draws = defaultdict(list)
    for _ in range(PLAN['bootstrap_replicates']):
        sample = rng.choices(blocks,k=len(blocks))
        for k,v in differences(totals(sample)).items():
            draws[k].append(v)
    result = {}
    for k,values in draws.items():
        values.sort()
        result[k] = [values[math.ceil(q*len(values))-1] for q in (.025,.975)]
    return result


def sensitivity(pairs, population):
    rows = [x for _,x in separate(pairs)]
    if not rows:
        return dict(status=INSUFFICIENT)
    observed = differences(totals(rows))
    def bound(f):
        # Absolute bin sums can move in opposite directions by at most one per row per model.
        return {k:min(ceiling,(1-f)*observed[k]+f*cost) for k,cost,ceiling in
                [('brier',2,2),('log_loss',-math.log(1e-15),-math.log(1e-15)),('ece',2,1)]}
    kept = sorted(rows,key=lambda x:x[2])[math.ceil(.1*len(rows)):]
    return dict(observed=observed,missing=population-len(rows),
                adverse_actual_upper=bound((population-len(rows))/population),
                adverse_10pct_upper=bound(.1),
                remove_best_decile=differences(totals(kept)) if kept else None)


def assess(trial,stage):
    rows,end = trial.closed_pairs(stage)
    n = PLAN['fixtures']
    r = family({'1X2':('1X2',n)},{'1X2':rows},end)['1X2']
    counts = Counter(utc(x.kickoff).isocalendar()[:2] for x in rows)
    usable = sum(v>=SPEC['minimum_usable_pairs_per_week'] for v in counts.values())
    r.update(usable_weeks=usable,integrity_blocks=sorted(trial.blocks),
             sensitivity=sensitivity(rows,n))
    if usable<SPEC['minimum_usable_weeks']:
        r['status']=INSUFFICIENT
    else:
        r['paired_ci95']=intervals(rows)
    if trial.blocks:
        r['status']='INTEGRITY_HOLD'
    elif r['status']=='RESEARCH_PASS':
        upper=r['sensitivity']['adverse_actual_upper']
        if (upper['log_loss']>PLAN['max_log_loss_delta'] or upper['brier']>PLAN['max_brier_delta']
                or upper['ece']>PLAN['max_ece_delta']):
            r['status']='MISSINGNESS_HOLD'
        elif stage!=PLAN['primary_minutes']:
            r['status']='DESCRIPTIVE'
    return r


def power(rows):
    # Planning only: marginal paired SD is identifiable; intraclass correlation is not.
    deltas = [row[2] for _,row in separate(rows)]
    sd = stdev(deltas)
    gaussian = NormalDist()
    grid = []
    for w in range(12,21):
        slots = min(PLAN['fixtures'],w*SPEC['weekly_cap'])
        for icc in (0,.05,.15):
            effective = slots/(1+(slots/w-1)*icc)
            se = sd/math.sqrt(effective)
            z = gaussian.inv_cdf(.95)
            grid.append(dict(weeks=w,icc=icc,max_pairs=slots,full_cohort=slots==PLAN['fixtures'],
                             effective_n=effective,mde80=(z+gaussian.inv_cdf(.8))*se,
                             marginal_power_at_minus_001=gaussian.cdf(.01/se-z)))
    weeks = len({utc(r.kickoff).isocalendar()[:2] for r in rows})
    return dict(n=len(rows),weeks=weeks,paired_sd=sd,mean_delta=math.fsum(deltas)/len(rows),
                cluster_power=INSUFFICIENT if weeks<12 else 'NOT_ESTIMATED',
                marginal_normal_scenarios=grid)


def archive(folder):
    from stage72 import latest, old, F, dc, rates, labels, resolve
    from stage72_forward import DC
    from stage71 import Pair
    cases = latest(old.read(folder,'test.csv'))
    inputs = {fid:rates(rows[F]['p']) for fid,rows in cases.items() if F in rows}
    preds = {fid:dc(*rates_,DC['rho']) for fid,rates_ in inputs.items()}
    data = labels(folder,'test')
    end = utc('2026-12-20T09:00:00Z')
    pairs = []
    for fid,(_,_,p) in inputs.items():
        row = cases[fid][F]
        y,known,_ = resolve(row,data,end)
        pairs.append(Pair(fid,row['known'],row['game'][0],known,p,preds[fid],y))
    return dict(power=power(pairs),historical=family({'1X2':('1X2',len(pairs))},{'1X2':pairs},end))
