"""Offline walk-forward research for the four configured half-goal handicaps."""
import argparse
from collections import Counter, defaultdict, deque
from dataclasses import dataclass
from datetime import timedelta
import json
from math import exp, log
from pathlib import Path
from statistics import mean, pvariance

from audit_btts_leagues import GammaStrength, interval
from audit_first_half_v34 import END, FINAL, TUNE
from audit_goal_factors import matches
from audit_odds_v34 import stored_quote_issues
from audit_totals_v34 import intensities
from btts import FORM_WINDOWS, dixon_coles_factor, fit_rho
from btts_v31 import MatchHistory, MIN_GAIN, MIN_HOLDOUT, _fit_logistic, _raw, metrics
from calibration import validate_walk_forward
from forward28 import regular_full_score
from handicaps import HANDICAPS, HANDICAP_LABELS, outcomes, probabilities

GAMMA = (.96, 24, 24, 1.)
WEIGHTS = (0., .25, .5, .75, 1.)


@dataclass
class Forecast:
    day: str
    league: str
    season: str
    goals: tuple
    actual: dict
    base: dict
    rates: dict
    poisson: dict
    gamma: dict
    elo: dict
    features: list


def dixon_probabilities(rates, rho):
    prediction = probabilities(*rates)
    h, a = rates
    for gh in (0, 1):
        for ga in (0, 1):
            change = exp(-h-a)*h**gh*a**ga*(dixon_coles_factor(gh, ga, h, a, rho)-1)
            for market, event in outcomes(gh, ga).items():
                prediction[market] += change*event
    return {market: min(1., max(0., p)) for market, p in prediction.items()}


def complement(home_win, away_win):
    return {5: 1-away_win, 6: home_win, 7: 1-home_win, 8: away_win}


def rows_for(games):
    history = MatchHistory()
    strength = defaultdict(lambda: GammaStrength(GAMMA))
    elo = defaultdict(lambda: 1500.)
    league_wins = defaultdict(Counter)
    pooled_wins = Counter()
    queue = deque()
    days = defaultdict(list)
    for game in games:
        # V33 uses completed matches that have both regular-time scores.
        if game[-1] is not None:
            days[game[0]].append(game)

    def release(group):
        by_league = defaultdict(list)
        staged = []
        deltas = Counter()
        for _, _, league, home, away, score, _ in group:
            h, a = (league, home), (league, away)
            by_league[league].append((h, a, *score))
            staged.append(history.stage(h, a, league, *score))
            diff = score[0]-score[1]
            expected = 1/(1+10**((elo[a]-elo[h]-55)/400))
            change = 20*((1. if diff > 0 else .5 if diff == 0 else 0.)-expected)
            deltas[h] += change
            deltas[a] -= change
            for m, y in ((6, diff >= 2), (8, diff <= -2)):
                league_wins[league][m] += y
                pooled_wins[m] += y
        for key, delta in deltas.items():
            elo[key] += delta
        for league, batch in by_league.items():
            n, hg, ag, _ = history.leagues[league]
            strength[league].observe(batch, ((hg+15)/(n+10), (ag+12)/(n+10)))
        history.add_day(staged)

    for day, group in sorted(days.items()):
        while queue and queue[0][0] < day-timedelta(days=1):
            release(queue.popleft()[1])
        for _, season, league, home, away, goals, _ in group:
            h, a = (league, home), (league, away)
            if not history.eligible(h, a, league):
                continue
            n, hg, ag, _ = history.leagues[league]
            base = complement(*((league_wins[league][m]+30*(pooled_wins[m]+2)/(history.n+4))/(n+30)
                                for m in (6, 8)))
            home_rate, away_rate = (hg+15)/(n+10), (ag+12)/(n+10)
            rates = {}
            for w in FORM_WINDOWS:
                rates[w] = ((intensities(history, h, 1, 0, w)+intensities(history, a, 0, 1, w))/2,
                            (intensities(history, a, 0, 0, w)+intensities(history, h, 1, 1, w))/2)
            gamma_rates = strength[league].predict(h, a, (home_rate, away_rate))
            # The league rates already contain home advantage.
            elo_gap = (elo[h]-elo[a])/400
            total = home_rate+away_rate
            elo_home = total/(1+exp(-log(home_rate/away_rate)-elo_gap))
            features = [elo_gap, home_rate, away_rate, *gamma_rates]
            for w in FORM_WINDOWS:
                features.extend(rates[w])
                for team in (h, a):
                    form = history.teams[team][-w:]
                    features.extend((mean(f-b for f,b,_,_ in form),
                                     pvariance(f for f,_,_,_ in form),
                                     pvariance(b for _,b,_,_ in form),
                                     mean(opponent for _,_,_,opponent in form)))
            yield Forecast(str(day), league, season, tuple(goals), outcomes(*goals), base, rates,
                           {w: probabilities(*v) for w, v in rates.items()}, probabilities(*gamma_rates),
                           probabilities(elo_home, total-elo_home), features)
        queue.append((day, group))


def evaluate(rows):
    train = [r for r in rows if r.season < min(TUNE)]
    tune = [r for r in rows if r.season in TUNE]
    final = [r for r in rows if r.season == FINAL]
    adjustments = {}
    for m in HANDICAPS:
        adjust, _, audit = validate_walk_forward([(r.day, r.poisson[20][m], r.base[m], r.actual[m])
                                                  for r in (*train, *tune)])
        adjustments[m] = (adjust, audit.get("calibration_enabled", False))

    # Three disjoint margin groups. Normalize one-vs-rest heads before
    # constructing complementary handicap outcomes.
    fits = [_fit_logistic([r.features for r in train],
                         [int(r.actual[6] if side == 6 else r.actual[8] if side == 8
                              else not (r.actual[6] or r.actual[8])) for r in train],
                         regularization=.5) for side in (6, 0, 8)]

    def elo_form(r):
        home, middle, away = [_raw({"inputs": r.features}, model) for model in fits]
        total = home+middle+away
        return complement(home/total, away/total)

    def blend(row, estimate, weight):
        return {m: row.base[m]+weight*(estimate[m]-row.base[m]) for m in HANDICAPS}

    def loss(row, estimate):
        return sum((estimate[m]-row.actual[m])**2 for m in HANDICAPS)

    window, weight = min(((w, z) for w in FORM_WINDOWS for z in WEIGHTS),
                         key=lambda pair: mean(loss(r, blend(r, r.poisson[pair[0]], pair[1])) for r in tune))
    rho = fit_rho([(r.day, {window: tuple(min(6., t) for t in r.rates[window])},
                    0., *r.goals) for r in train], window)
    predictors = {
        "league": lambda r: r.base,
        "v33": lambda r: {m: adjustments[m][0](r.poisson[20][m]) for m in HANDICAPS},
        "poisson": lambda r: blend(r, r.poisson[window], weight),
        "dixon_coles": lambda r: blend(r, dixon_probabilities(r.rates[window], rho), weight),
    }
    selected = {"poisson_window": window, "poisson_weight": weight, "dixon_rho": rho}
    for name, estimate in (("gamma_poisson", lambda r: r.gamma), ("elo", lambda r: r.elo),
                           ("elo_form", elo_form)):
        z = min(WEIGHTS, key=lambda w: mean(loss(r, blend(r, estimate(r), w)) for r in tune))
        selected[name] = z
        predictors[name] = lambda r, estimate=estimate, z=z: blend(r, estimate(r), z)

    leagues = sorted({r.league for r in final})
    comparisons = 2*len(HANDICAPS)*(len(predictors)-1)*(len(leagues)+1)

    def score(batch, league_gate=False):
        days = [r.day for r in batch]
        forecasts = {name: [predict(r) for r in batch] for name, predict in predictors.items()}
        output = {}
        for m, (label, _, _) in HANDICAPS.items():
            outcomes_m = [r.actual[m] for r in batch]
            output[label] = {}
            for name, estimates in forecasts.items():
                values = [r[m] for r in estimates]
                result = metrics(values, outcomes_m)
                for ref in ("league", "v33"):
                    differences = [(b[m]-y)**2-(p-y)**2 for b,p,y in zip(forecasts[ref], values, outcomes_m)]
                    result[f"gain_vs_{ref}"] = mean(differences)
                    result[f"ci95_vs_{ref}"] = interval(days, differences, draws=16000, comparisons=comparisons)
                bounds = result["ci95_vs_league"]
                result["passes_league_gate"] = bool(
                    league_gate and name not in {"league", "v33"} and len(batch) >= MIN_HOLDOUT
                    and bounds and bounds[0] >= MIN_GAIN)
                output[label][name] = result
        return output

    return dict(train=len(train), tune=len(tune), final=len(final), comparisons=comparisons,
                selected=selected, v33_calibration={HANDICAPS[m][0]: v[1] for m,v in adjustments.items()},
                pooled=score(final),
                leagues={l: score([r for r in final if r.league == l], True) for l in leagues})


def settlement_audit(journal, results):
    counts = Counter()
    pending = Counter()
    for r in journal.values():
        market = r.get("market")
        if market not in HANDICAP_LABELS:
            continue
        counts["rows"] += 1
        quote = r.get("priced_forecast")
        if isinstance(quote, dict):
            counts["priced"] += 1
            counts["priced_metadata_inconsistent"] += bool(stored_quote_issues(r, quote))
        if r.get("result") is None:
            pending[r.get("settlement_issue", "not_checked")] += 1
            continue
        counts["settled"] += 1
        goals = regular_full_score(results.get(str(r.get("fixture_id")), {}))
        if goals is None:
            counts["settled_without_score"] += 1
            continue
        side, point = HANDICAP_LABELS[market]
        counts["settled_rechecked"] += 1
        counts["settlement_mismatch"] += int(side*(goals[0]-goals[1])+point > 0) != r["result"]
    return {"counts": counts, "pending": pending}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("openfootball", type=Path)
    parser.add_argument("--archive", type=Path)
    parser.add_argument("--journal", type=Path)
    args = parser.parse_args()
    games = [g for g in matches(args.openfootball, FINAL) if g[0] < END]
    report = evaluate(list(rows_for(games)))
    if args.archive and args.journal:
        report["settlement"] = settlement_audit(json.loads(args.journal.read_text()),
                                                json.loads(args.archive.read_text()))
    print(json.dumps(report, indent=2, ensure_ascii=False))
