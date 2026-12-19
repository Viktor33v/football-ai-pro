"""Reproduce the precommitted synthetic experiment. Write local aggregates only."""
from collections import Counter
import csv
from pathlib import Path

from offline import isolated
from quality import require
import selective as s
import selective_data as data
from selective_stats import (THRESHOLDS, Point, accuracy, paired, risk_curve, scores)

NAMES = ("ensemble", "best_train", "league")


def select(policy, batch):
    """Freeze every action before joining any holdout labels."""
    predictions, decisions = [], []
    for row in batch:
        triple = policy.probabilities(row)
        predictions.append(triple)
        conflict = s.agreement(policy, row, triple[0][0])
        decisions.append(tuple(tuple(s.decide(policy, j, t, p, conflict)
                                     for t in THRESHOLDS)
                               for j, p in enumerate(triple[0])))
    return predictions, decisions


def threshold_rows(policy, j, columns, decisions, weeks):
    market = data.MARKETS[j]
    sides = s.SIDES[j]
    n = len(columns[0])
    for level, t in enumerate(THRESHOLDS):
        actions = [a[j][level] for a in decisions]
        selected = [i for i, a in enumerate(actions) if a["status"] == "SHADOW_ONLY"]
        for mode, method, col in (("policy", "ensemble", 0), ("candidate", "ensemble", 0),
                                  ("candidate", "best_train", 1), ("candidate", "league", 2)):
            rows = columns[col]
            ids = selected if mode == "policy" else [i for i, r in enumerate(rows)
                                                     if r.confidence >= t/100]
            for k, side in enumerate((*sides, "ALL")):
                all_sides = side == "ALL"
                ix = ids if all_sides else [i for i in ids if rows[i].choice == k]
                subset = [rows[i] for i in ix]
                actual = n if all_sides else sum(r.y == k for r in rows)
                stats = accuracy(subset, weeks, n)
                rule = policy.gate(j, t, k) if mode == "policy" and not all_sides else None
                yield dict(market=market, threshold=t, method=method, layer=mode, side=side,
                           **stats, **scores(subset), actual_support=actual,
                           recall=stats["correct"]/actual if actual and not all_sides else None,
                           gate=rule, status=("SHADOW_ONLY" if ix else "ABSTAIN")
                           if mode == "policy" else "DIAGNOSTIC",
                           same_cases_best_brier=scores([columns[1][i] for i in ix])["brier"]
                           if mode == "policy" else None,
                           same_cases_league_brier=scores([columns[2][i] for i in ix])["brier"]
                           if mode == "policy" else None)


@isolated()
def evaluate():
    policy, gates = s._locked()
    batch = s.inputs("holdout")
    predictions, decisions = select(policy, batch)
    frozen = dict(predictions=data.digest(predictions), actions=data.digest(decisions))
    targets, labels = s.outcomes("holdout", batch)
    weeks = s.calendar("holdout")
    curves, metrics, comparisons, thresholds, refusals, singles = [], [], [], [], [], []
    all_models = [[s.shrink(data.project(law), policy.base, policy.weights[m+1])
                   for law in (r.laws[m] for r in batch)] for m in range(len(data.SOURCES))]
    for j, market in enumerate(data.MARKETS):
        def points(values):
            return [Point(row.week, p[j], y[j], row.case)
                    for row, p, y in zip(batch, values, targets, strict=True)]

        columns = [points(v) for v in zip(*predictions, strict=True)]
        for m, values in enumerate(all_models):
            rows = points(values)
            if policy.best[j] == m:
                require(rows == columns[1], "champion")
            singles.append(dict(market=market, model=data.SOURCES[m], selected=policy.best[j]==m,
                                **accuracy(rows, weeks, len(batch)), **scores(rows)))
        for name, rows in zip(NAMES, columns):
            curve, area = risk_curve(rows)
            curves.extend(dict(market=market, method=name, **p) for p in curve)
            metrics.append(dict(market=market, method=name, **accuracy(rows, weeks, len(batch)),
                                **scores(rows), aurc=area))
            if name != "ensemble":
                comparisons.append(dict(market=market, competitor=name,
                                        **paired(columns[0], rows, weeks)))
        thresholds.extend(threshold_rows(policy, j, columns, decisions, weeks))
        for k, t in enumerate(THRESHOLDS):
            counts = Counter(a[j][k].get("reason", "selected") for a in decisions)
            refusals.append(dict(market=market, threshold=t, total=len(batch),
                                 **{key: counts[key] for key in
                                    ("selected", "below_threshold", "lower_bound", "insufficient_blocks",
                                     "disagreement", "pool_conflict")}))

    tables = dict(thresholds=thresholds, refusals=refusals, metrics=metrics, paired=comparisons,
                  calibration=[dict(g) for g in gates], risk_coverage=curves, singles=singles)
    return tables, dict(**frozen, holdout_labels=labels, synthetic=True,
                        rows={name: len(table) for name, table in tables.items()})


def write():
    output = Path("v5_synthetic")
    output.mkdir(exist_ok=False)
    tables, seals = evaluate()
    for name, rows in tables.items():
        with (output/(name+".csv")).open("x", encoding="utf-8", newline="") as f:
            writer = csv.DictWriter(f, fieldnames=("synthetic", *rows[0]), lineterminator="\n")
            writer.writeheader()
            writer.writerows(dict(synthetic=True, **row) for row in rows)
    (output/"seals.json").write_text(s.encode(seals), encoding="utf-8", newline="\n")
    print(s.encode(seals))


if __name__ == "__main__":
    write()
