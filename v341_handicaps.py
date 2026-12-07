"""Handicap feature replay from ece1aef, with frozen prospective inference."""
from collections import Counter, defaultdict, deque
from dataclasses import dataclass
from datetime import timedelta
from math import exp, isfinite, log
from statistics import mean, pvariance

from audit_btts_leagues import GammaStrength
from btts import FORM_WINDOWS, dixon_coles_factor
from btts_v31 import MatchHistory, _fit_logistic, _raw
from handicaps import HANDICAPS, outcomes, probabilities
from schedule import kickoff_utc
from smart import completed_score

GAMMA = (.96, 24, 24, 1.)


@dataclass
class Forecast:
    day: str
    league: str
    season: str | int
    goals: tuple | None
    actual: dict | None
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


def rows_for(games, future=()):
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

    for game in future:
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
            yield Forecast(str(day), league, season, tuple(goals) if goals is not None else None,
                           outcomes(*goals) if goals is not None else None, base, rates,
                           {w: probabilities(*v) for w, v in rates.items()}, probabilities(*gamma_rates),
                           probabilities(elo_home, total-elo_home), features)
        queue.append((day, [game for game in group if game[5] is not None]))


TRAIN_END = "2022-23"
LEAGUES = {"PL": "en.1", "BL1": "de.1", "PD": "es.1", "SA": "it.1", "FL1": "fr.1"}


def fit_elo_form(train):
    if not train or any(row.season >= TRAIN_END or row.actual is None for row in train):
        raise ValueError("Only original training seasons are eligible")
    inputs = [row.features for row in train]
    return [_fit_logistic(inputs,
                          [int(row.actual[side] if side in (6, 8)
                               else not (row.actual[6] or row.actual[8])) for row in train],
                          regularization=.5) for side in (6, 0, 8)]


def validate_probabilities(values):
    if (set(values) != set(HANDICAPS) or not all(isfinite(p) and 0 <= p <= 1 for p in values.values())
            or abs(values[5]+values[8]-1) > 1e-10 or abs(values[7]+values[6]-1) > 1e-10
            or values[6] > values[5]+1e-10 or values[8] > values[7]+1e-10):
        raise ValueError("Inconsistent half-goal handicap probabilities")


def predict(row, lock):
    scores = [_raw({"inputs": row.features}, model) for model in lock["elo_form_fitted_coefficients"]]
    elo_form = complement(scores[0]/sum(scores), scores[2]/sum(scores))
    window = lock["poisson_window"]
    candidates = {
        "league": row.base,
        "reference": row.poisson[20],
        "poisson": row.poisson[window],
        "dixon_coles": dixon_probabilities(row.rates[window], lock["dixon_rho"]),
        "gamma_poisson": row.gamma,
        "elo": row.elo,
        "elo_form": elo_form,
    }
    for name, weight_key in (("poisson", "poisson_weight"), ("dixon_coles", "poisson_weight"),
                             ("gamma_poisson", "gamma_weight"), ("elo", "elo_weight"),
                             ("elo_form", "elo_form_weight")):
        z = lock[weight_key]
        candidates[name] = {m: row.base[m]+z*(candidates[name][m]-row.base[m]) for m in HANDICAPS}
    for estimate in candidates.values():
        validate_probabilities(estimate)
    return candidates


def prospective(archive, future, now, lock):
    history = []
    for match in archive.values():
        kickoff = kickoff_utc(match.get("utcDate"))
        code = (match.get("competition") or {}).get("code")
        score = completed_score(match)
        if code in LEAGUES and kickoff and 0 < (now.date()-kickoff.date()).days <= 365 and score:
            home, away = (match[side]["id"] for side in ("homeTeam", "awayTeam"))
            history.append((kickoff.date(), "", LEAGUES[code], home, away, score[:2], score[2:]))
    queries = []
    by_id = {}
    for match in future:
        code = match["competition"]["code"]
        if code in LEAGUES:
            fid = match["id"]
            kickoff = kickoff_utc(match["utcDate"])
            if kickoff <= now:
                raise ValueError("Expected strictly future fixture")
            home, away = (match[side]["id"] for side in ("homeTeam", "awayTeam"))
            queries.append((kickoff.date(), fid, LEAGUES[code], home, away, None, None))
            by_id[fid] = code
    for row in rows_for(sorted(history), queries):
        if row.goals is None:
            yield row.season, by_id[row.season], predict(row, lock)
