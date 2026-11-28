"""Chronological selection for the individual both-teams-to-score model."""
from statistics import mean


def evaluate(records):
    """Fit the blend on early dates and score it once on later dates."""
    dates = sorted({day for day, _, _, _ in records})
    if len(dates) < 2:
        return {"enabled": False, "n": 0, "weight": 0}
    cutoff = dates[len(dates) * 2 // 3]
    train = [row for row in records if row[0] < cutoff]
    holdout = [row for row in records if row[0] >= cutoff]

    def brier(rows, weight):
        return mean((base + weight * (individual - base) - actual) ** 2
                    for _, individual, base, actual in rows)

    weight = min((.25, .5, .75, 1), key=lambda w: brier(train, w))
    model = brier(holdout, weight)
    baseline = brier(holdout, 0)
    return dict(cutoff=cutoff, train_n=len(train), n=len(holdout), weight=weight,
                model=model, baseline=baseline,
                enabled=len(holdout) >= 100 and baseline-model >= .002)
