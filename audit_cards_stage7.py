"""Historical yellow-only cards research, with current source and quote diagnostics."""
from argparse import ArgumentParser
from collections import Counter, defaultdict, deque
from dataclasses import dataclass
from datetime import date, timedelta
from itertools import groupby
from pathlib import Path
from statistics import mean
import csv
import json

from audit_btts_leagues import interval
from audit_corners_stage6 import FAMILIES, FINAL, TUNE, load_wyscout, predict, select
from btts import FORM_WINDOWS
from btts_v31 import metrics
from bot import prob
from calibration import validate_walk_forward
from cards import pair
from corners import unique_result_rows

THRESHOLD = 4
MARKET = "ЖК ТБ 3.5"
# Exact, manually verified assignments published by the Premier League.
APPOINTMENTS = {
    fixture: (date.fromisoformat(stamp), referee)
    for stamp, matches in (
        ("2018-02-20", {2499989:388333,2499990:385911,2499991:385909,2499992:379443,
                        2499993:385704,2499994:384965,2499995:385912,2499996:384888,
                        2499997:378952,2499998:381851}),
        ("2018-04-24", {2500069:388333,2500070:385909,2500071:381852,2500072:385911,
                        2500073:385704,2500074:385718,2500075:378952,2500076:381851,
                        2500077:384965,2500078:385915}),
    ) for fixture, referee in matches.items()
}
# Predeclared EPL examples, not a universal derby classifier.
DERBIES = {(1609,1624), (1612,1623), (1611,1625)}


@dataclass(frozen=True)
class Fixture:
    game: object
    id: int
    referee: int | None
    players: tuple
    score: tuple


def cards_fixture(game, metadata, events, scores):
    stats = defaultdict(Counter)
    for event in events:
        if event["matchPeriod"] not in {"1H","2H"} or event["teamId"] not in game.teams:
            continue
        team = stats[event["teamId"]]
        if event["eventName"] == "Duel":
            team["duels"] += 1
        if event["eventName"] == "Foul":
            team["fouls"] += 1
            tags = {tag["id"] for tag in event["tags"]}
            team["yellow"] += bool(tags & {1702,1703})
            team["red"] += bool(tags & {1701,1703})
    officials = [entry["refereeId"] for entry in metadata["referees"] if entry["role"]=="referee"]
    fields = ("yellow","fouls","duels","red")
    return Fixture(game,metadata["wyId"],officials[0] if len(officials)==1 else None,
                   tuple(tuple(stats[club][field] for field in fields) for club in game.teams),
                   tuple(pair[0] for pair in scores))


def stakes(table, teams):
    """Late-season proximity to top four or bottom three, historical proxy."""
    if not all(table[t][1]>=30 for t in teams) or len(table)<18:
        return False
    points = sorted((p for p, _ in table.values()),reverse=True)
    return any(all(abs(table[t][0]-boundary)<=3 for t in teams)
               for boundary in (points[3], points[-3]))


def rows_for(fixtures, appointments):
    history, leagues, refs = defaultdict(list), defaultdict(list), defaultdict(list)
    standings = defaultdict(lambda: defaultdict(lambda:[0,0]))
    pending = deque()
    for day, batch in groupby(sorted(fixtures,key=lambda item:item.game.day),key=lambda item:item.game.day):
        while pending and pending[0].game.day < day-timedelta(days=1):
            past = pending.popleft()
            league = past.game.league
            earlier = leagues[league]
            if past.referee is not None and len(earlier)>=30:
                known = [sum(s[0] for s in r.players) for r in earlier
                         if r.game.day < past.game.day-timedelta(days=1)]
                if len(known)>=30:
                    officials = refs[league,past.referee]
                    officials.append((sum(s[0] for s in past.players),mean(known)))
            earlier.append(past)
            for side, team in enumerate(past.game.teams):
                own,opp = past.players[side],past.players[1-side]
                history[league,team].append((side,*own[:3],opp[0]))
                entry = standings[league][team]
                entry[0] += (3*(past.score[side]>past.score[1-side])
                             + (past.score[side]==past.score[1-side]))
                entry[1] += 1
        for fixture in batch:
            pending.append(fixture)
            league = fixture.game.league
            clubs = fixture.game.teams
            matches = leagues[league]
            teams = [history[league,club] for club in clubs]
            if min(map(len,teams))<6 or len(matches)<30:
                continue
            norms = tuple(mean(m.players[i][0] for m in matches) for i in (0,1))
            foul_norm = mean(sum(s[1] for s in m.players) for m in matches)
            duel_norm = mean(sum(s[2] for s in m.players) for m in matches)
            base = (1+sum(sum(s[0] for s in m.players)>=THRESHOLD for m in matches))/(2+len(matches))
            rates, frequencies, summaries = {},{},{}
            v33 = sum(norms)/2
            old_foul_ratio = (sum(mean(r[2] for r in team[-20:]) for team in teams)/foul_norm
                              if foul_norm else 1.)
            old_foul_factor = .8+.2*max(.8,min(1.2,old_foul_ratio))
            for window in FORM_WINDOWS:
                form = []
                parts = []
                for side, records in enumerate(teams):
                    overall = records[-window:]
                    venue = [r for r in records if r[0]==side][-window:]
                    def summarize(rows):
                        return (len(rows), float(mean(r[1] for r in rows)) if rows else norms[side],
                                mean(r[4] for r in rows) if rows else norms[1-side],
                                mean(r[2] for r in rows) if rows else foul_norm/2,
                                mean(r[3] for r in rows) if rows else duel_norm/2,
                                (sum(r[1]+r[4]>=THRESHOLD for r in rows)+6*base)/(len(rows)+6))
                    parts.extend((summarize(overall),summarize(venue)))
                    form.append(tuple((parts[-2][j]+2*parts[-1][j])/3 for j in range(1,6)))
                    if window == 20:
                        vf = (sum(r[1] for r in venue[-10:])+5*mean(r[1] for r in overall))/(len(venue[-10:])+5)
                        v33 += vf*old_foul_factor/2
                # Opponent propensity to draw cards is its past opponents' card rate.
                # Fouls and duel tags are bounded proxies, no target-match values are used.
                ratio_f = sum(x[2] for x in form)/foul_norm if foul_norm else 1.
                ratio_d = sum(x[3] for x in form)/duel_norm if duel_norm else 1.
                scale = (.8+.2*max(.8,min(1.2,ratio_f)))*(.9+.1*max(.8,min(1.2,ratio_d)))
                rates[window] = tuple(max(.1,.25*norms[i]+.75*scale*(.7*form[i][0]+.3*form[1-i][1]))
                                      for i in (0,1))
                frequencies[window] = mean(x[4] for x in form)
                summaries[window] = parts
            published, assigned = appointments.get(fixture.id,(day,None))
            past = refs[league,assigned] if published < day and assigned is not None else []
            yellow = tuple(s[0] for s in fixture.players)
            yield dict(day=day,league=league,pair=yellow,actual=int(sum(yellow)>=THRESHOLD),
                       baseline=base,reference=.75*prob(v33,THRESHOLD)+.25*base,
                       rates=rates,frequencies=frequencies,summaries=summaries,
                       referee_effect=max(-1.,min(1.,sum(a-b for a,b in past)/(len(past)+12))) if past else None,
                       referee_mean=mean(a for a,_ in past) if past else None,
                       derby=tuple(sorted(clubs)) in DERBIES if league=="England" else None,
                       stakes=stakes(standings[league],clubs))


def analyze(fixtures):
    rows = list(rows_for(fixtures,APPOINTMENTS))
    train = [r for r in rows if r["day"]<TUNE-timedelta(days=1)]
    tune = [r for r in rows if TUNE<=r["day"]<FINAL-timedelta(days=1)]
    replay = [r for r in rows if r["day"]>=FINAL]
    params = select(train,tune,THRESHOLD)
    def combined(row, variant):
        name,w = variant
        return w*predict(row,name,params[name],THRESHOLD)+(1-w)*predict(
            row,"empirical",params["empirical"],THRESHOLD)
    mix = min(((name,w) for name in FAMILIES if name!="empirical" for w in (.25,.5,.75)),
              key=lambda c:mean((combined(r,c)-r["actual"])**2 for r in tune))
    calibrator, _, calibration = validate_walk_forward(
        [(str(r["day"]),r["reference"],r["baseline"],r["actual"]) for r in train+tune])
    groups = {"pooled":replay}
    groups.update({k:[r for r in replay if r["league"]==k] for k in sorted({r["league"] for r in replay})})
    table = {}
    for league, sample in groups.items():
        y = [r["actual"] for r in sample]
        ref = [calibrator(r["reference"]) for r in sample]
        predictions = {"reference":ref,"league":[r["baseline"] for r in sample]}
        predictions.update({name:[predict(r,name,c,THRESHOLD) for r in sample] for name,c in params.items()})
        predictions["combined"] = [combined(r,mix) for r in sample]
        table[league] = {}
        for name, p in predictions.items():
            gain = [(a-z)**2-(b-z)**2 for a,b,z in zip(ref,p,y)]
            table[league][name] = dict(**metrics(p,y),gain=mean(gain),
                                     ci95=interval([str(r["day"]) for r in sample],gain,comparisons=36))
    impacts = {}
    for feature in ("derby","stakes"):
        impacts[feature] = {}
        for value in (False,True):
            group = [r for r in replay if r[feature] is value]
            impacts[feature][str(value)] = {"n":len(group),"hits":sum(r["actual"] for r in group)}
    refs = [r for r in replay if r["referee_effect"] is not None]
    if refs:
        y = [r["actual"] for r in refs]
        rate = [sum(r["rates"][params["poisson"][0]]) for r in refs]
        p = [prob(x,THRESHOLD) for x in rate]
        adjusted = [prob(max(.1,x+r["referee_effect"]),THRESHOLD) for x,r in zip(rate,refs)]
        impacts["referee"] = dict(n=len(refs),dates=len({r["day"] for r in refs}),
                                  prior_range=[min(r["referee_mean"] for r in refs),max(r["referee_mean"] for r in refs)],
                                  without=metrics(p,y),with_referee=metrics(adjusted,y))
    return dict(n=[len(train),len(tune),len(replay)],params=params,mix=mix,
                reference_calibrated=calibration["calibration_enabled"],scores=table,context=impacts,
                form={w:[[mean(r["summaries"][w][i][j] for r in replay) for j in range(6)]
                         for i in range(4)] for w in FORM_WINDOWS})


def csv_coverage(folder):
    output = {}
    for path in sorted(folder.glob("*.csv")):
        with path.open(encoding="utf-8-sig") as source:
            rows = list(csv.DictReader(source))
        stats = Counter(rows=len(rows))
        stats["latest_yellow"] = ""
        for row in unique_result_rows(rows):
            if pair(row,"yellow") is None:
                continue
            stats["yellow"] += 1
            stats["red"] += pair(row,"red") is not None
            stats["fouls"] += pair(row,"fouls") is not None
            stats["latest_yellow"] = max(stats["latest_yellow"],row["date"])
        output[path.stem] = stats
    return output


def archived_lines(paths):
    stats = Counter(market_rows=0, stored_quotes=0, diagnostic_card_checks=0)
    for path in paths:
        data = json.loads(path.read_text())
        if isinstance(data.get("rejected"),list):
            stats["diagnostic_card_checks"] += sum(r.get("market")==MARKET for r in data["rejected"])
        rows = data["rows"] if isinstance(data,dict) and isinstance(data.get("rows"),list) else data.values()
        for row in rows:
            if not isinstance(row,dict) or row.get("market") != MARKET:
                continue
            stats["market_rows"] += 1
            stats["stored_quotes"] += bool(row.get("bookmaker_quote") or row.get("priced_forecast"))
    return stats


if __name__ == "__main__":
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("matches",type=Path)
    parser.add_argument("events",type=Path)
    parser.add_argument("--csv",type=Path)
    parser.add_argument("--archive",type=Path,nargs="*",default=[])
    args = parser.parse_args()
    games,coverage = load_wyscout(args.matches,args.events,fixture_builder=cards_fixture)
    result = analyze(games)
    result.update(wyscout=coverage, current_csv=csv_coverage(args.csv) if args.csv else {},
                  archived_lines=archived_lines(args.archive))
    print(json.dumps(result,indent=2))
