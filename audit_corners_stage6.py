"""Offline corner-count comparison. Each market uses its own eligible records."""
from argparse import ArgumentParser
from collections import Counter, defaultdict, deque
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from itertools import groupby
from math import exp, lgamma, log, log1p
from pathlib import Path
from statistics import mean
from zipfile import ZipFile
import csv
import json

from audit_btts_leagues import interval
from btts import FORM_WINDOWS
from btts_v31 import metrics
from bot import prob
from calibration import validate_walk_forward
from corners import counts, unique_result_rows

LEAGUES = ("England", "France", "Germany", "Italy", "Spain")
TUNE, FINAL = date(2017,12,1), date(2018,2,15)
SHAPES = (2, 4, 8, 16, 32, 64, None)
FAMILIES = ("poisson", "gamma_poisson", "negative_binomial", "empirical")


@dataclass(frozen=True)
class Match:
    day: date
    league: str
    teams: tuple
    full: tuple | None
    half: tuple | None


def verified_corners(events, ids, scores):
    corners = Counter()
    goals = Counter()
    periods = set()
    seen = set()
    for event in events:
        period = event["matchPeriod"]
        if period not in {"1H","2H"}:
            continue
        event_id = event["id"]
        if event_id in seen:
            raise ValueError("Duplicate event")
        seen.add(event_id)
        periods.add(period)
        team = event["teamId"]
        name = event["subEventName"]
        if name == "Corner":
            if team not in ids:
                raise ValueError("Unknown corner team")
            corners[team,period] += 1
        tags = {tag["id"] for tag in event["tags"]}
        if 102 in tags and team in ids:
            goals[ids[1-ids.index(team)],period] += 1
        elif 101 in tags and (event["eventName"] == "Shot" or name in {"Free kick shot","Penalty"}):
            goals[team,period] += 1
    if periods != {"1H","2H"}:
        raise ValueError("Incomplete event periods")
    if tuple((goals[t,"1H"]+goals[t,"2H"],goals[t,"1H"]) for t in ids) != scores:
        raise ValueError("Score mismatch")
    half = tuple(corners[t,"1H"] for t in ids)
    return tuple(half[i]+corners[t,"2H"] for i,t in enumerate(ids)), half


def load_wyscout(matches, events, *, fixture_builder=None):
    coverage = defaultdict(Counter)
    games = []
    with ZipFile(matches) as mf, ZipFile(events) as ef:
        for league in LEAGUES:
            grouped = defaultdict(list)
            with ef.open(f"events_{league}.json") as stream:
                for event in json.load(stream):
                    grouped[event["matchId"]].append(event)
            with mf.open(f"matches_{league}.json") as stream:
                for row in json.load(stream):
                    coverage[league]["fixtures"] += 1
                    match_events = grouped.pop(row["wyId"], [])
                    if row["status"] != "Played" or row["duration"] != "Regular":
                        continue
                    teams = {t["side"]:t for t in row["teamsData"].values()}
                    teams = [teams[side] for side in ("home","away")]
                    ids = tuple(t["teamId"] for t in teams)
                    scores = tuple((t["score"],t["scoreHT"]) for t in teams)
                    try:
                        full, half = verified_corners(match_events, ids, scores)
                    except ValueError as error:
                        coverage[league][str(error)] += 1
                        continue
                    coverage[league]["full"] += 1
                    coverage[league]["half"] += 1
                    game = Match(date.fromisoformat(row["dateutc"][:10]),league,ids,full,half)
                    games.append(fixture_builder(game, row, match_events, scores)
                                 if fixture_builder else game)
    return games, coverage


def open_matchday_coverage(folder):
    result = {}
    for path in sorted(folder.glob("*.csv")):
        stats = Counter()
        with path.open(encoding="utf-8-sig") as stream:
            rows = list(csv.DictReader(stream))
        stats["rows"] = len(rows)
        verified = unique_result_rows(rows)
        stats["duplicate_rows"] = len(rows)-len(verified)
        stats["half_columns"] = int(bool(rows) and
                                   {"home_corners_1h", "away_corners_1h"} <= rows[0].keys())
        for row in verified:
            value = counts(row)
            if value is None:
                continue
            stats["full"] += 1
            stats["half"] += value[2] is not None
            stats["since_2026_12_06_full"] += row["date"] >= "2026-12-06"
            stats["since_2026_12_06_half"] += row["date"] >= "2026-12-06" and value[2] is not None
        result[path.stem] = stats
    return result


def load_footystats(path):
    fixtures = json.loads(path.read_text())["data"]
    ids = Counter(row.get("id") for row in fixtures)
    coverage = Counter(fixtures=len(fixtures))
    games = []
    for row in fixtures:
        if row.get("season") != "2024/2025":
            raise ValueError("Expected historical 2024/25 public demo")
        teams = row.get("homeID"), row.get("awayID")
        fixture = row.get("id")
        if (row.get("status") != "complete" or type(fixture) is not int or ids[fixture] != 1
                or any(type(t) is not int or t <= 0 for t in teams) or teams[0] == teams[1]
                or type(row.get("date_unix")) is not int):
            continue
        full, half, second = (tuple(row.get(f"team_{side}_{field}") for side in ("a","b"))
                              for field in ("corners","fh_corners","2h_corners"))
        if any(type(x) is not int or x < 0 for x in full):
            continue
        coverage["full"] += 1
        if (all(type(x) is int and x >= 0 for x in half+second)
                and tuple(x+y for x,y in zip(half,second)) == full
                and type(row.get("corner_fh_count")) is int and sum(half)==row["corner_fh_count"]):
            coverage["half"] += 1
        else:
            half = None
        day = datetime.fromtimestamp(row["date_unix"],timezone.utc).date()
        games.append(Match(day,"Premier League",teams,full,half))
    return games, coverage


def rows_for(games, target, threshold):
    history, league = defaultdict(list), defaultdict(list)
    pending = deque()
    for day, batch in groupby(sorted(games,key=lambda m:m.day),key=lambda m:m.day):
        while pending and pending[0][0] < day-timedelta(days=1):
            _, match, pair = pending.popleft()
            league[match.league].append(pair)
            for i, team in enumerate(match.teams):
                history[match.league,team].append((i,pair[i],pair[1-i]))
        for match in batch:
            pair = getattr(match,target)
            if pair is None:
                continue  # No substitution of whole-match counts for a missing half.
            pending.append((day,match,pair))
            lg = league[match.league]
            teams = [history[match.league,t] for t in match.teams]
            if len(lg)<30 or min(map(len,teams))<6:
                continue
            seed = (sum(sum(x)>=threshold for x in lg)+1)/(len(lg)+2)
            norm = tuple(mean(p[i] for p in lg) for i in (0,1))
            rates, frequencies, summaries = {},{},{}
            for window in FORM_WINDOWS:
                parts = []
                blended = []
                for i, matches in enumerate(teams):
                    overall = matches[-window:]
                    venue = [row for row in matches if row[0]==i][-window:]
                    def summarize(rows):
                        n = len(rows)
                        return (n, (sum(x[1] for x in rows)+5*norm[i])/(n+5),
                                (sum(x[2] for x in rows)+5*norm[1-i])/(n+5),
                                (sum(x[1]+x[2]>=threshold for x in rows)+6*seed)/(n+6))
                    a,b = summarize(overall),summarize(venue)
                    parts.extend((a,b))
                    blended.append(tuple((a[j]+2*b[j])/3 for j in (1,2,3)))
                h,a = blended
                rates[window] = (max(.01,(h[0]+a[1])/2),max(.01,(a[0]+h[1])/2))
                frequencies[window] = (h[2]+a[2])/2
                summaries[window] = parts

            def reference_form(team,side,field):
                recent = team[-20:]
                venue = [r[field] for r in team if r[0] == side][-10:]
                return (sum(venue)+5*mean(r[field] for r in recent))/(len(venue)+5)

            lam = sum(reference_form(team,i,j) for i,team in enumerate(teams) for j in (1,2))/2
            reference = .75*prob(.5*lam+.5*sum(norm),threshold)+.25*seed
            yield dict(day=day,league=match.league,pair=pair,baseline=seed,reference=reference,rates=rates,
                       frequencies=frequencies,summaries=summaries,actual=int(sum(pair)>=threshold))


def count_mass(rate, shape, n):
    if shape is None:
        return exp(n*log(rate)-rate-lgamma(n+1))
    return exp(lgamma(n+shape)-lgamma(shape)-lgamma(n+1)
               -shape*log1p(rate/shape)+n*log(rate/(rate+shape)))


def total_mass(rates, shape, family, count):
    if family == "negative_binomial" and shape is not None:
        return sum(count_mass(rates[0],shape,h)*count_mass(rates[1],shape,count-h)
                   for h in range(count+1))
    return count_mass(sum(rates),shape,count)


def predict(row, family, configuration, threshold):
    window, shape, weight = configuration
    if family == "empirical":
        raw = row["frequencies"][window]
    else:
        raw = 1-sum(total_mass(row["rates"][window],shape,family,k) for k in range(threshold))
    base = row["baseline"]
    return base+weight*(raw-base)


def select(train,tune,threshold):
    result = {}
    for family in FAMILIES:
        options = []
        for window in FORM_WINDOWS:
            shape = None
            if family in {"gamma_poisson","negative_binomial"}:
                shape = min(SHAPES,key=lambda k: -sum(log(max(1e-15,total_mass(
                    r["rates"][window],k,family,sum(r["pair"])))) for r in train))
            for weight in (0.,.25,.5,.75,1.):
                options.append((window,shape,weight))
        result[family] = min(options,key=lambda c:mean(
            (predict(r,family,c,threshold)-r["actual"])**2 for r in tune))
    return result


def run(games, target, threshold):
    rows = list(rows_for(games,target,threshold))
    delay = timedelta(days=1)
    train = [r for r in rows if r["day"] < TUNE-delay]
    choice = [r for r in rows if TUNE<=r["day"]<FINAL-delay]
    hold = [r for r in rows if FINAL<=r["day"]]
    config = select(train,choice,threshold)
    calibrator, _, calibration = validate_walk_forward(
        [(str(r["day"]),r["reference"],r["baseline"],r["actual"]) for r in train+choice])
    groups = {"pooled":hold}
    groups.update({league:[r for r in hold if r["league"]==league] for league in LEAGUES})
    table = {}
    for name, sample in groups.items():
        y = [r["actual"] for r in sample]
        base = [r["baseline"] for r in sample]
        ref = [calibrator(r["reference"]) for r in sample] if target=="full" else base
        estimates = {"league":base}
        if target=="full":
            estimates["reference"] = ref
        for family in config:
            estimates[family] = [predict(r,family,config[family],threshold) for r in sample]
        table[name] = {}
        for key,p in estimates.items():
            gain = [(b-z)**2-(f-z)**2 for b,f,z in zip(ref,p,y)]
            table[name][key] = dict(**metrics(p,y), gain=mean(gain),
                                    ci95=interval([str(r["day"]) for r in sample],gain,
                                                  comparisons=60))
    summaries = {w:[[mean(r["summaries"][w][i][j] for r in hold) for j in range(4)]
                    for i in range(4)] for w in FORM_WINDOWS}
    return dict(n=[len(train),len(choice),len(hold)],config=config,summaries=summaries,
                reference_enabled=target=="full" and calibration["calibration_enabled"],results=table)


def external_replay(games,target,threshold,config):
    # The 2024/25 demo was already examined on the earlier corners branch.
    rows = [r for r in rows_for(games,target,threshold) if r["day"] >= date(2025,1,1)]
    y = [r["actual"] for r in rows]
    p = {"league": [r["baseline"] for r in rows]}
    if target == "full":
        p["reference_uncalibrated"] = [r["reference"] for r in rows]
    p.update({name:[predict(r,name,setting,threshold) for r in rows] for name,setting in config.items()})
    return {name:metrics(probabilities,y) for name,probabilities in p.items()} if rows else {}


if __name__ == "__main__":
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("matches",type=Path)
    parser.add_argument("events",type=Path)
    parser.add_argument("--open-matchday",type=Path)
    parser.add_argument("--footystats",type=Path)
    args = parser.parse_args()
    games, coverage = load_wyscout(args.matches,args.events)
    result = dict(wyscout=coverage,full=run(games,"full",9),half=run(games,"half",4),
                  open_matchday=open_matchday_coverage(args.open_matchday) if args.open_matchday else {})
    if args.footystats:
        demo, coverage = load_footystats(args.footystats)
        result["footystats"] = dict(coverage=coverage, **{
            target:external_replay(demo,target,k,result[target]["config"])
            for target,k in (("full",9),("half",4))})
    print(json.dumps(result,indent=2))
