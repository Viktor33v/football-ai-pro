"""Bounded checks using the documented SportsEvents24 open-beta API."""
from collections import defaultdict
from datetime import timedelta, timezone
from http.client import HTTPException
import json
from time import monotonic, sleep
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import urlopen

SOURCE = "SportsEvents24"
TOURNAMENTS = {"ELC": 190200, "SA": 131682, "FL1": 100}


def fetch(tournament, day, limit, cursor=None):
    params = {"tournament_id": tournament, "from": day, "to": day + timedelta(days=1), "limit": limit}
    if cursor:
        params["cursor"] = cursor
    query = urlencode(params)
    with urlopen(f"https://sportsevents24.com/api/v1/events?{query}", timeout=8) as response:
        return json.load(response)


def verify_public(fixtures, reader=fetch):
    from schedule import (distinct_events, kickoff_utc, name_keys, ordered_teams_match,
                          primary_team_names, same_kickoff_minute)

    batches = defaultdict(list)
    for match, kickoff in fixtures:
        code = match["competition"]["code"]
        if code in TOURNAMENTS:
            batches[TOURNAMENTS[code], kickoff.astimezone(timezone.utc).date()].append((match, kickoff))
    result = {}
    last_call = None
    remaining = 4
    exhausted = False

    def page(tournament, day, cursor=None):
        nonlocal last_call, remaining, exhausted
        if not remaining or exhausted:
            return None
        if reader is fetch and last_call is not None:
            sleep(max(0, 6.1 - (monotonic() - last_call)))
        last_call = monotonic()
        remaining -= 1
        try:
            payload = reader(tournament, day, 10, cursor) if cursor else reader(tournament, day, 10)
        except HTTPError as error:
            exhausted = error.code == 429
            return None
        except (OSError, HTTPException, TypeError, ValueError):
            return None
        if not isinstance(payload, dict) or not isinstance(payload.get("data"), list):
            return None
        return payload

    for (tournament, day), games in sorted(batches.items(), key=lambda item: (-len(item[1]), item[0][1])):
        if not remaining or exhausted:
            break
        payload = page(tournament, day)
        if payload is None:
            continue
        events = payload["data"]
        if cursor := payload.get("nextCursor"):
            # A second page shares the same four-request / forty-record budget.
            # A partial or repeated cursor cannot certify a match.
            if not isinstance(cursor, str):
                continue
            tail = page(tournament, day, cursor)
            if tail is None or tail.get("nextCursor"):
                continue
            events = [*events, *tail["data"]]
        for match, kickoff in games:
            code = match["competition"]["code"]
            names = tuple(primary_team_names(match, side) for side in ("home", "away"))
            found = []
            for event in events:
                if (not isinstance(event, dict) or event.get("tournamentId") != tournament
                        or event.get("sportId") != 1):
                    continue
                options = tuple(name_keys(code, event.get(f"team{side}")) for side in ("Home", "Away"))
                if not ordered_teams_match(names, options):
                    continue
                when = kickoff_utc(event.get("startsAt"))
                category = str(event.get("category") or "").strip().casefold()
                inactive = bool(event.get("result")) or category in {
                    "result", "finished", "cancelled", "postponed", "canceled", "live",
                    "abandoned", "suspended", "delayed", "interrupted",
                }
                found.append((event.get("id"), (tuple(map(frozenset, options)), when, category, inactive),
                              (when, category, inactive)))
            found = list(distinct_events(found))
            if len(found) > 1:
                status = "ambiguous"
            elif not found:
                continue
            else:
                when, category, inactive = found[0]
                if inactive:
                    status = "inactive"
                elif category != "upcoming" or when is None:
                    continue
                else:
                    status = "verified" if same_kickoff_minute(kickoff, when) else "time_mismatch"
            result[match["id"]] = {"status": status, "source": SOURCE}
    return result
