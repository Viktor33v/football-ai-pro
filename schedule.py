"""Cross-check football-data.org kickoffs against independent sources."""
import gzip
import json
import os
import re
import unicodedata
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, time, timedelta, timezone
from http.client import HTTPException
from urllib.error import HTTPError
from urllib.request import Request, urlopen
from zoneinfo import ZoneInfo
from zlib import error as ZlibError
from time import monotonic, sleep

from team_ru import display

ESPN_LEAGUES = {
    "PL": "eng.1", "ELC": "eng.2", "PD": "esp.1", "BL1": "ger.1",
    "SA": "ita.1", "FL1": "fra.1", "DED": "ned.1", "PPL": "por.1",
    "CL": "uefa.champions", "BSA": "bra.1", "CLI": "conmebol.libertadores",
    "WC": "fifa.world",
}


BISHKEK = timezone(timedelta(hours=6), "Бишкек")


def bishkek_calendar_window(now):
    start = datetime.combine(now.astimezone(ZoneInfo("Asia/Bishkek")).date(),
                             time.min, ZoneInfo("Asia/Bishkek"))
    return start.astimezone(timezone.utc), (start + timedelta(days=7)).astimezone(timezone.utc)


def load_upcoming(now, reader):
    start, end = bishkek_calendar_window(now)
    last_utc_date = (end - timedelta(microseconds=1)).date()
    response = reader(f"matches?dateFrom={start.date()}&dateTo={last_utc_date}")["matches"]
    timed = []
    for match in response:
        try:
            kickoff = datetime.fromisoformat(match.get("utcDate"))
        except (ValueError, TypeError):
            continue
        if kickoff.tzinfo is not None:
            timed.append((match, kickoff))
    eligible = [match for match, kickoff in timed if start <= kickoff < end]
    return eligible, dict(window_start=start.isoformat(), window_end_exclusive=end.isoformat(),
                          api_rows=len(response), valid_kickoff=len(timed), in_local_window=len(eligible))


ACTIVE_PRIMARY = {"TIMED", "SCHEDULED"}
BLOCKED_VERIFICATION = {"inactive", "status_mismatch", "time_mismatch", "ambiguous"}
CSV_COMPETITIONS = {
    "ENG_1": "PL", "ENG_2": "ELC", "ESP_1": "PD", "GER_1": "BL1",
    "ITA_1": "SA", "FRA_1": "FL1", "NED_1": "DED", "POR_1": "PPL",
}


# Exact same-club names observed in football-data.org and the independent feeds.
# Scope aliases to the competition to avoid merging unrelated clubs.
CLUB_ALIASES = {
    "BSA": {
        "Coritiba FBC": "Coritiba", "CR Flamengo": "Flamengo", "EC Vitória": "Vitória",
        "Mirassol FC": "Mirassol", "CA Paranaense": "Athletico-PR",
        "SC Corinthians Paulista": "Corinthians", "Grêmio FBPA": "Grêmio",
        "CA Mineiro": "Atlético-MG", "Atlético Mineiro": "Atlético-MG",
        "CR Vasco da Gama": "Vasco da Gama", "SE Palmeiras": "Palmeiras",
        "Botafogo FR": "Botafogo", "Chapecoense AF": "Chapecoense",
        "EC Bahia": "Bahia", "Clube do Remo": "Remo", "Cruzeiro EC": "Cruzeiro",
        "SC Internacional": "Internacional",
    },
    "DED": {"NEC": "NEC Nijmegen", "FC Twente '65": "FC Twente",
            "FC Twente Enschede": "FC Twente", "Telstar 1963": "Telstar",
            "AZ Alkmaar": "AZ", "PSV Eindhoven": "PSV", "FC Zwolle": "PEC Zwolle"},
    "PL": {"Wolverhampton": "Wolverhampton Wanderers", "Wolves": "Wolverhampton Wanderers",
           "Brighton and Hove Albion": "Brighton & Hove Albion"},
    "BL1": {
        "1. FSV Mainz 05": "FSV Mainz 05",
        "1. FC Union Berlin": "Union Berlin",
        "Bayer 04 Leverkusen": "Bayer Leverkusen",
        "Bayern München": "Bayern Munich", "Bayern Munich": "Bayern Munich",
        "SC Paderborn 07": "Paderborn", "Paderborn": "Paderborn",
    },
    "FL1": {"Olympique Lyonnais": "Lyon"},
    "PD": {
        "Real Sociedad de Fútbol": "Real Sociedad", "RCD Espanyol de Barcelona": "Espanyol",
        "Club Atlético de Madrid": "Atlético Madrid", "Deportivo Alavés": "Alavés",
        "CA Osasuna": "Osasuna", "RC Celta de Vigo": "Celta Vigo",
    },
    "PPL": {
        "Sporting Clube de Portugal": "Sporting CP", "Sporting Lisbon": "Sporting CP", "Sport Lisboa e Benfica": "Benfica",
        "Casa Pia AC": "Casa Pia", "Sporting Clube de Braga": "Braga",
    },
    "SA": {
        "Como 1907": "Como", "US Lecce": "Lecce", "Cagliari Calcio": "Cagliari",
        "Bologna FC 1909": "Bologna", "ACF Fiorentina": "Fiorentina",
        "FC Internazionale Milano": "Inter Milan", "Internazionale": "Inter Milan", "Genoa CFC": "Genoa", "Hellas Verona FC": "Hellas Verona", "US Sassuolo Calcio": "Sassuolo",
    },
}


def same_kickoff_minute(first, second):
    return (first is not None and second is not None
            and first.astimezone(timezone.utc).replace(second=0, microsecond=0)
            == second.astimezone(timezone.utc).replace(second=0, microsecond=0))


def schedule_key(competition, day, home, away):
    return competition, day, league_team_key(competition, home), league_team_key(competition, away)


def csv_schedule_key(row):
    prefix = "_".join(row.get("league", "").split("_")[:2])
    return schedule_key(CSV_COMPETITIONS.get(prefix), row["date"], row["home"], row["away"])


def team_key(name, translate=True):
    if not isinstance(name, str):
        return ""
    name = display(name) if translate else name
    name = unicodedata.normalize("NFKD", name.casefold())
    name = "".join(char for char in name if not unicodedata.combining(char))
    # Collapse dotted forms of the same known club designators before tokenization.
    name = re.sub(r"(?<!\w)(?:a\.f\.c|f\.c|c\.f|s\.c|s\.v|b\.c)\.?(?!\w)",
                  lambda match: match[0].replace(".", ""), name)
    words = re.findall(r"[^\W_]+", name)
    return " ".join(word for word in words if word not in {"fc", "cf", "sc", "afc", "sv", "bc"})


NORMALIZED_ALIASES = {league: {team_key(name, False): team_key(canonical, False)
                              for name, canonical in names.items()}
                      for league, names in CLUB_ALIASES.items()}


def league_team_key(league, name, translate=True):
    original = team_key(name, False)
    return NORMALIZED_ALIASES.get(league, {}).get(original, team_key(name, translate))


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
            league = match["competition"]["code"]
            names = {side: {league_team_key(league, match[side + "Team"]["name"], translate)
                            for translate in (True, False)}
                     for side in ("home", "away")}
            found = []
            for event in events:
                try:
                    competition, = event["competitions"]
                    competitors = competition["competitors"]
                    teams = {item["homeAway"]: item["team"] for item in competitors}
                    if len(competitors) != 2 or teams.keys() != {"home", "away"}:
                        continue
                    if not all(names[side] & {
                        league_team_key(league, value, translate) for field in ("displayName", "shortDisplayName", "name")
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
                elif not same_kickoff_minute(time, kickoff):
                    status = "time_mismatch"
                else:
                    status = "verified"
            results[match["id"]] = {"status": status, "source": "ESPN"}
    return results


OPENLIGA_LEAGUES = {"BL1": "bl1", "BL2": "bl2", "PL": "pl", "DED": "ERE", "CL": "ucl", "WC": "wm26"}
ESPN_LEAGUES["BL2"] = "ger.2"


def fetch_openliga(league, season):
    url = f"https://api.openligadb.de/getmatchdata/{league}/{season}"
    request = Request(url, headers={
        "User-Agent": "FootballAIPro/34 (+https://github.com/Viktor33v/football-ai-pro/issues)"})
    with urlopen(request, timeout=8) as response:
        return json.load(response)


def primary_team_names(match, side):
    team = match[side + "Team"]
    code = match["competition"]["code"]
    return {league_team_key(code, team.get(field)) for field in ("name", "shortName")} - {""}


def verify_openliga(fixtures, reader=fetch_openliga):
    schedules = {}
    results = {}
    for match, kickoff in fixtures:
        league = OPENLIGA_LEAGUES.get(match["competition"]["code"])
        if not league:
            continue
        if league == "wm26" and kickoff.year != 2026:
            continue
        season = kickoff.year if league == "wm26" else kickoff.year - int(kickoff.month < 7)
        request = league, season
        if request not in schedules:
            try:
                payload = reader(*request)
                schedules[request] = payload if isinstance(payload, list) else []
            except (OSError, HTTPException, EOFError, ValueError, TypeError):
                schedules[request] = []
        code = match["competition"]["code"]
        teams = tuple(primary_team_names(match, side) for side in ("home", "away"))
        found = []
        for event in schedules[request]:
            try:
                if (event.get("leagueShortcut", league).casefold() != league.casefold()
                        or event.get("leagueSeason", season) != season):
                    continue
                names = tuple({league_team_key(code, event[f"team{i}"].get(field))
                               for field in ("teamName", "shortName")} for i in (1, 2))
                if not all(team & names[i] for i, team in enumerate(teams)):
                    continue
                time = datetime.fromisoformat(event["matchDateTimeUTC"].replace("Z", "+00:00"))
                if time.tzinfo is not None and abs(time - kickoff) <= timedelta(days=2):
                    found.append((time, event.get("matchIsFinished")))
            except (AttributeError, KeyError, TypeError, ValueError):
                continue
        if not found:
            continue
        status = "ambiguous"
        if len(found) == 1:
            time, finished = found[0]
            if finished is True:
                status = "inactive"
            elif not same_kickoff_minute(time, kickoff):
                status = "time_mismatch"
            elif finished is False:
                # False also covers fixtures awaiting a reschedule.
                status = "kickoff_only"
            else:
                continue
        results[match["id"]] = {"status": status, "source": "OpenLigaDB"}
    return results


SPORTSDB_LEAGUES = {
    "PL": "4328", "ELC": "4329", "PD": "4335", "BL1": "4331", "BL2": "4399",
    "SA": "4332", "FL1": "4334", "DED": "4337", "PPL": "4344",
    "BSA": "4351", "CL": "4480",
}


def fetch_sportsdb(day, league):
    url = f"https://www.thesportsdb.com/api/v1/json/123/eventsday.php?d={day}&s=Soccer&l={league}"
    with urlopen(url, timeout=8) as response:
        return json.load(response).get("events") or []


def verify_sportsdb(fixtures, reader=fetch_sportsdb):
    requests = defaultdict(list)
    for match, kickoff in fixtures:
        league = SPORTSDB_LEAGUES.get(match["competition"]["code"])
        if league:
            requests[kickoff.astimezone(timezone.utc).date(), league].append((match, kickoff))

    result = {}
    # The public key is shared. Serialize calls below its 30/min quota.
    last_request = None
    exhausted = False
    for request, matches in requests.items():
        events = None
        if not exhausted:
            if reader is fetch_sportsdb and last_request is not None:
                sleep(max(0, 2.1 - (monotonic() - last_request)))
            last_request = monotonic()
            try:
                events = reader(*request)
            except HTTPError as error:
                exhausted = error.code == 429
            except (OSError, HTTPException, ValueError, TypeError):
                pass
        if not isinstance(events, list):
            events = None
        for match, kickoff in matches:
            league = match["competition"]["code"]
            teams = [primary_team_names(match, side) for side in ("home", "away")]
            found = [event for event in events or [] if isinstance(event, dict)
                     and str(event.get("idLeague")) == request[1]
                     and all(league_team_key(league, event.get(field)) in names
                             for field, names in zip(("strHomeTeam", "strAwayTeam"), teams))]
            status = "unavailable" if events is None else "not_found"
            if len(found) > 1:
                status = "ambiguous"
            elif found:
                event = found[0]
                state = str(event.get("strStatus") or "").strip().casefold()
                if state in {"ft", "aet", "pen", "postponed", "cancelled", "canceled", "match finished",
                             "pst", "canc", "abd", "1h", "2h", "ht", "live", "abandoned",
                             "suspended", "interrupted", "awarded", "walkover"}:
                    status = "inactive"
                elif state in {"ns", "not started", "scheduled"}:
                    try:
                        # strTimestamp is the provider's UTC timestamp. Ignore date-only events.
                        raw = event["strTimestamp"]
                        if "T" not in raw:
                            raise ValueError("missing time")
                        when = datetime.fromisoformat(raw.replace("Z", "+00:00"))
                        if when.tzinfo is None:
                            when = when.replace(tzinfo=timezone.utc)
                        status = "verified" if same_kickoff_minute(when, kickoff) else "time_mismatch"
                    except (AttributeError, KeyError, TypeError, ValueError):
                        status = "unavailable"
            result[match["id"]] = {"status": status, "source": "TheSportsDB"}
    return result


def verify_independently(fixtures, espn=None, openliga=verify_openliga, sportsdb=verify_sportsdb,
                         soccer=None, public=None):
    fixtures = list(fixtures)
    if espn is None and os.environ.get("ESPN_SCOREBOARD_AUTHORIZED") == "1":
        espn = verify
    result = espn(fixtures) if espn else {
        match["id"]: {"status": "not_found"} for match, _ in fixtures
    }
    corroborated = set()
    for fixture_id, extra in openliga(fixtures).items():
        first = result[fixture_id]
        if first["status"] in BLOCKED_VERIFICATION:
            continue
        if extra["status"] in BLOCKED_VERIFICATION:
            result[fixture_id] = extra
        elif extra["status"] == "kickoff_only":
            corroborated.add(fixture_id)
            if first["status"] != "verified":
                result[fixture_id] = extra
    candidates = [(match, kickoff) for match, kickoff in fixtures
                  if result[match["id"]]["status"] not in BLOCKED_VERIFICATION]
    for fixture_id, extra in sportsdb(candidates).items():
        first = result[fixture_id]
        if extra["status"] in BLOCKED_VERIFICATION:
            result[fixture_id] = extra
        elif extra["status"] == "verified":
            result[fixture_id] = ({"status": "verified", "source": f"{first['source']} и TheSportsDB"}
                                  if first["status"] == "verified" and first.get("source") else extra)
        else:
            result[fixture_id] = dict(first, fallback=extra)
    if public is None:
        from schedule_public import verify_public
        public = verify_public
    if soccer is None:
        from soccersapi import FreeSoccer
        soccer = FreeSoccer().verify
    for verifier in (public, soccer):
        candidates = [(match, kickoff) for match, kickoff in fixtures
                      if result[match["id"]]["status"] not in BLOCKED_VERIFICATION]
        for fixture_id, extra in verifier(candidates).items():
            first = result[fixture_id]
            if extra["status"] in BLOCKED_VERIFICATION:
                result[fixture_id] = extra
            elif extra["status"] == "verified":
                result[fixture_id] = ({"status": "verified", "source": f"{first['source']} и {extra['source']}"}
                                      if first["status"] == "verified" and first.get("source") else extra)
    for fixture_id in corroborated:
        if result[fixture_id]["status"] == "verified":
            result[fixture_id]["source"] = result[fixture_id].get("source", "ESPN") + " и OpenLigaDB"
    return result


def screen_fixtures(matches, now, verifier=verify_independently, *, counts=None):
    by_id = defaultdict(dict)
    by_key = defaultdict(set)
    blocked = set()
    valid_rows = 0
    for match in matches:
        try:
            kickoff = datetime.fromisoformat(match["utcDate"])
        except (ValueError, KeyError, TypeError):
            continue
        if kickoff.tzinfo is None:
            continue
        kickoff = kickoff.astimezone(timezone.utc)
        code = (match.get("competition") or {}).get("code")
        home = (match.get("homeTeam") or {}).get("name")
        away = (match.get("awayTeam") or {}).get("name")
        fixture_id = match.get("id")
        if not isinstance(code, str) or type(fixture_id) is not int:
            continue
        key = schedule_key(code, kickoff.date().isoformat(), home, away)
        if not all(key[2:]) or key[2] == key[3]:
            continue
        valid_rows += 1
        by_id[fixture_id][kickoff, key, match.get("status")] = match
        by_key[key].add(fixture_id)

    upcoming = []
    unique_ids = 0
    keys = {}
    evidence = {}
    for fixture_id, rows in by_id.items():
        if len(rows) != 1 or any(len(by_key[key]) != 1 for _, key, _ in rows):
            evidence[fixture_id] = {"status": "ambiguous", "source": "football-data.org"}
            blocked.update(key for _, key, _ in rows)
            continue
        unique_ids += 1
        (kickoff, key, status), match = next(iter(rows.items()))
        if status not in ACTIVE_PRIMARY or kickoff <= now:
            blocked.add(key)
            continue
        keys[fixture_id] = key
        upcoming.append((match, kickoff))
    if counts is not None:
        counts.update(valid_identity_rows=valid_rows, unambiguous_fixtures=unique_ids,
                      active_future=len(upcoming))
    evidence.update(verifier(upcoming))
    for fixture_id, key in keys.items():
        if evidence[fixture_id]["status"] in BLOCKED_VERIFICATION:
            blocked.add(key)
    active = [match for match, _ in upcoming if keys[match["id"]] not in blocked]
    if counts is not None:
        counts.update(schedule_status=dict(Counter(item["status"] for item in evidence.values())),
                      after_schedule_veto=len(active),
                      schedule_confirmed=sum(evidence[m["id"]]["status"] == "verified" for m in active))
    return active, evidence, sorted(blocked)
