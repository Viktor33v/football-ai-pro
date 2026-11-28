"""Chronological calibration and evaluation of probability forecasts."""
from itertools import groupby


def calibrate(records, prior_weight=40, minimum=100):
    """Estimate prior residuals by probability band, with a cold-start fallback."""
    bands = [[0, 0.0] for _ in range(5)]
    evaluated = []
    count = 0

    def band(p):
        return min(int(5 * p), 4)

    def adjust(p):
        n, residual = bands[band(p)]
        if count < minimum:
            return p
        return min(.999, max(.001, p + residual / (n + prior_weight)))

    for _, group in groupby(sorted(records, key=lambda row: row[0]), key=lambda row: row[0]):
        daily = list(group)
        for _, p, b, y in daily:
            evaluated.append((adjust(p), b, y))
        for _, p, _, y in daily:
            target = bands[band(p)]
            target[0] += 1
            target[1] += y - p
            count += 1

    def score(rows):
        return sum((p-y)**2 for p, _, y in rows) / len(rows)

    original = [(p, b, y) for _, p, b, y in sorted(records, key=lambda row: row[0])]
    recent = max(1, len(original) // 3)
    enabled = (len(original) >= 3 * minimum
               and score(evaluated) < score(original)
               and score(evaluated[-recent:]) < score(original[-recent:]))
    if enabled:
        return adjust, evaluated
    return float, original


def holdout_audit(records):
    """Compare raw and calibrated forecasts on a later, untouched date block."""
    dates = sorted({day for day, _, _, _ in records})
    if len(dates) < 2:
        return {"n": 0}
    cutoff = dates[len(dates) * 2 // 3]
    bins = [[0, 0.0] for _ in range(5)]
    later = []
    train_n = 0
    for day, p, baseline, actual in records:
        index = min(int(p * 5), 4)
        if day < cutoff:
            bins[index][0] += 1
            bins[index][1] += actual - p
            train_n += 1
        else:
            later.append((p, baseline, actual, index))
    n = len(later)
    squared = [0.0, 0.0, 0.0]
    raw_total = adjusted_total = outcomes = 0.0
    for p, baseline, actual, index in later:
        count, residual = bins[index]
        adjusted = min(.999, max(.001, p + residual / (count + 40))) if train_n >= 100 else p
        for i, value in enumerate((p, adjusted, baseline)):
            squared[i] += (value - actual) ** 2
        raw_total += p
        adjusted_total += adjusted
        outcomes += actual
    return dict(cutoff=cutoff, train_n=train_n, n=n, raw_brier=squared[0]/n,
                calibrated_brier=squared[1]/n, baseline_brier=squared[2]/n,
                raw_gap=(raw_total-outcomes)/n, calibrated_gap=(adjusted_total-outcomes)/n)
