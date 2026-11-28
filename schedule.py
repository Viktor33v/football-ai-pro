"""Compare football-data.org kickoffs with ESPN's public scoreboard."""
import gzip
import json
import re
import unicodedata
from collections import defaultdict
from datetime import datetime, timedelta
from urllib.request import urlopen
from zoneinfo import ZoneInfo

from team_ru import display

ESPN_LEAGUES = {
    "PL": "eng.1", "ELC": "eng.2", "PD": "esp.1", "BL1": "ger.1",
    "SA": "ita.1", "FL1": "fra.1", "DED": "ned.1", "PPL": "por.1",
    "CL": "uefa.champions", "BSA": "bra.1", "CLI": "conmebol.libertadores",
    "WC": "fifa.world",
}


def team_key(name, translate=True):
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
        if league:
            # ESPN's date window uses US Eastern time.
            day = kickoff.astimezone(ZoneInfo("America/New_York")).date()
            requests[league, day].append((match, kickoff))
    for (league, day), matches in sorted(requests.items()):
        try:
            events = reader(league, day)
        except (OSError, ValueError, KeyError, TypeError):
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
                    status = event["status"]["type"]["name"]
                    found.append((time, status))
                except (AttributeError, KeyError, TypeError, ValueError):
                    continue
            status = "not_found"
            if len(found) > 1:
                status = "ambiguous"
            elif found:
                time, event_status = found[0]
                if event_status != "STATUS_SCHEDULED":
                    status = "status_mismatch"
                elif time.tzinfo is None or abs(time - kickoff) >= timedelta(minutes=1):
                    status = "time_mismatch"
                else:
                    status = "verified"
            results[match["id"]] = {"status": status, "source": "ESPN"}
    return results
