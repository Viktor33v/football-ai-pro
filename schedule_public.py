"""Bounded checks using the documented SportsEvents24 open-beta API."""
from collections import defaultdict
from datetime import timedelta, timezone
import json
from time import monotonic, sleep
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import urlopen

SOURCE = "SportsEvents24"
TOURNAMENTS = {"ELC": 190200, "SA": 131682, "FL1": 100}


def fetch(tournament, day, limit):
    query = urlencode({"tournament_id": tournament, "from": day, "to": day + timedelta(days=1), "limit": limit})
    with urlopen(f"https://sportsevents24.com/api/v1/events?{query}", timeout=8) as response:
        return json.load(response)


def verify_public(fixtures, reader=fetch):
    from bookmaker import same_kickoff_minute, timestamp
    from schedule import league_team_key, primary_team_names

    batches = defaultdict(list)
    for match, kickoff in fixtures:
        code = match["competition"]["code"]
        if code in TOURNAMENTS:
            batches[TOURNAMENTS[code], kickoff.astimezone(timezone.utc).date()].append((match, kickoff))
    result = {}
    last_call = None
    remaining = 40
    for (tournament, day), games in sorted(batches.items(), key=lambda item: (-len(item[1]), item[0][1]))[:5]:
        if remaining <= 0:
            break
        if reader is fetch and last_call is not None:
            sleep(max(0, 6.1 - (monotonic() - last_call)))
        last_call = monotonic()
        limit = min(10, remaining)
        remaining -= limit
        try:
            payload = reader(tournament, day, limit)
        except HTTPError as error:
            if error.code == 429:
                break
            continue
        except (OSError, ValueError):
            continue
        if not isinstance(payload, dict) or payload.get("nextCursor") or not isinstance(payload.get("data"), list):
            continue
        for match, kickoff in games:
            code = match["competition"]["code"]
            names = [primary_team_names(match, side) for side in ("home", "away")]
            found = [event for event in payload["data"] if isinstance(event, dict)
                     and event.get("tournamentId") == tournament
                     and event.get("sportId") == 1
                     and all(league_team_key(code, event.get(f"team{side}")) in options
                             for side, options in zip(("Home", "Away"), names))]
            if len(found) > 1:
                status = "ambiguous"
            elif not found:
                continue
            else:
                event = found[0]
                category = str(event.get("category", "")).casefold()
                if category in {"result", "finished", "cancelled", "postponed", "canceled", "live",
                                "abandoned", "suspended"} or event.get("result"):
                    status = "inactive"
                elif category != "upcoming" or not (when := timestamp(event.get("startsAt"))):
                    continue
                else:
                    status = "verified" if same_kickoff_minute(kickoff, when) else "time_mismatch"
            result[match["id"]] = {"status": status, "source": SOURCE}
    return result
