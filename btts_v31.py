"""Point-in-time features and chronological BTTS model selection."""
from collections import defaultdict
from datetime import date, timedelta
from itertools import product
from math import exp, log, log1p
from statistics import mean, stdev

from btts import FORM_WINDOWS, apply_model, btts_probability, compare_models, fit_rho

MIN_GAIN = .002
MIN_HOLDOUT = 100


class MatchHistory:
    def __init__(self, team_challengers=False):
        self.team_challengers = team_challengers
        self.scoring = defaultdict(lambda: [0, 0])
        self.teams = defaultdict(list)
        self.leagues = defaultdict(lambda: [0, 0, 0, 0])
        self.n = self.yes = 0

    def _strength(self, team):
        recent = self.teams[team][-20:]
        return sum(gf - ga for gf, ga, _, _ in recent) / (len(recent) + 8)

    def stage(self, home, away, league, h, a):
        return home, away, league, h, a, self._strength(home), self._strength(away)

    def add_day(self, games):
        for home, away, league, h, a, home_strength, away_strength in games:
            self.teams[home].append((h, a, 1, away_strength))
            self.teams[away].append((a, h, 0, home_strength))
            totals = self.leagues[league]
            totals[0] += 1
            totals[1] += h
            totals[2] += a
            totals[3] += int(min(h, a) > 0)
            if self.team_challengers:
                self.scoring[league][0] += int(h > 0)
                self.scoring[league][1] += int(a > 0)
            self.n += 1
            self.yes += int(min(h, a) > 0)

    def eligible(self, home, away, league):
        return min(len(self.teams[home]), len(self.teams[away])) >= 12 and self.leagues[league][0] >= 20

    def features(self, home, away, league):
        n, home_goals, away_goals, yes = self.leagues[league]
        home_rate = (home_goals + 10 * 1.5) / (n + 10)
        away_rate = (away_goals + 10 * 1.2) / (n + 10)
        global_rate = (self.yes + 2) / (self.n + 4)
        baseline = (yes + 30 * global_rate) / (n + 30)
        league_rates = (away_rate, home_rate)

        def summarize(games):
            if not games:
                return (0, 1, 1, exp(-home_rate), exp(-away_rate), 0)
            return (len(games),
                    mean(gf / league_rates[side] for gf, _, side, _ in games),
                    mean(ga / league_rates[1-side] for _, ga, side, _ in games),
                    mean(ga == 0 for _, ga, _, _ in games),
                    mean(gf == 0 for gf, _, _, _ in games),
                    mean(strength for _, _, _, strength in games))

        def relative_rates(team, venue, window):
            games = self.teams[team][-window:]
            weights = [(.94 ** (len(games) - 1 - i)) * (2 if side == venue else 1)
                       for i, (_, _, side, _) in enumerate(games)]
            attack = defence = 4.
            for weight, (gf, ga, side, strength) in zip(weights, games):
                factor = exp(max(-.35, min(.35, .12 * strength)))
                attack += weight * gf * factor / league_rates[side]
                defence += weight * ga / factor / league_rates[1-side]
            return attack / (sum(weights) + 4), defence / (sum(weights) + 4)

        inputs = [baseline, home_rate, away_rate]
        rates = {}
        for window in FORM_WINDOWS:
            ha, hd = relative_rates(home, 1, window)
            aa, ad = relative_rates(away, 0, window)
            rates[window] = (min(6, home_rate * ha * ad), min(6, away_rate * aa * hd))
            inputs.extend(rates[window])
            for team, venue in ((home, 1), (away, 0)):
                recent = self.teams[team][-window:]
                inputs.extend(summarize(recent))
                inputs.extend(summarize([game for game in recent if game[2] == venue]))
        rates["ensemble"] = tuple(mean(pair[i] for pair in rates.values()) for i in (0, 1))
        rates["inputs"] = inputs
        if self.team_challengers:
            self._team_probabilities(rates, home, away, league, baseline, n)
        return rates, baseline

    def _team_probabilities(self, rates, home, away, league, baseline, n):
        home_prior, away_prior = [(count + 5) / (n + 8) for count in self.scoring[league]]

        def posterior(team, venue, window, prior, observed):
            games = self.teams[team][-window:]
            weights = [2 if side == venue else 1 for _, _, side, _ in games]
            return (12 * prior + sum(w * observed(gf, ga)
                                     for w, (gf, ga, _, _) in zip(weights, games))) / (12 + sum(weights))

        def update(probability, factor):
            return probability * factor / (1 - probability + probability * factor)

        home_games = [game for game in self.teams[home] if game[2] == 1][-20:]
        away_games = [game for game in self.teams[away] if game[2] == 0][-20:]

        def venue_form(games, window):
            games = games[-window:]
            n = len(games)
            return (sum(gf for gf, _, _, _ in games) / (n + 6),
                    sum(ga for _, ga, _, _ in games) / (n + 6),
                    (sum(gf > 0 and ga > 0 for gf, ga, _, _ in games) + 6 * baseline) / (n + 6),
                    sum(strength for _, _, _, strength in games) / (n + 6))

        for window in FORM_WINDOWS:
            rates["venue_form", window] = (*venue_form(home_games, window), *venue_form(away_games, window))
            home_scores = mean((posterior(home, 1, window, home_prior, lambda gf, ga: gf > 0),
                                posterior(away, 0, window, home_prior, lambda gf, ga: ga > 0)))
            away_scores = mean((posterior(away, 0, window, away_prior, lambda gf, ga: gf > 0),
                                posterior(home, 1, window, away_prior, lambda gf, ga: ga > 0)))
            score_both = home_scores * away_scores
            league_product = home_prior * away_prior
            rates["team_scoring", window] = update(
                baseline, score_both * (1 - league_product) / (league_product * (1 - score_both)))
            rates["team_btts_frequency", window] = mean(
                posterior(team, venue, window, baseline, lambda gf, ga: gf > 0 and ga > 0)
                for team, venue in ((home, 1), (away, 0)))


def _sigmoid(value):
    e = exp(-abs(value))
    return 1 / (1 + e) if value >= 0 else e / (1 + e)


def _standardize(values, centers, scales):
    return [max(-8, min(8, (x - center) / scale))
            for x, center, scale in zip(values, centers, scales)]


def _fit_logistic(inputs, actual, *, offsets=None, regularization=.05):
    columns = list(zip(*inputs))
    centers = [mean(column) for column in columns]
    scales = [stdev(column) or 1 for column in columns]
    normalized = [[1, *_standardize(row, centers, scales)] for row in inputs]
    coefficients = [0.] * len(normalized[0])
    offsets = [0.] * len(actual) if offsets is None else offsets
    for _ in range(120):
        gradient = [0.] * len(coefficients)
        for row, y, offset in zip(normalized, actual, offsets):
            error = _sigmoid(offset + sum(w * x for w, x in zip(coefficients, row))) - y
            for i, x in enumerate(row):
                gradient[i] += error * x
        for i, g in enumerate(gradient):
            penalty = regularization * coefficients[i] if i else 0
            coefficients[i] -= .12 * (g / len(inputs) + penalty)
    return dict(family="logistic_regression", centers=centers, scales=scales,
                coefficients=coefficients)


def _fit_boosting(inputs, actual):
    """Bernoulli gradient boosting with regularized regression stumps."""
    rate = (sum(actual) + 1) / (len(actual) + 2)
    intercept = log(rate / (1 - rate))
    scores = [intercept] * len(actual)
    stumps = []
    splits = []
    for feature, column in enumerate(zip(*inputs)):
        sorted_values = sorted(column)
        thresholds = sorted({sorted_values[len(column) * q // 8] for q in range(1, 8)}
                            - {sorted_values[-1]})
        for threshold in thresholds:
            left = [i for i, value in enumerate(column) if value <= threshold]
            if min(len(left), len(column) - len(left)) >= 25:
                splits.append((feature, threshold, left))
    for _ in range(48):
        predictions = [_sigmoid(score) for score in scores]
        errors = [y - p for y, p in zip(actual, predictions)]
        hessians = [p * (1 - p) for p in predictions]
        total_error, total_hessian = sum(errors), sum(hessians)
        best_gain = 0
        for feature, threshold, left in splits:
            error = sum(errors[i] for i in left)
            hessian = sum(hessians[i] for i in left)
            other_error = total_error - error
            left_denominator = hessian + 8
            right_denominator = total_hessian - hessian + 8
            gain = (error ** 2 / left_denominator + other_error ** 2 / right_denominator
                    - total_error ** 2 / (total_hessian + 8))
            if gain > best_gain:
                best_gain = gain
                best = (feature, threshold, .10 * error / left_denominator,
                        .10 * other_error / right_denominator)
        if not best_gain:
            break
        stumps.append(best)
        feature, threshold, left_value, right_value = best
        for i, row in enumerate(inputs):
            scores[i] += left_value if row[feature] <= threshold else right_value
    return dict(family="gradient_boosting", intercept=intercept, stumps=stumps)


def _compact_inputs(rates):
    return [value for window in FORM_WINDOWS for value in (
        *rates[window], rates["team_scoring", window] - rates["inputs"][0],
        rates["team_btts_frequency", window] - rates["inputs"][0], *rates["venue_form", window])]


def _ridge_inputs(rates):
    # Include the existing venue, attack, defence and opponent-strength features.
    return rates["inputs"][1:] + [rates[family, window]
                                 for family in ("team_scoring", "team_btts_frequency")
                                 for window in FORM_WINDOWS]


def _matchup_inputs(rates):
    # BTTS depends on both teams scoring, so distinguish low combined attack
    # from a one-sided matchup with the same aggregate scoring rate.
    return _compact_inputs(rates) + [
        value for window in FORM_WINDOWS
        for home, away in (rates[window],)
        for value in (min(home, away), abs(home - away), btts_probability((home, away), 0))
    ]


RIDGE_FEATURES = {
    "team_ridge": _ridge_inputs,
    "team_compact_ridge": _compact_inputs,
    "team_matchup_ridge": _matchup_inputs,
}


def _raw(rates, model, *, intercept_offset=None):
    family = model["family"]
    if family == "logistic_regression" or family in RIDGE_FEATURES:
        if family != "logistic_regression":
            baseline = rates["inputs"][0]
            inputs, offset = RIDGE_FEATURES[family](rates), log(baseline / (1 - baseline))
        else:
            inputs, offset = rates["inputs"], 0.
        values = [1, *_standardize(inputs, model["centers"], model["scales"])]
        return _sigmoid((offset if intercept_offset is None else intercept_offset) + sum(w * x for w, x in zip(model["coefficients"], values)))
    if family == "gradient_boosting":
        values = rates["inputs"]
        return _sigmoid(model["intercept"] + sum(left if values[i] <= threshold else right
                                                for i, threshold, left, right in model["stumps"]))
    if family in {"team_scoring", "team_btts_frequency"}:
        return rates[family, model["window"]]
    return btts_probability(rates[model["window"]], model["rho"])


def predict(rates, baseline, model):
    if model is None:
        return baseline
    if model["family"] == "model_blend":
        return sum(weight * predict(rates, baseline, member)
                   for weight, member in zip(model["blend"], model["members"]))
    return baseline + model["weight"] * (_raw(rates, model) - baseline)


def _select_blend(winners, tune, actual):
    # Fit individual members on training data. Only their locked tuning
    # predictions are available when selecting mixture weights.
    ridge = min(RIDGE_FEATURES, key=lambda family: winners[family][0])
    families = ("poisson", "dixon_coles", ridge)
    members = [winners[family][1] for family in families]
    predictions = [[predict(rates, base, member) for member in members]
                   for _, rates, base, *_ in tune]
    losses = {}
    for counts in product(range(4), repeat=len(members)):
        if sum(counts) != 4:
            continue
        blend = tuple(count / 4 for count in counts)
        losses[blend] = mean((sum(p * w for p, w in zip(row, blend)) - y) ** 2
                             for row, y in zip(predictions, actual))
    blend = min(losses, key=losses.get)
    model = dict(family="model_blend", blend=blend, members=members, weight=1.)
    return (losses[blend], model), {",".join(map(str, b)): loss for b, loss in losses.items()}



def metrics(probabilities, actual):
    n = len(actual)
    bands = [[] for _ in range(5)]
    losses = []
    for p, y in zip(probabilities, actual):
        bands[min(int(p * 5), 4)].append((p, y))
        clipped = min(1 - 1e-12, max(1e-12, p))
        losses.append(-log(clipped) if y else -log1p(-clipped))
    bins = [dict(lower=i / 5, upper=(i + 1) / 5, n=len(rows),
                 predicted=mean(p for p, _ in rows) if rows else None,
                 observed=mean(y for _, y in rows) if rows else None)
            for i, rows in enumerate(bands)]
    return dict(n=n, brier=mean((p-y)**2 for p, y in zip(probabilities, actual)),
                log_loss=mean(losses), gap=mean(probabilities)-mean(actual),
                ece=sum(band["n"] * abs(band["predicted"] - band["observed"])
                        for band in bins if band["n"]) / n, bins=bins)


def assess(records, team_challengers=False):
    """Fit on early dates, select on middle dates, then test the locked choice.

    Records contain day, V31 rates, league prior, full-time goals, and the
    corresponding V30 rates and league prior.
    """
    dates = sorted({row[0] for row in records})
    if len(dates) < 3:
        return None, {"enabled": False, "n": 0}
    tune_start, cutoff = dates[len(dates) // 3], dates[2 * len(dates) // 3]

    def previous_day(day):
        return (date.fromisoformat(day) - timedelta(days=1)).isoformat()

    train = [row for row in records if row[0] < previous_day(tune_start)]
    tune = [row for row in records if tune_start <= row[0] < previous_day(cutoff)]
    final = [row for row in records if row[0] >= cutoff]
    report = dict(fit_before=previous_day(tune_start), tune_start=tune_start,
                  tune_before=previous_day(cutoff), cutoff=cutoff, train_n=len(train),
                  tune_n=len(tune), n=len(final), embargo_n=len(records)-len(train)-len(tune)-len(final),
                  enabled=False)
    if len(train) < 100 or not tune:
        return None, report

    def actual(rows):
        return [int(min(row[3:5]) > 0) for row in rows]

    train_y, tune_y, final_y = map(actual, (train, tune, final))
    configurations = [
        dict(family=family, window=window, rho=fit_rho([row[:5] for row in train], window)
             if family == "dixon_coles" else 0)
        for family in ("poisson", "dixon_coles") for window in (*FORM_WINDOWS, "ensemble")
    ]
    inputs = [row[1]["inputs"] for row in train]
    configurations.extend((_fit_logistic(inputs, train_y), _fit_boosting(inputs, train_y)))
    if team_challengers:
        configurations.extend(dict(family=family, window=window)
                              for family in ("team_scoring", "team_btts_frequency")
                              for window in FORM_WINDOWS)
        offsets = [log(row[2] / (1 - row[2])) for row in train]
        for family, features in RIDGE_FEATURES.items():
            team_inputs = [features(row[1]) for row in train]
            for penalty in (.1, .5, 2.):
                model = _fit_logistic(team_inputs, train_y, offsets=offsets, regularization=penalty)
                configurations.append(dict(model, family=family, regularization=penalty))
    winners = {}
    selection = {}
    for config in configurations:
        raw = [_raw(row[1], config) for row in tune]
        losses = {}
        for weight in (.25, .5, .75, 1):
            loss = mean((base + weight * (p - base) - y) ** 2
                        for p, (_, _, base, *_), y in zip(raw, tune, tune_y))
            losses[str(weight)] = loss
            family = config["family"]
            if family not in winners or loss < winners[family][0]:
                winners[family] = (loss, dict(config, weight=weight))
        key = f"{family}_{config['window']}" if "window" in config else family
        if "regularization" in config:
            key = f"{family}_{config['regularization']}"
        selection[key] = losses
    if team_challengers:
        winners["model_blend"], selection["model_blend"] = _select_blend(winners, tune, tune_y)
    selected = min(winners, key=lambda family: winners[family][0])
    scores = {}
    for family, (loss, model) in winners.items():
        score = metrics([predict(row[1], row[2], model) for row in final], final_y)
        score.update(tune_brier=loss, weight=model["weight"])
        score.update({key: model[key] for key in ("window", "rho", "regularization") if key in model})
        if family == "model_blend":
            score["blend"] = {member["family"]: weight
                              for member, weight in zip(model["members"], model["blend"])}
        scores[family] = score

    # Replay the V30 selection code on the shared date boundaries. Its
    # optional archived calibration is fitted exclusively on its early block.
    v30 = compare_models([(day, old_rates, old_base, h, a)
                          for day, _, _, h, a, old_rates, old_base in records])
    old = v30["models"][v30["selected"]]
    old_predictions = [apply_model(row[5], row[6], old) for row in final]
    scores["v30_candidate"] = dict(metrics(old_predictions, final_y), selected=v30["selected"],
                                   would_enable=v30["enabled"], train_n=v30["train_n"],
                                   tune_n=v30["tune_n"])
    scores["v30_league"] = metrics([row[6] for row in final], final_y)
    scores["league"] = metrics([row[2] for row in final], final_y)
    gain = scores["league"]["brier"] - scores[selected]["brier"]
    enabled = len(final) >= MIN_HOLDOUT and gain >= MIN_GAIN
    report.update(selected=selected, enabled=enabled, gain=gain, min_gain=MIN_GAIN,
                  selection_brier=selection, models=scores)
    return winners[selected][1] if enabled else None, report
