"""Offline paired evaluation. Scores are descriptive until the full family passes."""
from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import datetime, timezone
from hashlib import sha256
import json
import math
from pathlib import Path
import random
import re
from types import MappingProxyType

from quality import probability, require
from selective_stats import Point, scores

HERE = Path(__file__).resolve().parent
INSUFFICIENT = 'INSUFFICIENT_DATA'


def pinned(name, expected):
    raw = (HERE/name).read_bytes().replace(b'\r\n', b'\n')
    require(sha256(raw).hexdigest() == expected, 'changed_protocol')
    def freeze(x):
        if isinstance(x, dict):
            return MappingProxyType({k:freeze(v) for k,v in x.items()})
        return tuple(map(freeze,x)) if isinstance(x,list) else x
    return freeze(json.loads(raw))


PLAN = pinned('stage72_protocol.json','c714ea84af96ddffeb5307a3b96b863a51aea339e3075bdd5d46166d3c8e6224')
RULES = pinned('stage72_rules.json','f7517f608da117c9d9b1a58f0c1f278936cb06b8c57e548a5cdb2a61afcbec01')


def utc(x):
    if type(x) is str:
        require(re.fullmatch(r'\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d{1,6})?(?:Z|[+-](?:[01]\d|2[0-3]):[0-5]\d)',x)
                and not x.endswith('-00:00'), 'timestamp')
        x = datetime.fromisoformat(x)
    require(type(x) is datetime and x.utcoffset() is not None, 'timezone')
    return x.astimezone(timezone.utc)


def fixture_id(value):
    require(type(value) is str, 'fixture')
    m = re.fullmatch(r'(fd|ol|bsd):([0-9]{1,18})', value.strip().lower())
    require(m and int(m[2])>0, 'fixture')
    return f'{m[1]}:{int(m[2])}'


def vector(p, size):
    require(type(p) in (tuple,list) and len(p)==size and size in (2,3), 'classes')
    v = tuple(map(probability,p))
    require(abs(math.fsum(v)-1)<=1e-12, 'probability_mass')
    return v


def binary(yes):
    p = probability(yes)
    return (1-p,p)


def holm(pvalues):
    ordered = sorted((probability(p), k) for k,p in pvalues.items())
    adjusted = {}
    running = 0.
    for i,(p,k) in enumerate(ordered):
        running = max(running, min(1., (len(ordered)-i)*p))
        adjusted[k] = running
    return adjusted


@dataclass(frozen=True)
class Pair:
    fixture: str
    predicted_at: str
    kickoff: str
    result_known_at: str
    baseline: tuple
    challenger: tuple
    outcome: int


def calibration(points):
    n = len(points)
    if not n:
        return dict(n=0, accuracy=None, mean_probability=None, gap=None)
    acc = sum(p.hit for p in points)/n
    mean = math.fsum(p.confidence for p in points)/n
    return dict(n=n, accuracy=acc, mean_probability=mean, gap=abs(acc-mean))


def summary(points, population):
    result = dict(**scores(points), **calibration(points), coverage=len(points)/population)
    slices = {}
    for t in RULES['confidence_percent']:
        sample = [p for p in points if p.confidence>=t/100]
        slices[str(t)] = dict(**calibration(sample), coverage=len(sample)/population,
                              status='DESCRIPTIVE' if len(sample)>=RULES['minimum_threshold_matches']
                              else INSUFFICIENT)
    result['thresholds'] = slices
    return result


def loss(point):
    return -math.log(max(1e-15,point.p[point.y]))


def bootstrap(clusters):
    """Ratio of sums. Resample whole paired weeks, preserving unequal sizes."""
    require(len(clusters)>=PLAN['minimum_utc_weeks'], 'few_weeks')
    blocks = [(math.fsum(clusters[k]),len(clusters[k])) for k in sorted(clusters)]
    require(all(n and math.isfinite(s) for s,n in blocks), 'empty_cluster')
    delta = math.fsum(s for s,n in blocks)/sum(n for s,n in blocks)
    rng = random.Random(PLAN['seed'])
    draws = []
    for _ in range(PLAN['bootstrap_replicates']):
        sample = rng.choices(blocks,k=len(blocks))
        draws.append(math.fsum(s for s,n in sample)/sum(n for s,n in sample))
    draws.sort()
    p = (1+sum(v-delta<=delta for v in draws))/(1+len(draws))
    return dict(delta=delta, upper95=draws[math.ceil(.95*len(draws))-1], p=p)


def compare(kind, pairs, population, cutoff):
    require(kind in RULES['minimum_matches'] and type(population) is int
            and 0<population and len(pairs)<=population, 'population')
    size = 3 if kind=='1X2' else 2
    end = utc(cutoff)
    base, trial, seen = [], [], set()
    clusters = defaultdict(list)
    for row in pairs:
        case = fixture_id(row.fixture)
        require(case not in seen,'duplicate_fixture')
        seen.add(case)
        kick = utc(row.kickoff)
        require(utc(row.predicted_at)<kick<utc(row.result_known_at)<=end,'chronology')
        for values, points in ((row.baseline,base),(row.challenger,trial)):
            points.append(Point(0,vector(values,size),row.outcome,case))
        clusters[kick.isocalendar()[:2]].append(loss(trial[-1])-loss(base[-1]))
    support = Counter(r.y for r in trial)
    result = dict(status=INSUFFICIENT, weeks=len(clusters), population=population,
                  baseline=summary(base,population), challenger=summary(trial,population))
    if (len(pairs)<RULES['minimum_matches'][kind] or len(clusters)<PLAN['minimum_utc_weeks']
            or min(support[k] for k in range(size))<RULES['minimum_per_outcome']
            or len(pairs)/population<RULES['minimum_coverage']):
        return result
    result.update(status='DESCRIPTIVE', bootstrap=bootstrap(clusters))
    return result


def family(roster, batches, cutoff):
    """roster maps preregistered market IDs to (kind, population). Missing tests count."""
    require(roster and batches.keys()<=roster.keys(), 'family')
    reports = {k:compare(kind,batches.get(k,[]),n,cutoff) for k,(kind,n) in roster.items()}
    adj = holm({k:r.get('bootstrap',{}).get('p',1.) for k,r in reports.items()})
    for k,r in reports.items():
        r['holm_p'] = adj[k]
        if r['status']==INSUFFICIENT:
            continue
        b,c,boot = r['baseline'],r['challenger'],r['bootstrap']
        passed = (boot['delta']<=PLAN['max_log_loss_delta'] and boot['upper95']<0
                  and c['brier']-b['brier']<=PLAN['max_brier_delta']
                  and c['ece']-b['ece']<=PLAN['max_ece_delta']
                  and adj[k]<=RULES['family_alpha'])
        r['status'] = 'RESEARCH_PASS' if passed else 'NO_IMPROVEMENT'
    return reports
