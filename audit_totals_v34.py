"""Research-only chronological replay of the already examined V34 archive."""
import argparse
import json
from collections import Counter
from dataclasses import dataclass, replace
from math import exp, lgamma, log, log1p
from pathlib import Path
from statistics import mean

from audit_btts_prospective import DOMESTIC
from audit_btts_v34 import END, FORM_WINDOWS, PROFILES, confidence, logit, split, walk
from bot import prob
from btts import dixon_coles_factor, fit_rho
from btts_v31 import MatchHistory, _fit_logistic, _raw, metrics
from calibration import validate_walk_forward

FAMILIES = ("poisson", "gamma_poisson", "dixon_coles", "negative_binomial", "logistic")
SHAPES = (2, 4, 8, 16, 32, 64, None)


class TotalsHistory(MatchHistory):
    def __init__(self):
        super().__init__()
        self.overs = Counter()
        self.total_overs = 0

    def add_day(self, games):
        super().add_day(games)
        for _, _, league, home, away, *_ in games:
            hit = int(home + away >= 3)
            self.overs[league] += hit
            self.total_overs += hit


def historical_features(history, home, away, league):
    """Replay the V33.1 total before calibration using the production formula."""
    frequency = (history.total_overs + 2) / (history.n + 4)
    baseline = (history.overs[league] + 30 * frequency) / (history.leagues[league][0] + 30)

    def typical(team, venue, field):
        games = history.teams[team]
        recent = games[-20:]
        specific = [row[field] for row in games if row[2] == venue][-10:]
        weights = [.92 ** (len(recent) - 1 - i) for i in range(len(recent))]
        weighted = sum(row[field] * w for row, w in zip(recent, weights)) / sum(weights)
        return (sum(specific) + 4 * weighted) / (len(specific) + 4)

    def adjusted(team, field, direction):
        recent = history.teams[team][-20:]
        return sum(row[field] * exp(max(-.35, min(.35, direction * .12 * row[3])))
                   for row in recent) / len(recent)

    def intensity(team, rival, venue):
        return ((typical(team, venue, 0) + typical(rival, 1 - venue, 1)) / 2
                + (adjusted(team, 0, 1) + adjusted(rival, 1, -1)) / 2) / 2

    totals_form = {}
    for window in FORM_WINDOWS:
        summaries = []
        for team, venue in ((home, 1), (away, 0)):
            games = history.teams[team]
            for sample in (games[-window:], [row for row in games if row[2] == venue][-window:]):
                n = len(sample)
                summaries.append((n, sum(r[0] for r in sample) / n if n else 0.,
                                  sum(r[1] for r in sample) / n if n else 0.,
                                  (sum(r[0] + r[1] >= 3 for r in sample) + 6 * baseline) / (n + 6)))
        totals_form[window] = summaries
    return dict(league_over=baseline, form=totals_form,
                v33_raw=(prob(intensity(home, away, 1) + intensity(away, home, 0), 3) + 3 * baseline) / 4)


def poisson_ll(rate, goals):
    return goals * log(rate) - rate - lgamma(goals + 1)


def nb_ll(rate, goals, shape):
    ratio = log1p(rate / shape)
    return (lgamma(shape + goals) - lgamma(shape) - lgamma(goals + 1)
            - shape * ratio + goals * (log(rate / shape) - ratio))


@dataclass(frozen=True)
class ScoreLaw:
    rates: tuple
    family: str = "poisson"
    shape: float | None = None
    rho: float = 0.
    target: float | None = None

    def base_log_score(self, h, a):
        home, away = self.rates
        k = self.shape
        if k is not None and self.family == "gamma_poisson":
            total = h + a
            ratio = log1p((home + away) / k)
            return (lgamma(k + total) - lgamma(k) - lgamma(h + 1) - lgamma(a + 1)
                    - (k + total) * ratio + h * log(home / k) + a * log(away / k))
        if k is not None and self.family == "negative_binomial":
            return nb_ll(home, h, k) + nb_ll(away, a, k)
        return poisson_ll(home, h) + poisson_ll(away, a) + log(dixon_coles_factor(h, a, home, away, self.rho))

    def base_totals(self):
        return tuple(sum(exp(self.base_log_score(h, g - h)) for h in range(g + 1))
                     for g in range(3))

    def log_score(self, h, a):
        p = self.base_log_score(h, a)
        if self.target is None:
            return p
        under = sum(self.base_totals())
        return p + (log(self.target / (1 - under)) if h + a >= 3 else log((1 - self.target) / under))

    def markets(self):
        low = self.base_totals()
        over = 1 - sum(low)
        zero = [exp(-r) if self.shape is None else exp(-self.shape * log1p(r / self.shape))
                for r in self.rates]
        # The DC correction preserves the two one-team marginals.
        both = 1 - sum(zero) + exp(self.base_log_score(0, 0))
        p11 = exp(self.base_log_score(1, 1))
        overlap = both - p11
        if self.target is not None:
            factor = (1 - self.target) / (1 - over)
            low = tuple(p * factor for p in low)
            p11 *= factor
            overlap *= self.target / over
            both = p11 + overlap
            over = self.target
        return (*low, over), both, overlap, p11


def features(row, window):
    windows = FORM_WINDOWS if window == "ensemble" else (window,)
    return [row["league_over"], *row["rates"][window],
            *(v for w in windows for v in row["inputs"][w][3:]),
            *(part[-1] for w in windows for part in row["form"][w])]


def outcome(row):
    return int(sum(row["score"]) >= 3)


def fit_models(train, tune):
    observations = [(str(r["day"]), r["rates"], r["league_over"], *r["score"]) for r in train]
    selected = {}
    tuning = {}

    def tuning_loss(predictions):
        return mean((p - outcome(r)) ** 2 for r, p in zip(tune, predictions))

    for family in FAMILIES:
        trials = []
        for window in PROFILES:
            model = dict(window=window, shape=None, rho=0., fit=None, weight=0.)
            if family in {"gamma_poisson", "negative_binomial"}:
                model["shape"] = max(SHAPES, key=lambda k: sum(
                    ScoreLaw(r["rates"][window], family, k).base_log_score(*r["score"]) for r in train))
            elif family == "dixon_coles":
                model["rho"] = fit_rho(observations, window)
            elif family == "logistic":
                offsets = [logit(prob(sum(r["rates"][window]), 3)) for r in train]
                model["fit"] = _fit_logistic([features(r, window) for r in train],
                                             [outcome(r) for r in train], offsets=offsets,
                                             regularization=.5)
            if family == "logistic":
                baseline = [prob(sum(r["rates"][window]), 3) for r in tune]
                raw = [logistic_prediction(row, model, p) for row, p in zip(tune, baseline)]
                model["weight"] = min((0., .25, .5, .75, 1.), key=lambda weight: tuning_loss(
                    [p + weight * (q - p) for p, q in zip(baseline, raw)]))
            trials.append((tuning_loss([prediction(r, family, model).markets()[0][3] for r in tune]), model))
        winner = min(trials, key=lambda trial: trial[0])
        selected[family] = winner[1]
        tuning[family] = {m["window"]: loss for loss, m in trials}
    return selected, tuning


def logistic_prediction(row, model, base):
    return _raw({"inputs": features(row, model["window"])}, model["fit"], intercept_offset=logit(base))


def prediction(row, family, model):
    law = ScoreLaw(row["rates"][model["window"]], family, model["shape"], model["rho"])
    if family == "logistic":
        base = prob(sum(law.rates), 3)
        target = base + model["weight"] * (logistic_prediction(row, model, base) - base)
        return replace(law, target=target)
    return law


def evaluate(rows, models, adjust):
    actual = [outcome(r) for r in rows]
    both_hit = [int(min(r["score"]) > 0) for r in rows]
    exact_total = [min(3, sum(r["score"])) for r in rows]
    v33 = [adjust(r["v33_raw"]) for r in rows]
    result = {"v33_1": metrics(v33, actual)}
    for family, model in models.items():
        laws = [prediction(r, family, model) for r in rows]
        totals, both, overlap, p11 = zip(*(law.markets() for law in laws))
        for bands, b, joint, draw in zip(totals, both, overlap, p11):
            if (abs(sum(bands) - 1) > 1e-12 or min(*bands, b, joint, draw) < 0
                    or joint > min(b, bands[3]) + 1e-12 or abs(b - joint - draw) > 1e-12):
                raise ValueError(f"Incoherent forecast: {family}")
        over = [p[3] for p in totals]
        deltas = [(p - y) ** 2 - (q - y) ** 2 for p, q, y in zip(v33, over, actual)]
        ci, blocks = confidence(rows, deltas, len(FAMILIES) * (len(DOMESTIC) + 1))
        result[family] = dict(**metrics(over, actual), gain=mean(deltas), ci95=ci, blocks=blocks,
                              score_log_loss=-mean(law.log_score(*r["score"]) for law, r in zip(laws, rows)),
                              total_log_loss=-mean(log(p[g]) for p, g in zip(totals, exact_total)),
                              total_mean=list(map(mean, zip(*totals))),
                              total_actual=[exact_total.count(i) / len(rows) for i in range(4)],
                              btts=metrics(both, both_hit))
    return result


def report(archive):
    rows, skipped = walk(archive, history=TotalsHistory(), extra_features=historical_features)
    train, tune, replay = split(rows)
    models, tuning = fit_models(train, tune)
    calibrator, _, metadata = validate_walk_forward([(str(r["day"]), r["v33_raw"], r["league_over"], outcome(r))
                                                      for r in (*train, *tune)])
    form = {w: [list(map(mean, zip(*(r["form"][w][i] for r in replay)))) for i in range(4)]
            for w in FORM_WINDOWS}
    return dict(train=len(train), tune=len(tune), replay=len(replay), independent_holdout=0,
                activation=False, end_exclusive=str(END), skipped=skipped, form=form,
                v33_calibration={key: metadata[key] for key in ("calibration_enabled", "tune_gain", "cutoff")},
                models={f: {k: v for k, v in m.items() if k != "fit"} for f, m in models.items()},
                tuning=tuning, pooled=evaluate(replay, models, calibrator),
                leagues={code: evaluate(group, models, calibrator) for code in DOMESTIC
                         if (group := [r for r in replay if r["league"] == code])})


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path)
    args = parser.parse_args()
    print(json.dumps(report(json.loads(args.archive.read_text())), indent=2))
