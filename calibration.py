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


def validate_walk_forward(records):
    """Fit the calibrator early, choose on the middle block, report the locked final."""
    from datetime import date, timedelta
    from btts_v31 import metrics

    rows = sorted(records, key=lambda row: row[0])
    dates = sorted({row[0] for row in rows})
    if len(dates) < 3:
        return float, [], {"n": 0}
    middle, final = dates[len(dates) // 3], dates[2 * len(dates) // 3]
    train_end = (date.fromisoformat(middle) - timedelta(days=1)).isoformat()
    tune_end = (date.fromisoformat(final) - timedelta(days=1)).isoformat()
    train = [row for row in rows if row[0] < train_end]
    tune = [row for row in rows if middle <= row[0] < tune_end]
    held = [row for row in rows if row[0] >= final]
    bins = [[0, 0.] for _ in range(5)]
    for _, p, _, y in train:
        cell = bins[min(int(p * 5), 4)]
        cell[0] += 1
        cell[1] += y - p

    def adjust(p):
        count, residual = bins[min(int(p * 5), 4)]
        return min(.999, max(.001, p + residual / (count + 40)))

    tune_gain = (sum((p-y)**2 - (adjust(p)-y)**2 for _, p, _, y in tune) / len(tune)
                 if tune else 0.)
    enabled = len(train) >= 100 and len(tune) >= 100 and tune_gain >= .002
    applied = adjust if enabled else float
    actual = [y for _, _, _, y in held]
    raw = metrics([p for _, p, _, _ in held], actual)
    model = metrics([applied(p) for _, p, _, _ in held], actual)
    base = metrics([b for _, _, b, _ in held], actual)
    return applied, [(applied(p), b, y) for _, p, b, y in held], {
        "cutoff": final, "train_n": len(train), "tune_n": len(tune), "n": len(held),
        "raw_brier": raw["brier"], "calibrated_brier": model["brier"], "baseline_brier": base["brier"],
        "raw_gap": raw["gap"], "calibrated_gap": model["gap"], "tune_gain": tune_gain,
        "calibration_enabled": enabled, "raw": raw, "model": model, "baseline": base,
    }


def available_days(days, record, through=None):
    """Yield UTC-day batches, releasing each result after an intervening day."""
    from datetime import date, timedelta

    delayed_day = None
    delayed = None
    for day, batch in sorted(days.items()):
        previous = (date.fromisoformat(day) - timedelta(days=1)).isoformat()
        if delayed_day is not None and delayed_day < previous:
            record(delayed)
            delayed_day = None
        yield day, batch
        if delayed_day is not None:
            record(delayed)
        delayed_day, delayed = day, batch
    if through and delayed_day is not None and date.fromisoformat(delayed_day) < through - timedelta(days=1):
        record(delayed)
