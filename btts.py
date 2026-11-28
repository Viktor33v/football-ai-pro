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


def team_rates(games, side, league_goal_rate):
    """Recent attack and defence, with stronger weight for the relevant venue."""
    games = games[-20:]
    weights = [.91 ** (len(games) - 1 - i) * (1.6 if game[4] == side else 1)
               for i, game in enumerate(games)]
    total = sum(weights) + 5
    return tuple((sum(w * game[field] for w, game in zip(weights, games)) + 5 * league_goal_rate) / total
                 for field in (0, 1))


def individual_model(home, away, home_rate, away_rate, poisson):
    home_attack, home_defence = team_rates(home, 1, (home_rate + away_rate) / 2)
    away_attack, away_defence = team_rates(away, 0, (home_rate + away_rate) / 2)
    league_rate = max(.1, (home_rate + away_rate) / 2)
    # Multiplicative matchup: a weak attack facing a strong defence scores less.
    home_expected = home_rate * home_attack * away_defence / league_rate ** 2
    away_expected = away_rate * away_attack * home_defence / league_rate ** 2
    return poisson(home_expected, 1) * poisson(away_expected, 1)
