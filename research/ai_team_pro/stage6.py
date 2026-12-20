"""Stage 6. Offline only. No Telegram, network, external libraries or production imports."""
import csv
from collections import defaultdict
from datetime import datetime, timezone
from hashlib import sha256
import io
import json
import math
from pathlib import Path
import sys

from benchmark import over, poisson
from ensemble import linear_pool_multiclass, log_opinion_pool_multiclass
from quality import (distribution, LABELS, MAX_DEVIATION, MAX_SPREAD, MIN_SAMPLE,
                     probability, require, within)
from selective_stats import Point, scores

HERE = Path(__file__).resolve().parent
CUT = datetime(2026, 12, 12, tzinfo=timezone.utc)
GRID = (1., .9, 1.1, .8, 1.2, .7, 1.3, 1.5, 2.)
VERSION = 'stage6.1'
PINS = {
    "gap.csv": "4f311798b3f3156f1cdefca6d0a00da0d41fd2f0873d7c26066344a06e912737",
    "gap_labels.csv": "427be599ec1045b1c3d682db623cdd213800049e7e9eb269453050f6971a0e89",
    "test.csv": "c701a1843e9c56c199f10a8ae472e8425d137ab0e7e676f07445f5d656e4aa51",
    "test_labels.csv": "b264a0bb6b91d96262a8911a30ce5fdcc7750822a5a9e5a8f07fc731366cfcdb",
    "train.csv": "1fdbe56770c88196e16ba0fbd433a41438da89aca89714b189ca02ce99ed457d",
    "train_labels.csv": "b19b10cf89e653b429e07eaf18d62ab407bffc0fa2d9cca89fcff45f2bdb8568",
}


def digest(data):
    return sha256(data).hexdigest()


def encode(data):
    return (json.dumps(data, sort_keys=True, indent=2, allow_nan=False)+'\n').encode()


def read(folder, name):
    raw = (folder/name).read_bytes()
    require(digest(raw) == PINS[name], 'archive_checksum')
    return list(csv.DictReader(io.StringIO(raw.decode())))


def vector(values):
    d = distribution(dict(zip(LABELS, values, strict=True)))
    return tuple(d[k] for k in LABELS)


def soften(p, temperature):
    require(temperature in GRID, 'temperature')
    terms = [v**(1/temperature) for v in vector(p)]
    return vector(v/math.fsum(terms) for v in terms)


def mass(rate):
    # Tail beyond 60 is negligible on [0,12]. Normalize after truncation.
    values = [poisson(rate, 0)]
    for i in range(1, 61):
        values.append(values[-1]*rate/i)
    return [v/math.fsum(values) for v in values]


def law(home, away):
    a, b = mass(home), mass(away)
    def win(x, y, margin):
        return math.fsum(x[i]*math.fsum(y[:i-margin+1]) for i in range(margin, len(x)))
    draw = math.fsum(x*y for x, y in zip(a, b))
    return vector((win(a,b,1), draw, win(b,a,1))), win(a,b,2), win(b,a,2)


def bisect(target, high, fn):
    require(fn(0.) <= target <= fn(high), 'unreachable_market')
    low = 0.
    for _ in range(44):
        mid = (low+high)/2
        if fn(mid) < target:
            low = mid
        else:
            high = mid
    return (low+high)/2


def football(markets):
    """Infer total rate and home share from two monotone market functions."""
    total, left, right, hp, ap = (probability(markets[k]) for k in
        ('ТБ 2.5','Ф1 -1.5','Ф2 -1.5','Ф1 +1.5','Ф2 +1.5'))
    require(within(1e-10, hp+right, 1) and within(1e-10, ap+left, 1)
            and left+right <= 1, 'handicap_identity')
    rate = bisect(total, 12., lambda x: over(x, 2.5))

    def difference(x):
        _, h, a = law(x, rate-x)
        return h-a

    home = bisect(left-right, rate, difference)
    p, h, a = law(home, rate-home)
    require(within(MAX_DEVIATION, h, left) and within(MAX_DEVIATION, a, right),
            'handicap_conflict')
    return p


def pools(p, q):
    """Diagnostic only. A pool is not evidence of independent upstreams."""
    p, q = vector(p), vector(q)
    if not all(within(MAX_SPREAD, x, y) for x, y in zip(p,q)):
        return {}
    members = [dict(zip(LABELS, v)) for v in (p,q)]
    result = {}
    for name, fn in [('linear', linear_pool_multiclass), ('log', log_opinion_pool_multiclass)]:
        v = fn(members, [.5,.5])
        if all(within(MAX_DEVIATION, v[k], m[k]) for m in members for k in LABELS):
            result[name] = tuple(v[k] for k in LABELS)
    return result


def groups(rows, train):
    buckets = defaultdict(dict)
    for r in rows:
        if r['archive'] not in ('Football','Tactic_demo'):
            continue
        key = (r['archive'],r['fixture'],r['model'])
        require(r['market'] not in buckets[key], 'duplicate_market')
        buckets[key][r['market']] = r
    games = defaultdict(dict)
    for (src, fixture, model), items in buckets.items():
        names = {(r['kickoff'],r['home'],r['away']) for r in items.values()}
        require(len(names)==1, 'fixture_conflict')
        game = names.pop()
        known = max(datetime.fromisoformat(r['known']) for r in items.values())
        kickoff = datetime.fromisoformat(game[0])
        require(known < kickoff and (kickoff < CUT if train else CUT <= known), 'time_split')
        m = {k:probability(float(r['p'])) for k,r in items.items()}
        if src=='Football':
            p = football(m)
        else:
            p = vector(m[k] for k in ('home','draw','away'))
        candidate = (known.isoformat(), model, fixture, p, sorted(r['id'] for r in items.values()))
        # One complete snapshot per product. Never vote multiple model versions.
        if src not in games[game] or candidate < games[game][src]:
            games[game][src] = candidate
    return games


def outcome(game, ids, labels, train):
    results = set()
    for key in ids:
        r = labels[key]
        t = datetime.fromisoformat(r['available'])
        require(datetime.fromisoformat(game[0]) < t and (not train or t < CUT), 'future_result')
        a,b,h,w = map(int,r['ht_ft'].split())
        require(0 <= a <= h and 0 <= b <= w, 'score')
        results.add((h,w))
    require(len(results)==1, 'conflicting_score')
    h,w = results.pop()
    return 0 if h>w else 1 if h==w else 2


def fit(folder):
    batch = groups(read(folder,'train.csv'), True)
    labels = {r['id']:r for r in read(folder,'train_labels.csv')}
    samples = []
    for game, sources in sorted(batch.items()):
        known, model, fixture, p, ids = sources['Football']
        samples.append((p, outcome(game, ids, labels, True)))
    require(len(samples)>=MIN_SAMPLE and {y for p,y in samples}=={0,1,2}, 'training_support')
    losses = [scores([Point(0,soften(p,t),y,str(i)) for i,(p,y) in enumerate(samples)])['log_loss']
              for t in GRID]
    prior = [(1+sum(y==j for p,y in samples))/(3+len(samples)) for j in range(3)]
    return dict(version=VERSION, n=len(samples), prior=prior, grid=list(GRID),
                temperature=GRID[losses.index(min(losses))], train_loss=losses,
                labels=list(LABELS), cutoff=CUT.isoformat(), pins=PINS,
                code={f:digest((HERE/f).read_bytes().replace(b'\r\n',b'\n')) for f in
                      ('stage6.py','ensemble.py','quality.py','benchmark.py','selective_stats.py')})


def predict(sources, plan):
    """Run frozen models on one aligned fixture, without outcome access."""
    pred = {'prior':vector(plan['prior'])}
    if 'Football' in sources:
        p = vector(sources['Football'][3])
        pred['raw'] = p
        q = soften(p, plan['temperature'])
        if all(within(MAX_DEVIATION,x,y) for x,y in zip(p,q)):
            pred['calibrated'] = q
    if 'Tactic_demo' in sources:
        pred['tactic'] = vector(sources['Tactic_demo'][3])
        if 'calibrated' in pred:
            pred.update(pools(pred['calibrated'], pred['tactic']))
    return pred


def freeze(folder):
    plan = fit(folder)
    games = groups(read(folder,'test.csv'), False)
    entries = []
    for game,sources in sorted(games.items()):
        predictions = predict(sources,plan)
        entries.append(dict(game=game, sources=sources, predictions=predictions))
    return plan, entries


def evaluate(folder, plan, entries):
    labels = {r['id']:r for r in read(folder,'test_labels.csv')}
    batch = defaultdict(list)
    support = defaultdict(int)
    for e in entries:
        sources = e['sources']
        ids = [key for source in sources.values() for key in source[4]]
        y = outcome(e['game'], ids, labels, False)
        for name in ('prior','raw','calibrated','tactic','linear','log'):
            eligible = {'prior':True,'raw':'Football' in sources,'calibrated':'Football' in sources,
                        'tactic':'Tactic_demo' in sources}.get(name,len(sources)==2)
            support[name] += int(eligible)
            if name in e['predictions']:
                batch[name].append(Point(0,e['predictions'][name],y,str(e['game'])))
    report = {}
    for name, n in support.items():
        for suffix, threshold in (('',0.),('_70',.7)):
            points = [r for r in batch[name] if r.confidence>=threshold]
            report[name+suffix] = dict(n=len(points), eligible=n,
                coverage=len(points)/n if n else None, union_coverage=len(points)/len(entries),
                **scores(points))
    return report


def main(mode, folder):
    plan, entries = freeze(folder)
    # Only a digest of the private match-level forecasts is published.
    seal = encode(dict(plan=plan, forecast_sha256=digest(encode(entries))))
    path = HERE/'stage6_lock.json'
    if mode=='freeze':
        with path.open('xb') as f:
            f.write(seal)
        return
    require(mode=='evaluate' and path.read_bytes()==seal,'not_frozen')
    print(encode(evaluate(folder,plan,entries)).decode(),end='')


if __name__=='__main__':
    main(sys.argv[1],Path(sys.argv[2]))
