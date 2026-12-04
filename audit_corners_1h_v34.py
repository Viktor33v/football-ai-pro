"""Offline first-half corners over 3.5 research."""
from argparse import ArgumentParser
from collections import Counter, defaultdict, deque
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from itertools import groupby
import json
from math import exp, lgamma, log, log1p
from pathlib import Path
from statistics import mean

from audit_btts_leagues import interval
from audit_impect_stats_v34 import load_impect
from audit_stats_v34 import Game, load_wyscout
from bot import prob
from btts import FORM_WINDOWS
from btts_v31 import MIN_GAIN, MIN_HOLDOUT, _fit_logistic, _raw, metrics

TUNE_START = date(2017, 12, 1)
FINAL_START = date(2018, 2, 15)
EXTERNAL_START = date(2024, 3, 1)
DISPERSIONS = (0., .025, .05, .1, .2, .4)
WYSCOUT_FIRST_HALF_CORNERS = 3


@dataclass
class Row:
    day: date
    league: str
    count: int
    base: float
    rates: dict
    inputs: list

    @property
    def actual(self):
        return int(self.count >= 4)


def impect_first_half(events, teams):
    corners = [e for e in events if e["periodId"] == 1 and e["actionType"] == "CORNER"]
    if len({e["id"] for e in corners}) != len(corners) or any(e["squadId"] not in teams for e in corners):
        raise ValueError("duplicate or unassigned first-half corner")
    counts = Counter(e["squadId"] for e in corners)
    return tuple((counts[team],) for team in teams)


def load_footystats(path):
    """Read explicit half counts from the advertised historical demo only."""
    items = json.loads(path.read_text())["data"]
    fixtures = Counter(r.get("id") for r in items)
    coverage = Counter(fixtures=len(items))
    games = []
    for row in items:
        if row.get("season") != "2024/2025":
            raise ValueError("expected the documented Premier League 2024/25 demo")
        teams = row.get("homeID"), row.get("awayID")
        if (row.get("status") != "complete" or type(row.get("id")) is not int
                or fixtures[row["id"]] != 1 or any(type(t) is not int or t <= 0 for t in teams)
                or teams[0] == teams[1] or type(row.get("date_unix")) is not int):
            coverage["invalid_fixture"] += 1
            continue
        halves = []
        for side in ("a", "b"):
            first, second, full = (row.get(f"team_{side}_{field}")
                                   for field in ("fh_corners", "2h_corners", "corners"))
            if (any(type(value) is not int or value < 0 for value in (first, second, full))
                    or first+second != full):
                break
            halves.append((first,))
        if (len(halves) != 2 or type(row.get("corner_fh_count")) is not int
                or sum(value[0] for value in halves) != row["corner_fh_count"]):
            coverage["missing_or_conflicting_halves"] += 1
            continue
        day = datetime.fromtimestamp(row["date_unix"], timezone.utc).date()
        games.append(Game(day, "Premier League", teams, (), tuple(halves)))
        coverage["verified"] += 1
    return games, coverage


def rows_for(games, corner_index):
    teams = defaultdict(list)
    leagues = defaultdict(lambda: [0, 0, 0, 0])
    pending = deque()

    def net_strength(key):
        games = teams[key][-20:]
        return sum(f-a for _, f, a, _ in games)/(len(games)+8)

    def release(batch):
        updates = []
        for game in batch:
            h, a = (game.league, game.teams[0]), (game.league, game.teams[1])
            hf, af = (side[corner_index] for side in game.extras)
            updates.extend(((h, (0, hf, af, net_strength(a))), (a, (1, af, hf, net_strength(h)))))
            totals = leagues[game.league]
            totals[0] += 1
            totals[1] += hf
            totals[2] += af
            totals[3] += hf+af >= 4
        for key, value in updates:
            teams[key].append(value)

    def team_form(key, side, n, league_rates):
        games = teams[key][-n:]
        weights = [.94**(len(games)-i-1)*(2 if venue == side else 1)
                   for i, (venue, _, _, _) in enumerate(games)]
        total = sum(weights)+6
        attack, defence = 6., 6.
        for w, (venue, f, a, strength) in zip(weights, games):
            adjustment = exp(max(-.35, min(.35, .12*strength)))
            attack += w*f*adjustment/league_rates[venue]
            defence += w*a/(league_rates[1-venue]*adjustment)
        over = mean(f+a >= 4 for _, f, a, _ in games)
        opponent = mean(strength for _, _, _, strength in games)
        return attack/total, defence/total, over, opponent

    for day, group in groupby(sorted(games, key=lambda g: g.day), key=lambda g: g.day):
        today = list(group)
        while pending and pending[0][0] < day-timedelta(days=1):
            release(pending.popleft()[1])
        for game in today:
            h, a = (game.league, game.teams[0]), (game.league, game.teams[1])
            n, hc, ac, over = leagues[game.league]
            if n < 20 or min(len(teams[h]), len(teams[a])) < 5:
                continue
            league_rates = (hc+25)/(n+10), (ac+20)/(n+10)
            prior = (over+5)/(n+10)
            rates = {}
            inputs = [*league_rates]
            for window in FORM_WINDOWS:
                ha, hd, h_over, hs = team_form(h, 0, window, league_rates)
                aa, ad, a_over, away_strength = team_form(a, 1, window, league_rates)
                rates[window] = league_rates[0]*ha*ad + league_rates[1]*aa*hd
                inputs.extend((ha, hd, aa, ad, h_over, a_over, hs, away_strength, rates[window]))
            yield Row(day, game.league, sum(side[corner_index] for side in game.extras), prior, rates, inputs)
        pending.append((day, today))


def negative_binomial(rate, dispersion):
    if dispersion == 0:
        return prob(rate, 4)
    shape = 1/dispersion
    failure = rate/(rate+shape)
    mass = exp(-shape*log1p(rate/shape))
    cdf = mass
    for k in range(1, 4):
        mass *= failure*(shape+k-1)/k
        cdf += mass
    return min(1., max(0., 1-cdf))


def count_loss(actual, rate, dispersion):
    if dispersion == 0:
        return rate-actual*log(rate)+lgamma(actual+1)
    shape = 1/dispersion
    return (lgamma(shape)+lgamma(actual+1)-lgamma(shape+actual)
            +shape*log1p(rate/shape)+actual*log1p(shape/rate))


def select(train, tune):
    def offset(r):
        return log(r.base/(1-r.base))

    def blend(r, p, weight):
        return r.base+weight*(p-r.base)

    weights = (0., .25, .5, .75, 1.)
    fit = _fit_logistic([r.inputs for r in train], [r.actual for r in train],
                        offsets=[offset(r) for r in train], regularization=.5)

    def logistic(r):
        return _raw({"inputs": r.inputs}, fit, intercept_offset=offset(r))

    dw = {w: min(DISPERSIONS, key=lambda d: mean(count_loss(r.count, r.rates[w], d) for r in train))
          for w in FORM_WINDOWS}
    predictors = {"league": lambda r: r.base}
    config = {}
    for name, dispersions in (("poisson", dict.fromkeys(FORM_WINDOWS, 0.)), ("negative_binomial", dw)):
        window, weight = min(((w, z) for w in FORM_WINDOWS for z in weights),
                             key=lambda x: mean((blend(r, negative_binomial(r.rates[x[0]], dispersions[x[0]]),
                                                       x[1])-r.actual)**2 for r in tune))
        dispersion = dispersions[window]
        config[name] = dict(window=window, weight=weight, dispersion=dispersion)
        predictors[name] = lambda r, w=window, z=weight, d=dispersion: blend(r, negative_binomial(r.rates[w], d), z)
    weight = min(weights, key=lambda z: mean((blend(r, logistic(r), z)-r.actual)**2 for r in tune))
    config["logistic"] = {"weight": weight}
    predictors["logistic"] = lambda r: blend(r, logistic(r), weight)
    return predictors, config


def score(rows, predictors, comparisons, *, league_gate=False):
    actual = [r.actual for r in rows]
    days = [str(r.day) for r in rows]
    results = {}
    for name, predictor in predictors.items():
        estimated = [predictor(r) for r in rows]
        changes = [(r.base-y)**2-(p-y)**2 for r, y, p in zip(rows, actual, estimated)]
        confidence = interval(days, changes, comparisons=comparisons)
        results[name] = dict(**metrics(estimated, actual), gain=mean(changes), ci95=confidence,
                             passes=bool(league_gate and name != "league" and confidence
                                         and len(rows) >= MIN_HOLDOUT and confidence[0] >= MIN_GAIN))
    return results


def run(matches, events, external_data=None, external_scores=None, *, footystats=None):
    games, coverage = load_wyscout(matches, events)
    rows = list(rows_for(games, WYSCOUT_FIRST_HALF_CORNERS))
    train = [r for r in rows if r.day < TUNE_START-timedelta(days=1)]
    tune = [r for r in rows if TUNE_START <= r.day < FINAL_START-timedelta(days=1)]
    final = [r for r in rows if r.day >= FINAL_START]
    predictors, config = select(train, tune)
    leagues = sorted({r.league for r in final})
    comparisons = 3*(len(leagues)+1+int(external_data is not None)+int(footystats is not None))
    report = dict(train=len(train), tune=len(tune), final=len(final), comparisons=comparisons,
                  parameters=config, coverage=coverage,
                  pooled=score(final, predictors, comparisons),
                  leagues={league: score([r for r in final if r.league == league], predictors, comparisons,
                                         league_gate=True) for league in leagues})
    if external_data is not None:
        games, verified = load_impect(external_data, external_scores, extras_from=impect_first_half)
        final_external = [r for r in rows_for(games, 0) if r.day >= EXTERNAL_START]
        report["external"] = dict(coverage=verified,
                                  models=score(final_external, predictors, comparisons, league_gate=True))
    if footystats is not None:
        games, verified = load_footystats(footystats)
        final_demo = [r for r in rows_for(games, 0) if r.day >= date(2025, 1, 1)]
        report["footystats"] = dict(coverage=verified,
                                   models=score(final_demo, predictors, comparisons, league_gate=True))
    return report


if __name__ == "__main__":
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("matches", type=Path)
    parser.add_argument("events", type=Path)
    parser.add_argument("--impect", type=Path)
    parser.add_argument("--impect-scores", type=Path)
    parser.add_argument("--footystats", type=Path, help="local 2024/25 demo response")
    args = parser.parse_args()
    if (args.impect is None) != (args.impect_scores is None):
        parser.error("--impect and --impect-scores must be used together")
    print(json.dumps(run(args.matches, args.events, args.impect, args.impect_scores, footystats=args.footystats),
                     ensure_ascii=False, indent=2))
