"""Compare football-data.org kickoffs with ESPN's public scoreboard."""
import gzip
import json
import re
import unicodedata
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from http.client import HTTPException
from urllib.request import urlopen
from zoneinfo import ZoneInfo
from zlib import error as ZlibError

from team_ru import display

ESPN_LEAGUES = {
    "PL": "eng.1", "ELC": "eng.2", "PD": "esp.1", "BL1": "ger.1",
    "SA": "ita.1", "FL1": "fra.1", "DED": "ned.1", "PPL": "por.1",
    "CL": "uefa.champions", "BSA": "bra.1", "CLI": "conmebol.libertadores",
    "WC": "fifa.world",
}


ACTIVE_PRIMARY = {"TIMED", "SCHEDULED"}
BLOCKED_VERIFICATION = {"inactive", "status_mismatch", "time_mismatch", "ambiguous"}
CSV_COMPETITIONS = {
    "ENG_1": "PL", "ENG_2": "ELC", "ESP_1": "PD", "GER_1": "BL1",
    "ITA_1": "SA", "FRA_1": "FL1", "NED_1": "DED", "POR_1": "PPL",
}


def schedule_key(competition, day, home, away):
    return competition, day, team_key(home), team_key(away)


def csv_schedule_key(row):
    prefix = "_".join(row.get("league", "").split("_")[:2])
    return schedule_key(CSV_COMPETITIONS.get(prefix), row["date"], row["home"], row["away"])


def team_key(name, translate=True):
    if not isinstance(name, str):
        return ""
    name = display(name) if translate else name
    name = unicodedata.normalize("NFKD", name.casefold())
    name = "".join(char for char in name if not unicodedata.combining(char))
    words = re.findall(r"[^\W_]+", name)
    return " ".join(word for word in words if word not in {"fc", "cf", "sc", "afc", "sv", "bc"})


def fetch(league, day):
    url = f"https://site.api.espn.com/apis/site/v2/sports/soccer/{league}/scoreboard?dates={day:%Y%m%d}"
    with urlopen(url, timeout=8) as response:
        payload = response.read()
    if payload.startswith(b"\x1f\x8b"):
        payload = gzip.decompress(payload)
    return json.loads(payload)["events"]


def verify(fixtures, reader=fetch):
    """Require a unique ordered team match and exact kickoff to the minute."""
    requests = defaultdict(list)
    results = {}
    for match, kickoff in fixtures:
        fixture_id = match["id"]
        league = ESPN_LEAGUES.get(match["competition"]["code"])
        results[fixture_id] = {"status": "unsupported"}
        if league and all(team_key((match.get(side + "Team") or {}).get("name"))
                          for side in ("home", "away")):
            # ESPN's date window uses US Eastern time.
            day = kickoff.astimezone(ZoneInfo("America/New_York")).date()
            requests[league, day].append((match, kickoff))
    def read(request):
        try:
            events = reader(*request)
            return events if isinstance(events, list) else None
        except (OSError, HTTPException, EOFError, ZlibError, ValueError, KeyError, TypeError):
            return None

    with ThreadPoolExecutor(max_workers=4) as pool:
        scoreboards = dict(zip(requests, pool.map(read, requests)))

    for request, matches in requests.items():
        events = scoreboards[request]
        if events is None:
            for match, _ in matches:
                results[match["id"]] = {"status": "unavailable"}
            continue
        for match, kickoff in matches:
            names = {side: {team_key(match[side + "Team"]["name"], translate) for translate in (True, False)}
                     for side in ("home", "away")}
            found = []
            for event in events:
                try:
                    competition, = event["competitions"]
                    teams = {item["homeAway"]: item["team"] for item in competition["competitors"]}
                    if not all(names[side] & {
                        team_key(value, translate) for field in ("displayName", "shortDisplayName", "name")
                        if isinstance(value := teams[side].get(field), str) for translate in (True, False)
                    } for side in names):
                        continue
                    time = datetime.fromisoformat(competition["date"].replace("Z", "+00:00"))
                    status = event["status"]["type"]
                    if not isinstance(status, dict):
                        status = {}
                    found.append((time, status))
                except (AttributeError, KeyError, TypeError, ValueError):
                    continue
            status = "not_found"
            if len(found) > 1:
                status = "ambiguous"
            elif found:
                time, event_status = found[0]
                if (event_status.get("completed") or event_status.get("state") in {"in", "post"}
                        or event_status.get("name") in {"STATUS_CANCELED", "STATUS_CANCELLED",
                                                       "STATUS_POSTPONED", "STATUS_ABANDONED"}):
                    status = "inactive"
                elif event_status.get("name") != "STATUS_SCHEDULED":
                    status = "status_mismatch"
                elif time.tzinfo is None or abs(time - kickoff) >= timedelta(minutes=1):
                    status = "time_mismatch"
                else:
                    status = "verified"
            results[match["id"]] = {"status": status, "source": "ESPN"}
    return results


def screen_fixtures(matches, now, verifier=verify):
    upcoming = []
    blocked = set()
    timestamps = {}
    for match in matches:
        try:
            kickoff = datetime.fromisoformat(match["utcDate"].replace("Z", "+00:00"))
        except (ValueError, KeyError, TypeError, AttributeError):
            continue
        if kickoff.tzinfo is None:
            continue
        code = (match.get("competition") or {}).get("code")
        home = (match.get("homeTeam") or {}).get("name")
        away = (match.get("awayTeam") or {}).get("name")
        if not isinstance(code, str) or type(match.get("id")) is not int:
            continue
        key = schedule_key(code, kickoff.date().isoformat(), home, away)
        if not all(key[2:]):
            # Cup fixtures can be scheduled before either participant is known.
            continue
        if match.get("status") not in ACTIVE_PRIMARY or kickoff <= now:
            blocked.add(key)
        else:
            upcoming.append(match)
            timestamps[match["id"]] = (kickoff, key)
    evidence = verifier((match, timestamps[match["id"]][0]) for match in upcoming)
    for match in upcoming:
        if evidence[match["id"]]["status"] in BLOCKED_VERIFICATION:
            blocked.add(timestamps[match["id"]][1])
    active = [match for match in upcoming if timestamps[match["id"]][1] not in blocked]
    return active, evidence, sorted(blocked)
