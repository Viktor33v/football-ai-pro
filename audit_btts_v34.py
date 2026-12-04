"""Offline V34 comparison with unchanged V33 reference models."""
from argparse import ArgumentParser
from datetime import date
from pathlib import Path
import json
from math import log
from statistics import mean

from audit_btts_leagues import TRAIN, TUNE, interval, locked_probabilities, read_seasons, walk
from audit_btts_prospective import DOMESTIC
from btts_v31 import MIN_GAIN, MIN_HOLDOUT, _fit_logistic, _raw, metrics

FINAL = "2026-27"
SEASONS = (*TRAIN, *TUNE, "2024-25", "2025-26", FINAL)
END = date(2026, 9, 21)


def venue_stability(history, home, away):
    features = []
    for team, venue in ((home, 1), (away, 0)):
        recent = history.teams[team][-20:]
        for sample in (recent, [game for game in recent if game[2] == venue]):
            goals = [game[0] for game in sample]
            conceded = [game[1] for game in sample]
            n = len(sample)
            weight = n / (n + 6)
            features.append(weight)
            for side in (goals, conceded):
                average = sum(side) / max(1, n)
                features.extend((weight * average,
                                 weight * mean((x-average)**2 for x in side) if n else 0.,
                                 sum(x == 0 for x in side)/(n+6)))
            features.append(sum(game[3] for game in sample)/(n+6))
    return features


def evaluate(rows, references):
    configs = (tuple(references["gamma"][1]),)
    train = [row for row in rows if row[1] in TRAIN]
    tune = [row for row in rows if row[1] in TUNE]
    final = [row for row in rows if row[1] == FINAL]

    def outcome(row):
        return int(min(row[-2:]) > 0)

    def offset(row):
        return log(row[2]/(1-row[2]))

    def basic(row):
        return [row[2], *(value for window in (5, 10, 20) for value in row[3][window])]

    def extended(row):
        return basic(row) + row[4]["extra"]

    models = {"league": lambda row: row[2]}
    for name, choice in references.items():
        models[name] = lambda row, name=name, choice=choice: locked_probabilities(
            row, {name: choice}, configs)[name]
    selected = {}
    for name, inputs in (("rates_ridge", basic), ("stability_ridge", extended)):
        fit = _fit_logistic([inputs(row) for row in train], [outcome(row) for row in train],
                            offsets=[offset(row) for row in train], regularization=.5)

        def predict(row, weight, fit=fit, inputs=inputs):
            raw = _raw({"inputs": inputs(row)}, fit, intercept_offset=offset(row))
            return row[2] + weight*(raw-row[2])

        weight = min((0., .25, .5, .75, 1.),
                     key=lambda w: mean((predict(row, w)-outcome(row))**2 for row in tune))
        selected[name] = weight
        models[name] = lambda row, predict=predict, weight=weight: predict(row, weight)
    return dict(train=len(train), tune=len(tune), weights=selected,
                rows=[(r[0], outcome(r), {name: predict(r) for name, predict in models.items()}) for r in final])


def report(root, lock):
    results = {}
    for code, league in DOMESTIC.items():
        choices = {name: lock[code]["models"][name] for name in ("dixon_coles", "gamma")}
        # The intermediate seasons only advance history. No model uses their
        # labels for fitting or selection.
        seasons = list(read_seasons(root, league, split=SEASONS, before=END,
                                    excluded=None, missing_final=True, allow_unscored=("2024-25", "2025-26")))
        rows = list(walk(seasons, league, configs=(tuple(choices["gamma"][1]),),
                         extra_features=venue_stability))
        results[league] = evaluate(rows, choices)
    model_names = tuple(next(iter(results.values()))["rows"][0][2])
    pooled = [row for result in results.values() for row in result["rows"]]
    aggregate = {name: metrics([p[name] for _, _, p in pooled], [y for _, y, _ in pooled])
                 for name in model_names}
    for result in results.values():
        days, observed, probabilities = zip(*result.pop("rows"))
        result["final"] = len(observed)
        result["models"] = {}
        for name in model_names:
            errors = [(p["league"]-y)**2-(p[name]-y)**2 for y, p in zip(observed, probabilities)]
            confidence = interval(days, errors, comparisons=len(results)*4)
            result["models"][name] = dict(
                **metrics([p[name] for p in probabilities], observed),
                gain=mean(errors), simultaneous_ci95=confidence,
                passes=bool(name != "league" and confidence and len(observed) >= MIN_HOLDOUT
                            and confidence[0] >= MIN_GAIN),
            )
    return {"holdout": [FINAL, str(END)], "pooled": aggregate, "leagues": results}


if __name__ == "__main__":
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("data", type=Path)
    args = parser.parse_args()
    manifest = Path(__file__).with_name("btts_research_lock.json")
    print(json.dumps(report(args.data, json.loads(manifest.read_text())), indent=2))
