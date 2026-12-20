"""Independent arithmetic replay. Only archived forecasts, never live decisions."""
from collections import defaultdict
import json
import math
from pathlib import Path
import sys

import stage6 as s

LOCK = 'a8436864c72720bd6a038abad694c2d23d92389c55dea0d78833340ba87a600c'


def locked_plan():
    seal = (s.HERE/'stage6_lock.json').read_bytes().replace(b'\r\n',b'\n')
    s.require(s.digest(seal)==LOCK, 'lock_changed')
    data = json.loads(seal)
    for name, sha in data['plan']['code'].items():
        s.require(s.digest((s.HERE/name).read_bytes().replace(b'\r\n',b'\n'))==sha,'code_changed')
    return data


def arithmetic(points):
    n = len(points)
    if not n:
        return dict(brier=None, log_loss=None, ece=None)
    bins = defaultdict(list)
    loss = brier = 0.
    for p,y in points:
        brier += 1+sum(x*x for x in p)-2*p[y]
        loss -= math.log(max(p[y],1e-15))
        bins[min(9, math.floor(10*max(p)))].append((p.index(max(p))==y, max(p)))
    ece = sum(abs(sum(v[0] for v in g)-sum(v[1] for v in g)) for g in bins.values())
    return dict(brier=brier/n,log_loss=loss/n,ece=ece/n)


def replay(folder):
    saved = locked_plan()
    # Regenerate test predictions from the fixed plan. No training or results yet.
    games = s.groups(s.read(folder,'test.csv'),False)
    entries = [dict(game=k,sources=v,predictions=s.predict(v,saved['plan']))
               for k,v in sorted(games.items())]
    s.require(s.digest(s.encode(entries))==saved['forecast_sha256'],'forecast_changed')
    train = s.read(folder,'train.csv')
    gap = s.read(folder,'gap.csv')
    test = s.read(folder,'test.csv')
    ids = {x['id'] for x in train+gap+test}
    s.require(len(ids)==len(train+gap+test)==3990,'cohort')
    s.require({x['fixture'] for x in train}.isdisjoint(x['fixture'] for x in test),'overlap')
    s.require(max(x['kickoff'] for x in train)<min(x['known'] for x in test),'time')
    labels = {x['id']:x for x in s.read(folder,'test_labels.csv')}
    values = []
    for e in entries:
        scores = {labels[i]['ht_ft'] for v in e['sources'].values() for i in v[4]}
        s.require(len(scores)==1,'inconsistent_teams_score')
        home,away = map(int,scores.pop().split()[2:])
        values.append((e['predictions'],1+(away>home)-(home>away)))
    results = json.loads((s.HERE/'stage6_results.json').read_text())
    for name, row in results.items():
        model = name.removesuffix('_70')
        points = [(v[model],y) for v,y in values if model in v and
                  (model==name or max(v[model])>=.70)]
        s.require(len(points)==row['n'],'count')
        for k,v in arithmetic(points).items():
            s.require(v==row[k] or abs(v-row[k])<1e-12,'metric')
    paired = {}
    for restriction, models in [('calibrated',('prior','raw','calibrated')),
                                 ('linear',('prior','raw','calibrated','tactic','linear','log'))]:
        subset = [(v,y) for v,y in values if restriction in v]
        paired[restriction] = dict(n=len(subset),scores={
            model:arithmetic([(v[model],y) for v,y in subset]) for model in models})
    return paired


if __name__=='__main__':
    print(s.encode(replay(Path(sys.argv[1]))).decode(),end='')
