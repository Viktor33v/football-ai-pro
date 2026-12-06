"""Cross-check football-data.org kickoffs against independent sources."""
import gzip
import json
import os
import re
import unicodedata
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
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
            and first.utcoffset() is not None and second.utcoffset() is not None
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
            names = tuple(primary_team_names(match, side) for side in ("home", "away"))
            found = []
            for event in events:
                try:
                    competition, = event["competitions"]
                    competitors = competition["competitors"]
                    teams = {item["homeAway"]: item["team"] for item in competitors}
                    if len(competitors) != 2 or teams.keys() != {"home", "away"}:
                        continue
                    options = tuple(name_keys(league, *(teams[side].get(field)
                                    for field in ("displayName", "shortDisplayName", "name")))
                                    for side in ("home", "away"))
                    if not ordered_teams_match(names, options):
                        continue
                    when = kickoff_utc(competition.get("date"))
                    event_status = event["status"]["type"]
                    if not isinstance(event_status, dict):
                        event_status = {}
                    fingerprint = (tuple(map(frozenset, options)), when,
                                   event_status.get("name"), event_status.get("state"),
                                   bool(event_status.get("completed")))
                    found.append((event.get("id"), fingerprint, (when, event_status)))
                except (AttributeError, KeyError, TypeError, ValueError):
                    continue
            found = list(distinct_events(found))
            status = "not_found"
            if len(found) > 1:
                status = "ambiguous"
            elif found:
                time, event_status = found[0]
                if (event_status.get("completed") or event_status.get("state") in {"in", "post"}
                        or event_status.get("name") in {"STATUS_CANCELED", "STATUS_CANCELLED",
                                                       "STATUS_POSTPONED", "STATUS_ABANDONED",
                                                       "STATUS_SUSPENDED", "STATUS_DELAYED"}):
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


def name_keys(code, *names):
    return {league_team_key(code, name, translate) for name in names
            for translate in (False, True)} - {""}


def primary_team_names(match, side):
    team = match[side + "Team"]
    return name_keys(match["competition"]["code"], team.get("name"), team.get("shortName"))


def ordered_teams_match(primary, provider):
    home, away = primary
    event_home, event_away = provider
    shared = home & away
    home, away = home - shared, away - shared
    return bool(home & event_home and away & event_away
                and not (home & event_away or away & event_home))


def distinct_events(events):
    """Collapse repeated evidence for the same provider ID and identical fixture fields."""
    seen = set()
    for event_id, fingerprint, evidence in events:
        if type(event_id) in (str, int) and event_id:
            key = str(event_id), fingerprint
            if key in seen:
                continue
            seen.add(key)
        yield evidence


def kickoff_utc(value, *, naive_is_utc=False):
    if not isinstance(value, str) or not re.match(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}", value):
        return None
    try:
        when = datetime.fromisoformat(value)
        if when.tzinfo is None:
            return when.replace(tzinfo=timezone.utc) if naive_is_utc else None
        return when.astimezone(timezone.utc)
    except (ValueError, OverflowError):
        return None


def verify_openliga(fixtures, reader=fetch_openliga):
    schedules = {}
    results = {}
    for match, kickoff in fixtures:
        kickoff = kickoff.astimezone(timezone.utc)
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
                        or str(event.get("leagueSeason", season)) != str(season)):
                    continue
                names = tuple(name_keys(code, event[f"team{i}"].get("teamName"),
                                        event[f"team{i}"].get("shortName")) for i in (1, 2))
                if not ordered_teams_match(teams, names):
                    continue
                when = kickoff_utc(event.get("matchDateTimeUTC"))
                if when is not None and abs(when - kickoff) <= timedelta(days=2):
                    finished = event.get("matchIsFinished")
                    found.append((event.get("matchID"), (tuple(map(frozenset, names)), when,
                                  type(finished), finished), (when, finished)))
            except (AttributeError, KeyError, TypeError, ValueError):
                continue
        found = list(distinct_events(found))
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

    responses = {}
    # The public key is shared. Serialize calls below its 30/min quota.
    last_request = None
    exhausted = False
    for request in requests:
        reason = "skipped_rate_limit" if exhausted else "request_failed"
        events = None
        if not exhausted:
            if reader is fetch_sportsdb and last_request is not None:
                sleep(max(0, 2.1 - (monotonic() - last_request)))
            last_request = monotonic()
            try:
                events = reader(*request)
            except HTTPError as error:
                exhausted = error.code == 429
                reason = f"http_{error.code}"
            except (OSError, HTTPException, ValueError, TypeError):
                pass
        responses[request] = (events, None) if isinstance(events, list) else (None, reason)

    result = {}
    for (day, source_league), matches in requests.items():
        same_day, issue = responses[day, source_league]
        # Check adjacent dates only when this run already fetched those pages.
        # They can veto a stale slot but cannot establish a match for a missing page.
        pages = [responses.get((day + timedelta(days=offset), source_league), (None, None))[0]
                 for offset in (-1, 0, 1)]
        for match, kickoff in matches:
            code = match["competition"]["code"]
            teams = tuple(primary_team_names(match, side) for side in ("home", "away"))
            found = []
            for page in pages:
                for event in page or ():
                    if (not isinstance(event, dict) or str(event.get("idLeague")) != source_league
                            or event.get("strSport", "Soccer") != "Soccer"):
                        continue
                    names = tuple(name_keys(code, event.get(field)) for field in ("strHomeTeam", "strAwayTeam"))
                    if not ordered_teams_match(teams, names):
                        continue
                    when = kickoff_utc(event.get("strTimestamp"), naive_is_utc=True)
                    if page is not same_day and (when is None or abs(when - kickoff) > timedelta(days=1)):
                        continue
                    state = str(event.get("strStatus") or "").strip().casefold()
                    if str(event.get("strPostponed") or "").strip().casefold() in {"yes", "true", "1"}:
                        state = "postponed"
                    found.append((event.get("idEvent"), (tuple(map(frozenset, names)), when, state),
                                  (state, when)))
            found = list(distinct_events(found))
            status = "unavailable" if same_day is None else "not_found"
            if len(found) > 1:
                status = "ambiguous"
            elif found:
                state, when = found[0]
                if state in {"ft", "aet", "pen", "postponed", "match postponed", "cancelled",
                             "canceled", "match cancelled", "match canceled", "match finished",
                             "pst", "canc", "abd", "1h", "2h", "ht", "live", "abandoned",
                             "suspended", "interrupted", "awarded", "walkover", "delayed", "tbd"}:
                    status = "inactive"
                elif state in {"ns", "not started", "scheduled"}:
                    if when is None:
                        status = "unavailable"
                    elif not same_kickoff_minute(when, kickoff):
                        status = "time_mismatch"
                    elif same_day is not None:
                        status = "verified"
            result[match["id"]] = {"status": status, "source": "TheSportsDB"}
            if status == "unavailable" and issue:
                result[match["id"]]["reason"] = issue
            elif status == "not_found" and len(same_day or ()) >= 3:
                result[match["id"]]["reason"] = "free_page_limit"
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


def screen_fixtures(matches, now, verifier=verify_independently):
    by_id = defaultdict(dict)
    by_key = defaultdict(set)
    blocked = set()
    for match in matches:
        kickoff = kickoff_utc(match.get("utcDate"))
        if kickoff is None:
            continue
        code = (match.get("competition") or {}).get("code")
        home = (match.get("homeTeam") or {}).get("name")
        away = (match.get("awayTeam") or {}).get("name")
        fixture_id = match.get("id")
        if not isinstance(code, str) or type(fixture_id) is not int:
            continue
        key = schedule_key(code, kickoff.date().isoformat(), home, away)
        if not all(key[2:]) or key[2] == key[3]:
            continue
        team_ids = tuple((match.get(side + "Team") or {}).get("id") for side in ("home", "away"))
        by_id[fixture_id][kickoff, key, match.get("status"), team_ids] = match
        by_key[key].add(fixture_id)

    upcoming = []
    keys = {}
    evidence = {}
    for fixture_id, rows in by_id.items():
        if len(rows) != 1 or any(len(by_key[key]) != 1 for _, key, _, _ in rows):
            evidence[fixture_id] = {"status": "ambiguous", "source": "football-data.org"}
            blocked.update(key for _, key, _, _ in rows)
            continue
        (kickoff, key, status, _), match = next(iter(rows.items()))
        if status not in ACTIVE_PRIMARY or kickoff <= now:
            blocked.add(key)
            continue
        keys[fixture_id] = key
        upcoming.append((match, kickoff))
    evidence.update(verifier(upcoming))
    for match, _ in upcoming:
        evidence.setdefault(match["id"], {"status": "unavailable"})
    for fixture_id, key in keys.items():
        if evidence[fixture_id]["status"] in BLOCKED_VERIFICATION:
            blocked.add(key)
    active = [match for match, _ in upcoming if keys[match["id"]] not in blocked]
    return active, evidence, sorted(blocked)
