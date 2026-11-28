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
