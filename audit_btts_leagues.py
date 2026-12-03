"""Offline per-league Gamma–Poisson and Dixon–Coles BTTS audit."""
import argparse
from collections import defaultdict, deque
from datetime import date, timedelta
from itertools import product
import json
from pathlib import Path
from random import Random
from statistics import mean

from audit_btts_seasons import LEAGUES, league_rates
from btts import FORM_WINDOWS, btts_probability, fit_rho
from btts_v31 import MatchHistory, MIN_GAIN, MIN_HOLDOUT, metrics

TRAIN = tuple(f"{y}-{(y + 1) % 100:02}" for y in range(2016, 2022))
TUNE = ("2022-23", "2023-24")
EXCLUDED = "2024-25"
FINAL = "2025-26"
# End before the first date in the previous Football AI PRO archive.
FINAL_BEFORE = date(2025, 11, 28)
CONFIGS = tuple(product((.90, .96, .99), (6, 24), (6, 24), (.5, 1.)))


class GammaStrength:
    def __init__(self, config):
        self.decay, self.attack_prior, self.defence_prior, self.home_weight = config
        self.attack = defaultdict(lambda: (0., 0.))
        self.defence = defaultdict(lambda: (0., 0.))

    def season_boundary(self, returning):
        # Returning teams carry half their effective evidence. Entrants start
        # at the target division's prior, even if they played there in the past.
        for ledger in (self.attack, self.defence):
            for team in list(ledger):
                if team not in returning:
                    del ledger[team]
                else:
                    ledger[team] = tuple(.5 * v for v in ledger[team])

    def parameters(self, home, away, rates):
        def rate(ledger, team, prior):
            goals, exposure = ledger[team]
            return (goals + prior) / (exposure + prior)

        midpoint = mean(rates)
        h, a = (midpoint + self.home_weight * (v-midpoint) for v in rates)
        ah, aa = (rate(self.attack, team, self.attack_prior) for team in (home, away))
        dh, da = (rate(self.defence, team, self.defence_prior) for team in (home, away))
        return h, a, ah, aa, dh, da

    def predict(self, home, away, rates):
        h, a, ah, aa, dh, da = self.parameters(home, away, rates)
        return min(6., h*ah*da), min(6., a*aa*dh)

    def observe(self, games, rates):
        prepared = [(game, self.parameters(*game[:2], rates)) for game in games]
        for (home, away, gh, ga), (h, a, ah, aa, dh, da) in prepared:
            for ledger, team, goals, exposure in (
                    (self.attack, home, gh, h*da), (self.attack, away, ga, a*dh),
                    (self.defence, home, ga, a*aa), (self.defence, away, gh, h*ah)):
                count, prior_exposure = ledger[team]
                ledger[team] = self.decay*count + goals, self.decay*prior_exposure + exposure


def season_rows(root, league, season):
    path = root / season / f"{league}.json"
    return json.loads(path.read_text(encoding="utf-8"))["matches"]


def roster(rows):
    return {r[key] for r in rows for key in ("team1", "team2")}


def read_seasons(root, league):
    previous = set()
    for season in (*TRAIN, *TUNE, FINAL):
        path = root / season / f"{league}.json"
        if not path.exists() and season in TRAIN:
            continue
        raw = season_rows(root, league, season)
        if season == FINAL:
            # Membership only from the excluded season. Its scores are unused.
            previous &= roster(season_rows(root, league, EXCLUDED))
        teams = roster(raw)
        games = defaultdict(list)
        fixtures = set()
        unscored = []
        for r in raw:
            day = date.fromisoformat(r["date"])
            if season == FINAL and day >= FINAL_BEFORE:
                continue
            home, away = r["team1"], r["team2"]
            if home == away or (home, away) in fixtures:
                raise ValueError(f"Duplicate or invalid fixture in {path}: {home} / {away}")
            fixtures.add((home, away))
            score = r.get("score")
            if isinstance(score, dict):
                score = score.get("ft")
            if score is None:
                unscored.append(day)
                continue
            if len(score) != 2 or any(type(x) is not int or x < 0 for x in score):
                raise ValueError(f"Invalid score in {path}: {score}")
            games[day].append((home, away, *score))
        # These two competitions were curtailed in 2019/20. The archive
        # includes cancelled fixtures and some earlier postponed games.
        cancelled = {"fr.1": 101, "nl.1": 74}.get(league) if season == "2019-20" else None
        if not games or (unscored and len(unscored) != cancelled):
            raise ValueError(f"Missing score inside research period in {path}")
        yield season, teams & previous, sorted(games.items()), len(unscored)
        previous = teams


def walk(seasons, league, configs=CONFIGS):
    history = MatchHistory()
    strengths = [GammaStrength(c) for c in configs]
    previous_end = date.min
    for season, returning, days, _ in seasons:
        if days[0][0] <= previous_end:
            raise ValueError(f"Overlapping seasons in {league}")
        for model in strengths:
            model.season_boundary(returning)
        history.teams = defaultdict(list, {t: matches for t, matches in history.teams.items() if t in returning})
        pending = deque()

        def release():
            _, games = pending.popleft()
            rates = league_rates(history, league)
            for model in strengths:
                model.observe(games, rates)
            history.add_day([history.stage(h, a, league, gh, ga) for h, a, gh, ga in games])

        for day, games in days:
            while pending and pending[0][0] < day - timedelta(days=1):
                release()
            rates = league_rates(history, league)
            for home, away, gh, ga in games:
                if history.leagues[league][0] < 20:
                    continue
                recent, prior = history.features(home, away, league)
                if not history.eligible(home, away, league):
                    # For entrants the standalone Dixon–Coles reference uses the
                    # league scoring rates until both teams have enough history.
                    recent = dict.fromkeys((*FORM_WINDOWS, "ensemble"), rates)
                indexed = {i: m.predict(home, away, rates) for i, m in enumerate(strengths)}
                yield str(day), season, prior, recent, indexed, gh, ga
            pending.append((day, games))
        while pending:
            release()
        previous_end = days[-1][0]


def interval(days, errors, draws=4000):
    # Paired 14-day block bootstrap. All fixtures in a block move together.
    groups = defaultdict(list)
    start = date.fromisoformat(days[0])
    for day, error in zip(days, errors):
        groups[(date.fromisoformat(day)-start).days // 14].append(error)
    blocks = [(sum(v), len(v)) for v in groups.values()]
    if len(blocks) < 2:
        return None
    random = Random(33)
    sampled = []
    for _ in range(draws):
        sample = random.choices(blocks, k=len(blocks))
        sampled.append(sum(a for a, _ in sample) / sum(n for _, n in sample))
    sampled.sort()
    return sampled[draws//40], sampled[draws-draws//40-1]


def evaluate(rows, configs=CONFIGS):
    train = [r for r in rows if r[1] in TRAIN]
    tune = [r for r in rows if r[1] in TUNE]
    final = [r for r in rows if r[1] == FINAL]
    if not max(r[0] for r in train) < min(r[0] for r in tune) <= max(r[0] for r in tune) < min(r[0] for r in final):
        raise ValueError("Overlapping evaluation periods")
    candidates = {"dixon_coles": [], "gamma": [], "hybrid": []}
    for w in (*FORM_WINDOWS, "ensemble"):
        rho = fit_rho([(r[0], r[3], r[2], *r[-2:]) for r in train], w)
        candidates["dixon_coles"].append((w, rho, lambda r, w=w: r[3][w]))
    for i, config in enumerate(configs):
        rho = fit_rho([(r[0], r[4], r[2], *r[-2:]) for r in train], i)
        rates = lambda r, i=i: r[4][i]
        candidates["gamma"].append((config, 0., rates))
        candidates["hybrid"].append((config, rho, rates))

    def actual(r):
        return int(min(r[-2:]) > 0)

    def prediction(r, rates, rho, weight):
        return r[2] + weight*(btts_probability(rates(r), rho) - r[2])

    locked = {}
    for name, options in candidates.items():
        choices = [(mean((prediction(r, rates, rho, w)-actual(r))**2 for r in tune), params, rho, w, rates)
                   for params, rho, rates in options for w in (.25, .5, .75, 1.)]
        locked[name] = min(choices, key=lambda x: x[0])
    selected = min(locked, key=lambda name: locked[name][0])
    outcomes = [actual(r) for r in final]
    days = [r[0] for r in final]
    base = [r[2] for r in final]
    scores = {"league": metrics(base, outcomes)}
    for name, (_, params, rho, weight, rates) in locked.items():
        forecast = [prediction(r, rates, rho, weight) for r in final]
        gains = [(b-y)**2 - (p-y)**2 for b, p, y in zip(base, forecast, outcomes)]
        scores[name] = dict(metrics(forecast, outcomes), parameters=params, rho=rho, weight=weight,
                            gain=mean(gains), ci95=interval(days, gains))
    result = scores[selected]
    confirmed = (len(final) >= MIN_HOLDOUT and result["gain"] >= MIN_GAIN
                 and result["ci95"] is not None and result["ci95"][0] >= MIN_GAIN)
    return dict(train_n=len(train), tune_n=len(tune), final_n=len(final), selected=selected,
                tune_choices={name: value[:4] for name, value in locked.items()},
                confirmed=confirmed, scores=scores)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("data", type=Path)
    args = parser.parse_args()
    report = {}
    for league in LEAGUES:
        seasons = list(read_seasons(args.data, league))
        report[league] = dict(evaluate(list(walk(seasons, league))),
                              season_counts={s: sum(len(g) for _, g in days) for s, _, days, _ in seasons},
                              unscored=sum(n for _, _, _, n in seasons))
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
