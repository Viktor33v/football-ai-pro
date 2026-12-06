"""Optional free SoccersAPI schedule and regulation-time statistics."""
from collections import defaultdict
from datetime import datetime, timezone
import json
import os
from urllib.parse import urlencode
from urllib.request import Request
from urllib.error import HTTPError

from bookmaker import NoRedirect, same_kickoff_minute
from urllib.request import build_opener

SOURCE = "SoccersAPI"


class FreeSoccer:
    def __init__(self):
        self.key = os.environ.get("SOCCERSAPI_FREE_KEY", "").strip()
        try:
            self.leagues = json.loads(os.environ.get("SOCCERSAPI_LEAGUES", "{}"))
        except ValueError:
            self.leagues = {}
        if not (isinstance(self.leagues, dict) and len(self.leagues) <= 3
                and all(type(value) is int and value > 0 for value in self.leagues.values())
                and len(set(self.leagues.values())) == len(self.leagues)):
            self.leagues = {}
        self.cache = {}
        self.remaining = 9

    def read(self, endpoint, **params):
        if not self.key or not self.remaining:
            return []
        self.remaining -= 1
        req = Request(f"https://api.soccersapi.com/v2.2/{endpoint}/?{urlencode(params)}")
        req.add_unredirected_header("Authorization", f"Bearer {self.key}")
        try:
            with build_opener(NoRedirect()).open(req, timeout=8) as response:
                body = json.load(response)
        except HTTPError as error:
            if error.code in (401, 403, 429):
                self.remaining = 0
            return []
        except (OSError, ValueError):
            return []
        if not isinstance(body, dict) or (body.get("meta") or {}).get("pages") != 1:
            return []
        return body["data"] if isinstance(body.get("data"), list) else []

    def matches(self, league, kickoff, home, away, *, schedule_names=None):
        from schedule import league_team_key, name_keys, ordered_teams_match

        league_id = self.leagues.get(league)
        if not league_id or not self.key:
            return []
        day = kickoff.astimezone(timezone.utc).date()
        query = (league_id, day)
        if query not in self.cache:
            self.cache[query] = self.read("fixtures", t="schedule", d=day, league_id=league_id, utc=0)
        names = [league_team_key(league, team) for team in (home, away)]
        if not all(names):
            return []
        found = []
        for event in self.cache[query]:
            try:
                if int(event["league"]["id"]) != league_id:
                    continue
                provider_names = [event["teams"][side]["name"] for side in ("home", "away")]
                if schedule_names is not None:
                    if not ordered_teams_match(schedule_names, tuple(name_keys(league, n) for n in provider_names)):
                        continue
                elif [league_team_key(league, n) for n in provider_names] != names:
                    continue
                unix = event["time"]["timestamp"]
                if type(unix) is not int:
                    continue
                time = datetime.fromtimestamp(unix, timezone.utc)
            except (KeyError, TypeError, ValueError, OverflowError, OSError):
                continue
            found.append((event, time))
        return found

    def verify(self, fixtures):
        from schedule import distinct_events, primary_team_names

        result = {}
        for match, kickoff in fixtures:
            code = match["competition"]["code"]
            if code not in self.leagues:
                continue
            options = tuple(primary_team_names(match, side) for side in ("home", "away"))
            found = self.matches(code, kickoff, match["homeTeam"]["name"], match["awayTeam"]["name"],
                                 schedule_names=options)
            found = list(distinct_events(
                (event.get("id"), (event["teams"]["home"]["name"], event["teams"]["away"]["name"],
                                   when, event.get("status_name")), (event, when))
                for event, when in found
            ))
            if len(found) > 1:
                status = "ambiguous"
            elif not found:
                continue
            else:
                event, when = found[0]
                name = str(event.get("status_name", "")).strip().casefold()
                if name in {"finished", "postponed", "cancelled", "canceled", "abandoned", "in play",
                            "half time", "1st half", "2nd half", "suspended", "interrupted", "delayed"}:
                    status = "inactive"
                elif not same_kickoff_minute(when, kickoff):
                    status = "time_mismatch"
                elif name in {"not started", "scheduled", "notstarted", "not start"}:
                    status = "verified"
                else:
                    continue
            result[match["id"]] = {"status": status, "source": SOURCE}
        return result

    def match_stats(self, row, kickoff, primary_score):
        league = row.get("competition")
        found = self.matches(league, kickoff, row["home"], row["away"])
        if len(found) != 1:
            return {}
        event, when = found[0]
        if not same_kickoff_minute(when, kickoff) or str(event.get("status_name", "")).casefold() != "finished":
            return {}
        scores = event.get("scores") or {}
        if (scores.get("ft_score") != f"{primary_score[0]}-{primary_score[1]}"
                or scores.get("et_score") not in (None, "-", "")
                or scores.get("ps_score") not in (None, "-", "")):
            return {}
        fixture_id = event.get("id")
        try:
            teams = [int(event["teams"][side]["id"]) for side in ("home", "away")]
        except (KeyError, TypeError, ValueError):
            return {}
        if type(fixture_id) is not int or len(set(teams)) != 2:
            return {}
        query = ("stats", fixture_id)
        if query not in self.cache:
            self.cache[query] = self.read("stats", t="match", id=fixture_id)
        rows = self.cache[query]
        if len(rows) != 2 or not all(isinstance(stats, dict) for stats in rows):
            return {}
        by_team = {stats.get("team_id"): stats for stats in rows}
        if not all(team in by_team for team in teams):
            return {}
        values = {}
        for field in ("corners", "yellowcards"):
            pair = tuple(by_team[team].get(field) for team in teams)
            if not all(type(count) is int and count >= 0 for count in pair):
                continue
            if field == "yellowcards" and any(by_team[team].get("yellowredcards") != 0 for team in teams):
                continue
            values[field] = pair
        return values
