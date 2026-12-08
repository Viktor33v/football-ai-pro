"""Research only: domestic half-time scoring, season-block expanding validation."""
from argparse import ArgumentParser
from collections import Counter, defaultdict, deque
from datetime import date, timedelta
from math import exp, log
from pathlib import Path
import json

import numpy as np
from sklearn.linear_model import LogisticRegression
from sklearn.pipeline import make_pipeline
from sklearn.preprocessing import StandardScaler

from audit_half_v34 import HalfHistory
from btts_v31 import metrics

LEAGUES = ("en.1", "en.2", "de.1", "es.1", "it.1", "fr.1", "nl.1", "pt.1")
YEARS = range(2019, 2026)
FINAL = 2025
VALIDATION = (2022, 2023, 2024)
WINDOWS = (10, 15, 20)
DECAYS = (.85, .92, .97)
L2 = (.01, .1, 1.)
BASELINES = ("v33_2_replay", "poisson", "league")
DRAWS = 12000


def load(root):
    games, coverage = defaultdict(list), {}
    for year in YEARS:
        season = f"{year}-{(year+1)%100:02}"
        for league in LEAGUES:
            counts = coverage[season, league] = Counter()
            rows = json.loads((root/season/(league+".json")).read_text())["matches"]
            seen = set()
            for row in rows:
                if not row.get("round","").startswith(("Matchday ", "Regular, Matchday ")):
                    counts["excluded_round"] += 1
                    continue
                counts["scheduled"] += 1
                score = row.get("score")
                full = score.get("ft") if isinstance(score,dict) else score
                half = score.get("ht") if isinstance(score,dict) else None
                if full == [0,0] and half is None:
                    half = [0,0]
                    counts["zero_inferred_from_full_time"] += 1
                if (not isinstance(full,list) or not isinstance(half,list)
                        or len(full)!=2 or len(half)!=2 or any(type(x) is not int for x in full+half)
                        or any(not 0<=h<=f for h,f in zip(half,full))):
                    counts["missing_or_invalid"] += 1
                    continue
                day = date.fromisoformat(row["date"])
                home, away = row["team1"], row["team2"]
                if home==away or (day,home,away) in seen:
                    raise ValueError("Duplicate or invalid fixture")
                seen.add((day,home,away))
                games[day].append((year,league,home,away,*half))
                counts["usable_scores"] += 1
    return games, coverage


def exp_form(history, venue, window, decay, rates, no_goal_rate):
    features = []
    for scope in (history[-window:], [r for r in history if r[2]==venue][-window:]):
        attack = defence = no_goal = scored = conceded = 0.
        mass = 0.
        for lag, (gf,ga,home,opp_attack,opp_defence) in enumerate(reversed(scope)):
            weight = decay**lag
            own, other = rates if home else rates[::-1]
            attack += weight*gf/(own*max(.5,min(2,opp_defence)))
            defence += weight*ga/(other*max(.5,min(2,opp_attack)))
            no_goal += weight*(gf+ga==0)
            scored += weight*gf
            conceded += weight*ga
            mass += weight
        own, other = rates if venue else rates[::-1]
        features.extend(((attack+6)/(mass+6),(defence+6)/(mass+6),
                         (no_goal+6*no_goal_rate)/(mass+6),
                         (scored+6*own)/(mass+6),(conceded+6*other)/(mass+6)))
    return features


def feature_rows(games):
    history, queue = HalfHistory(), deque()
    for day, matches in sorted(games.items()):
        while queue and queue[0][0]<day-timedelta(days=1):
            history.release(queue.popleft()[1])
        staged = []
        for year,league,home,away,h,a in sorted(matches):
            # Names are scoped to the division, so promoted clubs cannot receive
            # unvalidated lower-tier historical features.
            home, away = (league,home), (league,away)
            staged.append(history.stage(home,away,league,h,a))
            reference = history.features(home,away,league)
            if reference is None:
                continue
            rates = history.rates(league)
            zero = reference["base"][0]
            matrices = {(window,decay): [1-zero,*rates,
                        *exp_form(history.teams[home], True, window, decay, rates, zero),
                        *exp_form(history.teams[away], False, window, decay, rates, zero)]
                        for window in WINDOWS for decay in DECAYS}
            yield dict(day=day, year=year, league=league, y=int(h+a>0), x=matrices,
                       v33_2_replay=reference["reference"], poisson=1-exp(-reference["rates"][20]),
                       league_base=1-zero)
        queue.append((day,staged))


def partitions(rows, year):
    test = [r for r in rows if r["year"]==year]
    cutoff = min(r["day"] for r in test)-timedelta(days=1)
    return [r for r in rows if r["year"]<year and r["day"]<cutoff], test


def fit_predict(train, test, window, decay, c):
    key = (window,decay)
    # LogisticRegression uses L2 by default, with C as inverse strength.
    estimator = make_pipeline(StandardScaler(), LogisticRegression(C=c, max_iter=300))
    estimator.fit([r["x"][key] for r in train],[r["y"] for r in train])
    return estimator.predict_proba([r["x"][key] for r in test])[:,1]


def resampled_gains(rows, candidate, baseline, comparisons):
    groups = defaultdict(list)
    for row,p,q in zip(rows,candidate,baseline):
        y = row["y"]
        groups[row["day"].toordinal()//14].append(((q-y)**2-(p-y)**2))
    totals = np.array([sum(values) for values in groups.values()])
    sizes = np.array([len(values) for values in groups.values()])
    idx = np.random.default_rng(341).integers(len(groups),size=(DRAWS,len(groups)))
    draws = totals[idx].sum(axis=1)/sizes[idx].sum(axis=1)
    alpha = .025/comparisons
    return dict(gain=float(totals.sum()/sizes.sum()), blocks=len(groups),
                ci95=np.quantile(draws,[.025,.975]).tolist(),
                adjusted_ci95=np.quantile(draws,[alpha,1-alpha]).tolist())


def score(rows, estimates, comparisons=1, intervals=True):
    y = [r["y"] for r in rows]
    output = {}
    for family, p in estimates.items():
        m = metrics(list(p),y)
        logits = [[log(max(1e-9,q)/max(1e-9,1-q))] for q in p]
        slope = (float(LogisticRegression(C=1e6,max_iter=300).fit(logits,y).coef_[0,0])
                 if len(set(y))==2 and np.std(logits)>1e-10 else None)
        output[family] = {k:m[k] for k in ("n","brier","log_loss","ece")} | {"calibration_slope":slope}
    if intervals:
        output["paired_gains"] = {name:resampled_gains(rows,estimates["ridge"],estimates[name],comparisons)
                                  for name in BASELINES}
    return output


def compare(rows, candidate, comparisons, intervals=True):
    return score(rows, {"ridge":candidate,"v33_2_replay":[r["v33_2_replay"] for r in rows],
                        "poisson":[r["poisson"] for r in rows],"league":[r["league_base"] for r in rows]},
                 comparisons,intervals)


def experiment(root):
    games, coverage = load(root)
    rows = list(feature_rows(games))
    configs = [(w,z,c) for w in WINDOWS for z in DECAYS for c in L2]
    folds = [partitions(rows,year) for year in VALIDATION]
    selection = []
    for config in configs:
        predictions = [fit_predict(train,test,*config) for train,test in folds]
        error = sum(np.square(p-np.array([r["y"] for r in test])).sum()
                    for p,(_,test) in zip(predictions,folds))/sum(len(test) for _,test in folds)
        selection.append((float(error),config))
    selection.sort()
    best = selection[0][1]
    train, final = partitions(rows,FINAL)
    forecast = fit_predict(train,final,*best)
    by_league = {}
    for league in LEAGUES:
        indices = [i for i,r in enumerate(final) if r["league"]==league]
        by_league[league] = compare([final[i] for i in indices],forecast[indices],27)
    return {
        "production_enabled":False, "selection":selection, "chosen":best, "final_training_rows":len(train),
        "coverage":{f"{s}/{l}":dict(c) for (s,l),c in coverage.items()},
        "validation":{year:{"train":len(t),"scores":compare(v,fit_predict(t,v,*best),1,False)}
                      for year,(t,v) in zip(VALIDATION,folds)},
        "final":compare(final,forecast,27), "final_leagues":by_league
    }


if __name__ == "__main__":
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("archive",type=Path)
    args = parser.parse_args()
    print(json.dumps(experiment(args.archive),indent=2))
