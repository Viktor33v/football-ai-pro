"""Offline BTTS walk-forward audit on public-domain OpenFootball results."""
import argparse
from collections import defaultdict, deque
from datetime import date, timedelta
import json
from math import exp, log
from pathlib import Path
import sys

from btts import btts_probability, fit_rho
from btts_v31 import MatchHistory, MIN_GAIN, _fit_logistic, _raw, metrics

SEASONS = ("2020-21", "2021-22", "2022-23", "2023-24", "2024-25")
LEAGUES = ("en.1", "de.1", "es.1", "it.1", "fr.1", "nl.1")
WINDOW_END = date(2025, 7, 1)


class TeamRatings:
    def __init__(self):
        self.attack = defaultdict(float)
        self.defence = defaultdict(float)
        self.elo = defaultdict(float)
        self.attack_counts = defaultdict(lambda: (0., 0.))
        self.defence_counts = defaultdict(lambda: (0., 0.))

    @staticmethod
    def posterior(counts, prior):
        goals, exposure = counts
        return (prior + goals) / (prior + exposure)

    def rates(self, home, away, league_rates):
        a, b = league_rates
        return (min(6., a * exp(self.attack[home] + self.defence[away])),
                min(6., b * exp(self.attack[away] + self.defence[home])))

    def bayes_rates(self, home, away, league_rates, prior):
        a, b = league_rates
        attack = self.attack_counts
        defence = self.defence_counts
        return (min(6., a * self.posterior(attack[home], prior) * self.posterior(defence[away], prior)),
                min(6., b * self.posterior(attack[away], prior) * self.posterior(defence[home], prior)))

    def elo_expectation(self, home, away):
        return 1 / (1 + 10 ** (-(self.elo[home] - self.elo[away] + 60) / 400))

    def update_day(self, games, league_rates):
        # Compute the whole day's updates from the same pre-update state.
        updates = []
        for home, away, h, a in games:
            mu_h, mu_a = self.rates(home, away, league_rates)
            a0, b0 = league_rates
            ah, aa = (self.posterior(self.attack_counts[t], 12) for t in (home, away))
            dh, da = (self.posterior(self.defence_counts[t], 12) for t in (home, away))
            margin = (1 if h > a else 0 if h < a else .5) - self.elo_expectation(home, away)
            updates.append((home, away, h, a, h-mu_h, a-mu_a, a0*da, b0*dh, b0*aa, a0*ah, margin))
        for home, away, h, a, err_h, err_a, exp_h, exp_a, def_h, def_a, margin in updates:
            for team, residual, conceded, scored, attack_exp, def_exp, goal_difference in (
                    (home, err_h, a, h, exp_h, def_h, margin),
                    (away, err_a, h, a, exp_a, def_a, -margin)):
                self.attack[team] = max(-.9, min(.9, .975*self.attack[team] + .04*residual))
                def_error = err_a if team == home else err_h
                self.defence[team] = max(-.9, min(.9, .975*self.defence[team] + .04*def_error))
                self.elo[team] += 20 * goal_difference
                for ledger, result, exposure in ((self.attack_counts, scored, attack_exp),
                                                 (self.defence_counts, conceded, def_exp)):
                    goals, expected = ledger[team]
                    ledger[team] = (.96*goals + result, .96*expected + exposure)


def league_rates(history, league):
    n, hg, ag, _ = history.leagues[league]
    return (hg + 15)/(n + 10), (ag + 12)/(n + 10)


def walk_matches(matches, league):
    history, ratings, pending = MatchHistory(), TeamRatings(), deque()
    for day, season, games in matches:
        while pending and pending[0][0] < day - timedelta(days=1):
            _, old = pending.popleft()
            ratings.update_day(old, league_rates(history, league))
            history.add_day([history.stage(h, a, league, gh, ga) for h, a, gh, ga in old])
        rates = league_rates(history, league)
        for home, away, h, a in games:
            if not history.eligible(home, away, league):
                continue
            recent, prior = history.features(home, away, league)
            elo = ratings.elo_expectation(home, away) - .5
            raw = {"dynamic_poisson": btts_probability(ratings.rates(home, away, rates)),
                   **{f"gamma_{k}": btts_probability(ratings.bayes_rates(home, away, rates, k))
                      for k in (6, 12, 24)}}
            features = [elo, abs(elo), raw["dynamic_poisson"], raw["gamma_12"]]
            yield (day, season, league, prior, recent, raw, features, h, a)
        pending.append((day, games))


def load_matches(root, league):
    previous_end = date.min
    for season in SEASONS:
        path = root / season / f"{league}.json"
        matches = defaultdict(list)
        fixtures = set()
        unscored = []
        for row in json.loads(path.read_text(encoding="utf-8"))["matches"]:
            day = date.fromisoformat(row["date"])
            home, away = row["team1"], row["team2"]
            score = row.get("score", {}).get("ft")
            if (home, away) in fixtures or home == away or not previous_end < day < WINDOW_END:
                raise ValueError(f"Invalid fixture in {path}: {home} / {away} / {day}")
            fixtures.add((home, away))
            if score is None:
                unscored.append(day)
                continue
            if len(score) != 2 or any(type(x) is not int or x < 0 for x in score):
                raise ValueError(f"Invalid score in {path}")
            matches[day].append((home, away, *score))
        teams = {team for home, away in fixtures for team in (home, away)}
        if len(fixtures) != len(teams) * (len(teams) - 1):
            raise ValueError(f"Incomplete round-robin season in {path}")
        if not matches or (unscored and (season != SEASONS[-1] or min(unscored) <= max(matches))):
            raise ValueError(f"Unscored matches inside the evaluation data in {path}")
        if unscored:
            print(f"{season} {league}: excluding {len(unscored)} unscored trailing fixtures", file=sys.stderr)
        previous_end = max(matches)
        yield from ((day, season, games) for day, games in sorted(matches.items()))


def label(row):
    return int(min(row[-2:]) > 0)


def evaluate(rows):
    fit = [r for r in rows if r[1] in SEASONS[:2]]
    tune = [r for r in rows if r[1] in SEASONS[2:4]]
    final = [r for r in rows if r[1] == SEASONS[-1]]
    if not (max(r[0] for r in fit) < min(r[0] for r in tune)
            and max(r[0] for r in tune) < min(r[0] for r in final)):
        raise ValueError("Overlapping date blocks")
    dc = {window: fit_rho([(str(r[0]), r[4], r[3], *r[-2:]) for r in fit], window)
          for window in (5, 10, 20, "ensemble")}
    elo = _fit_logistic([r[6] for r in fit], [label(r) for r in fit], regularization=.5)
    candidates = {
        "dixon_coles": {str(w): lambda r, w=w: btts_probability(r[4][w], dc[w]) for w in dc},
        "dynamic_poisson": {"online": lambda r: r[5]["dynamic_poisson"]},
        "gamma_poisson": {str(k): lambda r, k=k: r[5][f"gamma_{k}"] for k in (6, 12, 24)},
        "elo_logistic": {"elo_and_attack_defence": lambda r: _raw({"inputs": r[6]}, elo)},
    }

    def score(batch, predict):
        return metrics([predict(r) for r in batch], [label(r) for r in batch])

    locked = {}
    for family, variants in candidates.items():
        trials = []
        for name, raw in variants.items():
            for weight in (0.25, .5, .75, 1.):
                def predict(row, raw=raw, weight=weight):
                    return row[3] + weight * (raw(row) - row[3])
                loss = sum((predict(r)-label(r))**2 for r in tune) / len(tune)
                trials.append((loss, name, weight, predict))
        locked[family] = min(trials, key=lambda choice: choice[:3])
    selected = min(locked, key=lambda family: locked[family][0])
    predictors = {"league": lambda r: r[3], **{f: v[3] for f, v in locked.items()}}
    overall = {f: score(final, predict) for f, predict in predictors.items()}
    return dict(train_n=len(fit), tune_n=len(tune), final_n=len(final), selected=selected,
                min_gain=MIN_GAIN, gain=overall["league"]["brier"]-overall[selected]["brier"],
                choices={f: v[:3] for f, v in locked.items()}, final=overall,
                by_league={league: {f: score([r for r in final if r[2] == league], predict)
                                    for f, predict in predictors.items()}
                           for league in sorted({r[2] for r in final})},
                by_tuning_season={season: {f: score([r for r in tune if r[1] == season], predict)
                                           for f, predict in predictors.items()}
                                  for season in SEASONS[2:4]})


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("data", type=Path, help="OpenFootball season directories")
    args = parser.parse_args()
    rows = [row for league in LEAGUES for row in walk_matches(load_matches(args.data, league), league)]
    print(json.dumps(evaluate(rows), indent=2))


if __name__ == "__main__":
    main()
