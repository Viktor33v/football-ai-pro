"""Chronological comparison of full-match over 2.5 models."""
import argparse
from collections import defaultdict, deque
from dataclasses import dataclass
from datetime import date, timedelta
import json
from math import exp, log
from pathlib import Path
from statistics import mean

from audit_btts_leagues import GammaStrength, interval
from audit_first_half_v34 import END, FINAL, TUNE
from audit_goal_factors import matches
from bot import prob
from btts import FORM_WINDOWS, dixon_coles_factor, fit_rho
from btts_v31 import MIN_GAIN, MIN_HOLDOUT, MatchHistory, _fit_logistic, _raw, metrics
from calibration import validate_walk_forward

GAMMA = (.96, 24, 24, 1.)


@dataclass
class Forecast:
    day: str
    league: str
    season: str
    score: tuple
    league_prior: float
    v33: float
    rates: dict
    gamma: tuple
    features: list

    @property
    def actual(self):
        return int(sum(self.score) >= 3)


def total_probability(rates, rho=0.):
    """Over 2.5 under Dixon–Coles; all four corrected cells sum to zero."""
    home, away = rates
    low_score_mass_change = exp(-home-away) * sum(
        home**h * away**a * (dixon_coles_factor(h, a, home, away, rho)-1)
        for h in (0, 1) for a in (0, 1))
    return prob(home+away, 3)-low_score_mass_change


def intensities(history, team, venue, field, window):
    matches = history.teams[team]
    recent = matches[-window:]
    same_venue = [r[field] for r in matches if r[2] == venue][-min(10, window):]
    weights = [.92**(len(recent)-1-i) for i in range(len(recent))]
    weighted = sum(r[field]*w for r, w in zip(recent, weights))/sum(weights)
    typical = (sum(same_venue)+4*weighted)/(len(same_venue)+4)
    direction = 1 if field == 0 else -1
    adjusted = mean(r[field]*exp(max(-.35, min(.35, direction*.12*r[3]))) for r in recent)
    return (typical+adjusted)/2


def rows_for(games):
    history = MatchHistory()
    strengths = defaultdict(lambda: GammaStrength(GAMMA))
    totals = defaultdict(int)
    pending = deque()
    days = defaultdict(list)
    total_over = 0
    for game in games:
        # The production V33 comparison learns from matches with both scores.
        if game[-1] is not None:
            days[game[0]].append(game)

    def release(group):
        nonlocal total_over
        by_league = defaultdict(list)
        staged = []
        for _, _, league, home, away, score, _ in group:
            h, a = (league, home), (league, away)
            by_league[league].append((h, a, *score))
            staged.append(history.stage(h, a, league, *score))
            over = int(sum(score) >= 3)
            totals[league] += over
            total_over += over
        for league, fixtures in by_league.items():
            n, hg, ag, _ = history.leagues[league]
            strengths[league].observe(fixtures, ((hg+15)/(n+10), (ag+12)/(n+10)))
        history.add_day(staged)

    for day, group in sorted(days.items()):
        while pending and pending[0][0] < day-timedelta(days=1):
            release(pending.popleft()[1])
        for _, season, league, home, away, score, _ in group:
            home, away = (league, home), (league, away)
            if not history.eligible(home, away, league):
                continue
            n, hg, ag, _ = history.leagues[league]
            league_prior = (totals[league]+30*(total_over+2)/(history.n+4))/(n+30)
            home_rate, away_rate = (hg+15)/(n+10), (ag+12)/(n+10)
            gamma = strengths[league].predict(home, away, (home_rate, away_rate))
            rates = {}
            features = [home_rate, away_rate, (hg+ag)/n, *gamma]
            for window in FORM_WINDOWS:
                h = (intensities(history, home, 1, 0, window)+intensities(history, away, 0, 1, window))/2
                a = (intensities(history, away, 0, 0, window)+intensities(history, home, 1, 1, window))/2
                rates[window] = (h, a)
                features.extend((h, a))
                for team in (home, away):
                    past = history.teams[team][-window:]
                    features.extend((mean(r[0]+r[1] >= 3 for r in past), mean(r[3] for r in past)))
            raw = (total_probability(rates[20])+3*league_prior)/4
            yield Forecast(str(day), league, season, tuple(score), league_prior, raw, rates, gamma, features)
        pending.append((day, group))


def evaluate(rows):
    train = [r for r in rows if r.season < min(TUNE)]
    tune = [r for r in rows if r.season in TUNE]
    final = [r for r in rows if r.season == FINAL]
    adjust, _, audit = validate_walk_forward([(r.day, r.v33, r.league_prior, r.actual)
                                              for r in (*train, *tune)])

    def offset(r):
        return log(r.league_prior/(1-r.league_prior))

    fit = _fit_logistic([r.features for r in train], [r.actual for r in train],
                        offsets=[offset(r) for r in train], regularization=.5)

    def blend(r, p, weight):
        return r.league_prior+weight*(p-r.league_prior)

    weights = (0., .25, .5, .75, 1.)
    window, poisson_weight = min(((w, s) for w in FORM_WINDOWS for s in weights),
        key=lambda pair: mean((blend(r, total_probability(r.rates[pair[0]]), pair[1])-r.actual)**2
                              for r in tune))
    rho = fit_rho([(r.day, {window: tuple(min(6., v) for v in r.rates[window])},
                    r.league_prior, *r.score) for r in train], window)
    candidates = {"gamma_poisson": lambda r: total_probability(r.gamma),
                  "logistic": lambda r: _raw({"inputs": r.features}, fit, intercept_offset=offset(r))}
    selected = {"poisson_window": window, "poisson_weight": poisson_weight, "dixon_rho": rho}
    predictions = {
        "league": lambda r: r.league_prior, "v33": lambda r: adjust(r.v33),
        "poisson": lambda r: blend(r, total_probability(r.rates[window]), poisson_weight),
        "dixon_coles": lambda r: blend(r, total_probability(r.rates[window], rho), poisson_weight),
    }
    for name, model in candidates.items():
        weight = min(weights, key=lambda w: mean((blend(r, model(r), w)-r.actual)**2 for r in tune))
        selected[name] = weight
        predictions[name] = lambda r, model=model, weight=weight: blend(r, model(r), weight)

    leagues = sorted({r.league for r in final})
    comparisons = 2 * (len(predictions)-1) * (len(leagues)+1)

    def score(batch, league_gate=False):
        days = [r.day for r in batch]
        outcomes = [r.actual for r in batch]
        estimates = {name: [model(r) for r in batch] for name, model in predictions.items()}
        result = {}
        for name, values in estimates.items():
            stats = metrics(values, outcomes)
            for ref in ("league", "v33"):
                gains = [(b-y)**2-(p-y)**2 for b, p, y in zip(estimates[ref], values, outcomes)]
                stats[f"gain_vs_{ref}"] = mean(gains)
                stats[f"ci95_vs_{ref}"] = interval(days, gains, comparisons=comparisons)
            bounds = stats["ci95_vs_league"]
            stats["passes_league_gate"] = bool(
                league_gate and name not in {"league", "v33"} and len(batch) >= MIN_HOLDOUT
                and bounds and bounds[0] >= MIN_GAIN)
            result[name] = stats
        return result

    return dict(train=len(train), tune=len(tune), final=len(final), selected=selected,
                v33_calibration=audit.get("calibration_enabled", False), comparisons=comparisons,
                pooled=score(final),
                leagues={league: score([r for r in final if r.league == league], True) for league in leagues})


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("openfootball", type=Path)
    args = parser.parse_args()
    games = [game for game in matches(args.openfootball, FINAL) if game[0] < END]
    print(json.dumps(evaluate(list(rows_for(games))), indent=2))
