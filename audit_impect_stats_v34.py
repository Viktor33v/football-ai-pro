"""Join licensed local IMPECT xG to independently recorded Bundesliga scores."""
import argparse
from collections import Counter
from datetime import date, datetime
import json
from pathlib import Path

from audit_stats_v34 import Game, compare
from audit_xg_v34 import aggregate

ALIASES = {"RasenBallsport Leipzig": "RB Leipzig", "VfL Bochum": "VfL Bochum 1848"}


def load_impect(data, score_path, *, extras_from=None):
    squads = {r["id"]: ALIASES.get(r["name"], r["name"])
              for r in json.loads((data/"squads/squads_743.json").read_text())}
    scored = {}
    for match in json.loads(score_path.read_text())["matches"]:
        key = match["date"], match["team1"], match["team2"]
        if key in scored:
            raise ValueError("duplicate results fixture")
        scored[key] = match["score"]
    games = []
    summary = Counter()
    verified_ids = set()
    for fixture in json.loads((data/"matches/matches_743.json").read_text()):
        summary["fixtures"] += 1
        match_id = fixture["id"]
        if match_id in verified_ids:
            raise ValueError("duplicate provider fixture")
        verified_ids.add(match_id)
        teams = fixture["homeSquadId"], fixture["awaySquadId"]
        day = date.fromisoformat(fixture["scheduledDate"][:10])
        score = scored.get((str(day), *(squads[t] for t in teams)))
        if not isinstance(score, dict) or not all(score.get(period) for period in ("ft", "ht")):
            summary["unmatched_scores"] += 1
            continue
        if not fixture["available"]:
            summary["unavailable"] += 1
            continue
        try:
            events = json.loads((data/f"events/events_{match_id}.json").read_text())
            kpis = json.loads((data/f"events_kpis/events_kpis_{match_id}.json").read_text())
            xg = aggregate(events, kpis)
        except (OSError, ValueError):
            summary["incomplete_event_or_xg"] += 1
            continue
        if set(teams) != xg["squads"].keys():
            summary["team_conflict"] += 1
            continue
        goals = Counter()
        positions = {event["id"]: (event["squadId"], event["periodId"]) for event in events}
        goal_events = [k["eventId"] for k in kpis if k["kpiId"] == 28 and k["value"] == 1.]
        if any(event_id not in positions for event_id in goal_events):
            summary["unlinked_goal"] += 1
            continue
        for event_id in set(goal_events):
            goals[positions[event_id]] += 1
        observed = [(goals[team, 1]+goals[team, 2], goals[team, 1]) for team in teams]
        scores = tuple(zip(score["ft"], score["ht"]))
        if tuple(observed) != scores:
            summary["score_conflict"] += 1
            continue
        if extras_from is None:
            extras = tuple(tuple(xg["squads"][team][field] for field in ("xg", "xg_1h")) for team in teams)
        else:
            try:
                extras = extras_from(events, teams)
            except ValueError:
                summary["invalid_extra_events"] += 1
                continue
        summary["verified"] += 1
        summary["shots"] += xg["shot_count"]
        summary["shots_1h"] += xg["first_half_shot_count"]
        calculated = datetime.fromisoformat(fixture["lastCalculationDate"])
        if calculated.date() > day:
            summary["calculated_after_match_day"] += 1
        games.append(Game(day, "Bundesliga", teams, scores, extras))
    return games, summary


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("impect_data", type=Path)
    parser.add_argument("openfootball_scores", type=Path)
    args = parser.parse_args()
    records, coverage = load_impect(args.impect_data, args.openfootball_scores)
    print(json.dumps(dict(coverage=coverage, **compare(records, date(2024, 1, 19), date(2024, 3, 1))), indent=2))
