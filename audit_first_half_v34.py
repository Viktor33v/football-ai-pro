"""Offline walk-forward research for over 0.5 first-half goals."""
import argparse
from collections import Counter, defaultdict
from datetime import date
import json
from math import expm1, log
from pathlib import Path
from statistics import mean
from zipfile import ZipFile

from audit_btts_leagues import GammaStrength, interval
from audit_goal_factors import build_rows, matches
from btts_v31 import MIN_GAIN, MIN_HOLDOUT, _fit_logistic, _raw, metrics
from calibration import validate_walk_forward

FINAL = "2026-27"
END = date(2026, 9, 21)
TUNE = {"2022-23", "2023-24"}
GAMMA = (.96, 24, 24, 1.)


def rows_for(games):
    cohorts = []
    strengths = defaultdict(lambda: GammaStrength(GAMMA))
    rows = list(build_rows(games, cohorts, half_strengths=strengths))
    return [(day, league, season, prior, v33, features, actual)
            for (season, market, prior, v33, features, actual), (league, day)
            in zip(rows, cohorts, strict=True) if market == "ТБ 0.5 1Т"]


def evaluate(rows):
    train = [r for r in rows if r[2] < min(TUNE)]
    tune = [r for r in rows if r[2] in TUNE]
    final = [r for r in rows if r[2] == FINAL]
    # Reuse V33 calibration on pre-holdout records only. Its snapshot and its
    # original production archive are not inputs to this experiment.
    adjust, _, audit = validate_walk_forward([(r[0], r[4], r[3], r[-1])
                                              for r in (*train, *tune)])

    def offset(row):
        p = row[3]
        return log(p/(1-p))

    logistic = _fit_logistic([r[5] for r in train], [r[-1] for r in train],
                             offsets=[offset(r) for r in train], regularization=.5)
    candidates = {
        "poisson": lambda r: -expm1(-r[5][2]),
        "gamma_poisson": lambda r: -expm1(-sum(r[5][-2:])),
        "logistic": lambda r: _raw({"inputs": r[5]}, logistic, intercept_offset=offset(r)),
    }
    weights = {}
    predictions = {"league": lambda r: r[3], "v33": lambda r: adjust(r[4])}
    for name, candidate in candidates.items():
        def blend(row, weight, candidate=candidate):
            return row[3] + weight*(candidate(row)-row[3])

        weight = min((0., .25, .5, .75, 1.),
                     key=lambda w: mean((blend(r, w)-r[-1])**2 for r in tune))
        weights[name] = weight
        predictions[name] = lambda r, weight=weight, blend=blend: blend(r, weight)

    def score(batch, comparisons, *, league_gate=False):
        dates = [r[0] for r in batch]
        actual = [r[-1] for r in batch]
        values = {name: [p(r) for r in batch] for name, p in predictions.items()}
        result = {}
        for name, probs in values.items():
            m = metrics(probs, actual)
            for reference in ("league", "v33"):
                gains = [(b-y)**2-(p-y)**2 for b, p, y in zip(values[reference], probs, actual)]
                m[f"gain_vs_{reference}"] = mean(gains)
                m[f"ci95_vs_{reference}"] = interval(dates, gains, comparisons=comparisons)
            bounds = m["ci95_vs_league"]
            m["passes"] = bool(league_gate and name in candidates and len(batch) >= MIN_HOLDOUT
                               and bounds and bounds[0] >= MIN_GAIN)
            result[name] = m
        return result

    leagues = sorted({r[1] for r in final})
    return dict(train=len(train), tune=len(tune), final=len(final),
                weights=weights, v33_calibration=audit.get("calibration_enabled", False),
                pooled=score(final, 1),
                leagues={league: score([r for r in final if r[1] == league], len(leagues)*len(candidates), league_gate=True)
                         for league in leagues})


def first_goal_intervals(path):
    """Descriptive Wyscout check. Counts reflect archive coverage only."""
    result = {}
    with ZipFile(path) as archive:
        for name in ("England", "France", "Germany", "Italy", "Spain"):
            matches = {}
            with archive.open(f"events_{name}.json") as stream:
                for event in json.load(stream):
                    match_id = event["matchId"]
                    matches.setdefault(match_id, None)
                    tags = {t["id"] for t in event["tags"]}
                    goal = 102 in tags or (101 in tags and event["eventName"] in {"Shot", "Free Kick"})
                    if event["matchPeriod"] == "1H" and goal:
                        seconds = event["eventSec"]
                        previous = matches[match_id]
                        matches[match_id] = seconds if previous is None else min(previous, seconds)
            counts = Counter()
            for seconds in matches.values():
                if seconds is None:
                    counts["нет гола"] += 1
                elif seconds < 900:
                    counts["0–15"] += 1
                elif seconds < 1800:
                    counts["15–30"] += 1
                else:
                    counts["30–перерыв"] += 1
            result[name] = dict(counts)
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("data", type=Path)
    parser.add_argument("--wyscout-events", type=Path)
    args = parser.parse_args()
    games = [g for g in matches(args.data, FINAL) if g[0] < END]
    output = evaluate(rows_for(games))
    output["holdout_end_exclusive"] = str(END)
    output["holdout_missing_ht"] = sum(g[1] == FINAL and g[-1] is None for g in games)
    if args.wyscout_events:
        output["first_goal_descriptive_2017_18"] = first_goal_intervals(args.wyscout_events)
    print(json.dumps(output, indent=2, ensure_ascii=False))
