"""Validate a local IMPECT event/KPI pair and build full- and half-match xG/xGA."""
import argparse
from collections import defaultdict
import json
from math import isfinite
from pathlib import Path

SHOT_XG = 82
REGULAR_PERIODS = {1, 2}


def aggregate(events, kpis):
    shots = {}
    squads = set()
    periods = set()
    for event in events:
        period = event["periodId"]
        if period not in REGULAR_PERIODS:
            continue
        periods.add(period)
        if type(event.get("squadId")) is int and event["squadId"] > 0:
            squads.add(event["squadId"])
        if event["actionType"] == "SHOT":
            if event["id"] in shots or type(event.get("squadId")) is not int or event["squadId"] <= 0:
                raise ValueError("Duplicate or unassigned shot")
            shots[event["id"]] = event
    if periods != REGULAR_PERIODS:
        raise ValueError("Incomplete regular-time events")
    if len(squads) != 2:
        raise ValueError("Expected exactly two squads in the match")
    values = {}
    total = defaultdict(float)
    for kpi in kpis:
        if kpi["kpiId"] != SHOT_XG:
            continue
        event_id, value = kpi["eventId"], kpi["value"]
        if event_id in values or type(value) not in (int, float) or not isfinite(value) or not 0 <= value <= 1:
            raise ValueError("Duplicate or invalid shot xG")
        values[event_id] = value
    if values.keys() != shots.keys():
        raise ValueError("Shot events and xG KPI do not match exactly")
    for event_id, event in shots.items():
        total[event["squadId"], event["periodId"]] += values[event_id]

    home, away = sorted(squads)
    teams = {}
    for team, other in ((home, away), (away, home)):
        teams[team] = dict(xg=total[team, 1]+total[team, 2], xga=total[other, 1]+total[other, 2],
                           xg_1h=total[team, 1], xga_1h=total[other, 1])
    return dict(shot_count=len(shots), first_half_shot_count=sum(e["periodId"] == 1 for e in shots.values()),
                squads=teams)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("events", type=Path)
    parser.add_argument("kpis", type=Path)
    args = parser.parse_args()
    print(json.dumps(aggregate(json.loads(args.events.read_text()), json.loads(args.kpis.read_text())), indent=2))
