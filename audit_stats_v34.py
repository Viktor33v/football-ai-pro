"""Offline comparison of score-only and enriched team-form models."""
from argparse import ArgumentParser
from collections import Counter, defaultdict, deque
from dataclasses import dataclass
from datetime import date, timedelta
from itertools import groupby
import json
from math import log
from pathlib import Path
from statistics import mean
from zipfile import ZipFile

from audit_btts_leagues import interval
from btts_v31 import _fit_logistic, _raw, metrics

LEAGUES = ("England", "France", "Germany", "Italy", "Spain")
MARKETS = ("BTTS", "over_0_5_1h", "over_2_5")


@dataclass(frozen=True)
class Game:
    day: date
    league: str
    teams: tuple
    scores: tuple
    extras: tuple


def wyscout_events(events):
    """Count only regular-time events with unambiguous tags."""
    statistics = defaultdict(Counter)
    periods = set()
    seen = set()
    for event in events:
        period = event["matchPeriod"]
        if period not in {"1H", "2H"}:
            continue
        if event["id"] in seen:
            raise ValueError("duplicate event")
        seen.add(event["id"])
        periods.add(period)
        totals = statistics[event["teamId"], period]
        tags = {tag["id"] for tag in event["tags"]}
        shot = (event["eventName"] == "Shot"
                or event["subEventName"] in {"Free kick shot", "Penalty"})
        if shot:
            totals["shots"] += 1
        if event["subEventName"] == "Corner":
            totals["corners"] += 1
        if event["eventName"] == "Foul":
            totals["yellow"] += bool({1702, 1703} & tags)
            totals["red"] += bool({1701, 1703} & tags)
        if 102 in tags:
            totals["own_goal"] += 1
        elif 101 in tags and shot:
            totals["goal"] += 1
    if periods != {"1H", "2H"}:
        raise ValueError("incomplete periods")
    return statistics


def load_wyscout(match_zip, event_zip, *, fixture_builder=None):
    games = []
    coverage = defaultdict(Counter)
    with ZipFile(match_zip) as fixtures, ZipFile(event_zip) as events:
        for league in LEAGUES:
            grouped = defaultdict(list)
            with events.open(f"events_{league}.json") as stream:
                for event in json.load(stream):
                    grouped[event["matchId"]].append(event)
            with fixtures.open(f"matches_{league}.json") as stream:
                for row in json.load(stream):
                    summary = coverage[league]
                    summary["fixtures"] += 1
                    match_events = grouped.pop(row["wyId"], [])
                    teams = sorted(row["teamsData"].values(), key=lambda r: r["side"], reverse=True)
                    if len(teams) != 2 or [t["side"] for t in teams] != ["home", "away"]:
                        raise ValueError("invalid fixture sides")
                    ids = tuple(t["teamId"] for t in teams)
                    scores = tuple((t["score"], t["scoreHT"]) for t in teams)
                    if row["status"] != "Played" or row["duration"] != "Regular":
                        summary["not_regular"] += 1
                        continue
                    try:
                        counts = wyscout_events(match_events)
                    except ValueError:
                        summary["incomplete_events"] += 1
                        continue
                    extras = []
                    for team in ids:
                        a, b = (counts[team, p] for p in ("1H", "2H"))
                        extras.append(tuple(x for key in ("shots", "corners", "yellow", "red")
                                            for x in (a[key]+b[key], a[key])))
                    observed = []
                    for team, other in (ids, ids[::-1]):
                        halves = [counts[team, p]["goal"]+counts[other, p]["own_goal"]
                                  for p in ("1H", "2H")]
                        observed.append((sum(halves), halves[0]))
                    if tuple(observed) != scores:
                        summary["score_conflict"] += 1
                        continue
                    summary["verified"] += 1
                    for i, name in enumerate(("shots", "corners", "yellow", "red")):
                        summary[name] += sum(r[2*i] for r in extras)
                        summary[f"{name}_1h"] += sum(r[2*i+1] for r in extras)
                    game = Game(date.fromisoformat(row["dateutc"][:10]), league, ids, scores, tuple(extras))
                    games.append(fixture_builder(game, row, match_events) if fixture_builder else game)
            if grouped:
                coverage[league]["orphan_event_matches"] = len(grouped)
    return games, coverage


def team_form(history, venue, start, end):
    values = []
    for window in (5, 10, 20):
        recent = history[-window:]
        weights = [.94**(len(recent)-1-i)*(2 if side == venue else 1)
                   for i, (side, _) in enumerate(recent)]
        values.extend(sum(w*row[1][i] for w, row in zip(weights, recent))/sum(weights)
                      for i in range(start, end))
    return values


def rows_for(games):
    histories = defaultdict(list)
    priors = defaultdict(lambda: [0, 0, 0])
    counts = Counter()
    pending = deque()
    for day, batch in groupby(sorted(games, key=lambda g: g.day), key=lambda g: g.day):
        today = list(batch)
        while pending and pending[0][0] < day-timedelta(days=1):
            _, ready = pending.popleft()
            for game in ready:
                home, away = game.scores
                outcomes = (int(min(home[0], away[0]) > 0), int(home[1]+away[1] > 0),
                            int(home[0]+away[0] >= 3))
                counts[game.league] += 1
                for i, y in enumerate(outcomes):
                    priors[game.league][i] += y
                for side in (0, 1):
                    other = 1-side
                    history = histories[game.league, game.teams[side]]
                    history.append((side, (*game.scores[side], *game.scores[other],
                                           *game.extras[side], *game.extras[other])))
        for game in today:
            home_history, away_history = (histories[game.league, t] for t in game.teams)
            if min(len(home_history), len(away_history)) < 5:
                continue
            base = team_form(home_history, 0, 0, 4) + team_form(away_history, 1, 0, 4)
            end = 4+2*len(game.extras[0])
            extra = team_form(home_history, 0, 4, end) + team_form(away_history, 1, 4, end)
            h, a = game.scores
            actual = (int(min(h[0], a[0]) > 0), int(h[1]+a[1] > 0), int(h[0]+a[0] >= 3))
            prior = tuple((n+5)/(counts[game.league]+10) for n in priors[game.league])
            yield day, base, extra, actual, prior
        pending.append((day, today))


def compare(games, tune_start, final_start):
    rows = list(rows_for(games))
    train = [r for r in rows if r[0] < tune_start-timedelta(days=1)]
    tune = [r for r in rows if tune_start <= r[0] < final_start-timedelta(days=1)]
    final = [r for r in rows if r[0] >= final_start]
    if min(len(train), len(tune), len(final)) < 20:
        raise ValueError("Not enough chronological observations for all three blocks")
    results = {}
    for i, market in enumerate(MARKETS):
        def offset(row):
            p = row[4][i]
            return log(p/(1-p))

        scores = {"league": [r[4][i] for r in final]}
        weights = {}
        for name, extra in (("goals_only", False), ("enriched", True)):
            def inputs(row):
                return row[1]+row[2] if extra else row[1]

            model = _fit_logistic([inputs(r) for r in train], [r[3][i] for r in train],
                                  offsets=[offset(r) for r in train], regularization=.5)

            def blend(row, w):
                p = _raw({"inputs": inputs(row)}, model, intercept_offset=offset(row))
                return row[4][i]+w*(p-row[4][i])

            weight = min((0., .25, .5, .75, 1.),
                         key=lambda w: mean((blend(row, w)-row[3][i])**2 for row in tune))
            scores[name] = [blend(row, weight) for row in final]
            weights[name] = weight
        y = [r[3][i] for r in final]
        differences = [(b-z)**2-(p-z)**2 for b, p, z in zip(scores["goals_only"], scores["enriched"], y)]
        results[market] = dict(weights=weights, delta=mean(differences),
                               ci95=interval([str(r[0]) for r in final], differences, comparisons=6),
                               models={name: metrics(p, y) for name, p in scores.items()})
    return dict(train=len(train), tune=len(tune), final=len(final), markets=results)


if __name__ == "__main__":
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("matches", type=Path)
    parser.add_argument("events", type=Path)
    args = parser.parse_args()
    games, coverage = load_wyscout(args.matches, args.events)
    print(json.dumps(dict(coverage=coverage, **compare(games, date(2017, 12, 1), date(2018, 2, 15))),
                     ensure_ascii=False, indent=2))
