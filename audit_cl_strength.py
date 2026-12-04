"""Exploratory Champions League Elo comparison on an archive, with no state writes."""
import argparse
from collections import Counter, defaultdict, deque
from datetime import date, timedelta
import json
from math import exp, log
from pathlib import Path

from audit_btts_leagues import interval
from btts import btts_probability
from btts_v31 import metrics
from smart import completed_score


def replay(archive, cutoff):
    days = defaultdict(list)
    domestic = {"PL", "PD", "BL1", "SA", "FL1", "DED", "PPL"}
    for match in archive.values():
        competition = match["competition"]["code"]
        score = completed_score(match)
        if score is not None and competition in domestic | {"CL"}:
            day = date.fromisoformat(match["utcDate"][:10])
            days[day].append((competition, match["homeTeam"]["id"], match["awayTeam"]["id"], *score[:2]))

    elo = defaultdict(lambda: 1500.)
    exposure = Counter()
    queue = deque()
    n = hg = ag = 0
    scores = []
    for day, games in sorted(days.items()):
        while queue and queue[0][0] < day-timedelta(days=1):
            _, prior = queue.popleft()
            deltas = Counter()
            for comp, home, away, h, a in prior:
                expected = 1/(1+10**((elo[away]-elo[home]-55)/400))
                change = 20*((1. if h>a else .5 if h==a else 0.)-expected)
                deltas[home] += change
                deltas[away] -= change
                exposure.update((home, away))
                if comp == "CL":
                    n, hg, ag = n+1, hg+h, ag+a
            for club, delta in deltas.items():
                elo[club] += delta
        for comp, home, away, h, a in games:
            if comp != "CL" or day < cutoff or n < 20 or min(exposure[home], exposure[away]) < 12:
                continue
            home_rate, away_rate = (hg+15)/(n+10), (ag+12)/(n+10)
            total = home_rate+away_rate
            # Fixed heuristic. Cross-league fixtures connect domestic Elo pools.
            log_ratio = log(home_rate/away_rate)+(elo[home]-elo[away])/400
            adjusted_home = total/(1+exp(-log_ratio))
            scores.append((str(day), int(min(h, a)>0), btts_probability((home_rate, away_rate)),
                           btts_probability((adjusted_home, total-adjusted_home))))
        queue.append((day, games))
    return scores


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path)
    parser.add_argument("--from-date", type=date.fromisoformat, required=True)
    args = parser.parse_args()
    rows = replay(json.loads(args.archive.read_text()), args.from_date)
    if not rows:
        print('{"matches":0}')
        return
    days, outcomes, base, challenger = zip(*rows)
    errors = [(b-y)**2-(p-y)**2 for y,b,p in zip(outcomes,base,challenger)]
    print(json.dumps(dict(matches=len(rows), baseline=metrics(base,outcomes),
                          elo=metrics(challenger,outcomes), ci95=interval(days,errors))))


if __name__ == "__main__":
    main()
