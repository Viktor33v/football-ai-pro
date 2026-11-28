"""Chronological selection for the individual both-teams-to-score model."""
from math import exp, expm1, log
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


FORM_WINDOWS = (5, 10, 20)


def matchup_rates(home, away, home_rate, away_rate):
    """Estimate matchup intensities with venue and pre-match opponent strength."""
    prior = max(.1, (home_rate + away_rate) / 2)

    def rates(games, side, window):
        games = games[-window:]
        weights = [.91 ** (len(games) - 1 - i) * (1.6 if game[4] == side else 1)
                   for i, game in enumerate(games)]
        attack = defence = 0.0
        for weight, game in zip(weights, games):
            # Positive opponent strength raises the value of goals scored against it
            # and discounts goals conceded to it.
            adjustment = exp(max(-.35, min(.35, .12 * game[5])))
            attack += weight * game[0] * adjustment
            defence += weight * game[1] / adjustment
        denominator = sum(weights) + 5
        return (attack + 5 * prior) / denominator, (defence + 5 * prior) / denominator

    results = {}
    for window in FORM_WINDOWS:
        ha, hd = rates(home, 1, window)
        aa, ad = rates(away, 0, window)
        results[window] = (min(6, home_rate * ha * ad / prior ** 2),
                           min(6, away_rate * aa * hd / prior ** 2))
    results["ensemble"] = tuple(mean(rates[i] for rates in results.values()) for i in (0, 1))
    return results


def dixon_coles_factor(home_score, away_score, home_rate, away_rate, rho):
    """Low-score probability factors for a fixed pair of Poisson intensities."""
    if (home_score, away_score) == (0, 0):
        return 1 - home_rate * away_rate * rho
    if (home_score, away_score) == (0, 1):
        return 1 + home_rate * rho
    if (home_score, away_score) == (1, 0):
        return 1 + away_rate * rho
    if (home_score, away_score) == (1, 1):
        return 1 - rho
    return 1.0


def btts_probability(rates, rho=0):
    home, away = rates
    poisson = -expm1(-home) * -expm1(-away)
    return poisson - rho * home * away * exp(-home-away)


def fit_rho(rows, window):
    """Maximize the low-score likelihood with chronological, fixed intensities."""
    # Intensities are capped at six. This grid keeps all four factors positive.
    return max((i / 1000 for i in range(-150, 26, 5)), key=lambda rho: (
        sum(log(dixon_coles_factor(h, a, *rates[window], rho))
            for _, rates, _, h, a in rows if h <= 1 and a <= 1) - 8 * rho ** 2
    ))


def apply_model(rates, baseline, model):
    if not model:
        return baseline
    value = rates[model["window"]]
    p = value if model["rho"] is None else btts_probability(value, model["rho"])
    p = baseline + model["weight"] * (p - baseline)
    if model["bias"] is not None:
        offset = model["bias"][min(int(p * 5), 4)]
        p = min(1.0, max(0.0, p + offset))
    return p


def compare_models(records):
    """Fit, tune and test on three disjoint blocks of UTC dates."""
    dates = sorted({row[0] for row in records})
    if len(dates) < 3:
        return {"enabled": False, "n": 0, "selected": None, "models": {}}
    midpoint, cutoff = dates[len(dates) // 3], dates[len(dates) * 2 // 3]
    train = [row for row in records if row[0] < midpoint]
    tune = [row for row in records if midpoint <= row[0] < cutoff]
    holdout = [row for row in records if row[0] >= cutoff]

    def outcomes(rows):
        return [int(min(h, a) > 0) for _, _, _, h, a in rows]

    def predicted(rows, model):
        return [apply_model(rates, base, model) for _, rates, base, _, _ in rows]

    def score(predictions, actual):
        return mean((p-y)**2 for p, y in zip(predictions, actual))

    def calibration(predictions, actual):
        bands = [[0, 0.0] for _ in range(5)]
        for p, y in zip(predictions, actual):
            band = bands[min(int(p * 5), 4)]
            band[0] += 1
            band[1] += y-p
        return [error/(n+40) for n, error in bands]

    train_y, tune_y, holdout_y = map(outcomes, (train, tune, holdout))
    base_p = predicted(holdout, None)
    baseline = score(base_p, holdout_y)
    models = {}
    configurations = [
        (f"{family}_{window}", window, fit_rho(train, window) if family == "dixon_coles" else 0)
        for family in ("poisson", "dixon_coles") for window in (*FORM_WINDOWS, "ensemble")
    ]
    if all("v30_previous" in row[1] for row in records):
        configurations.append(("v30_previous", "v30_previous", None))
    for name, window, rho in configurations:
        best = None
        for weight in (.25, .5, .75, 1):
            model = dict(window=window, rho=rho, weight=weight, bias=None)
            bias = calibration(predicted(train, model), train_y)
            for correction in (None, bias):
                candidate = dict(model, bias=correction)
                value = score(predicted(tune, candidate), tune_y)
                if best is None or value < best["tune_brier"]:
                    best = dict(candidate, tune_brier=value)
        raw = predicted(holdout, dict(best, bias=None))
        calibrated = predicted(holdout, dict(best, bias=calibration(
            predicted(train, dict(best, bias=None)), train_y)))
        used = predicted(holdout, best)
        models[name] = dict(
            best, brier=score(used, holdout_y), raw_brier=score(raw, holdout_y),
            calibrated_brier=score(calibrated, holdout_y),
            raw_gap=mean(raw)-mean(holdout_y), calibrated_gap=mean(calibrated)-mean(holdout_y),
        )
    selected = min(models, key=lambda name: models[name]["tune_brier"])
    best = models[selected]
    return dict(fit_before=midpoint, cutoff=cutoff, train_n=len(train), tune_n=len(tune),
                n=len(holdout), selected=selected, model=best["brier"], baseline=baseline,
                baseline_gap=mean(base_p)-mean(holdout_y),
                enabled=len(holdout) >= 100 and baseline-best["brier"] >= .002,
                models=models)
