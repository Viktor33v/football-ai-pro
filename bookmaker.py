"""Exact pre-match lines from the opt-in The Odds API free tier."""
import json
import math
import os
import re
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone
from http.client import HTTPException
from urllib.parse import urlencode
from urllib.request import HTTPRedirectHandler, Request, build_opener

from schedule import csv_schedule_key, league_team_key, same_kickoff_minute, schedule_key
from odds_quota import GithubLedger, LIMIT, PER_CYCLE, plan, receipt, reserve

SPORTS = {
    "PL": "soccer_epl", "ELC": "soccer_efl_champ", "PD": "soccer_spain_la_liga",
    "BL1": "soccer_germany_bundesliga", "SA": "soccer_italy_serie_a",
    "FL1": "soccer_france_ligue_one", "DED": "soccer_netherlands_eredivisie",
    "PPL": "soccer_portugal_primeira_liga", "CL": "soccer_uefa_champs_league",
    "BSA": "soccer_brazil_campeonato", "CLI": "soccer_conmebol_copa_libertadores",
    "WC": "soccer_fifa_world_cup",
}
# Match period, statistic, side and exact line are all part of the contract.
MARKETS = {
    "ТБ 0.5 1Т": (("totals_h1", "alternate_totals_h1"), "Over", .5),
    "ТБ 2.5": (("totals", "alternate_totals"), "Over", 2.5),
    "Обе забьют": (("btts",), "Yes", None),
    "Ф1 +1.5": (("spreads", "alternate_spreads"), "home_team", 1.5),
    "Ф1 -1.5": (("spreads", "alternate_spreads"), "home_team", -1.5),
    "Ф2 +1.5": (("spreads", "alternate_spreads"), "away_team", 1.5),
    "Ф2 -1.5": (("spreads", "alternate_spreads"), "away_team", -1.5),
    "Угловые ТБ 8.5": (("totals_corners", "alternate_totals_corners"), "Over", 8.5),
}
# The provider's full-match corner totals do not establish first-half availability.
# Its generic cards total also does not establish yellow-only settlement.
FRESHNESS = timedelta(minutes=30)
SOURCE = "The Odds API"
MIN_PUBLIC_PRICE = 1.20
EVENT_ID = re.compile(r"[a-zA-Z0-9_-]+")
ALTERNATE_AUDIT_BOOKS = ("pinnacle", "marathonbet", "onexbet", "betfair_sb_uk", "unibet_nl", "williamhill")
AUDITED_ALTERNATES = {"alternate_spreads", "alternate_totals_h1"}


def timestamp(value):
    try:
        time = datetime.fromisoformat(value)
        return time if time.tzinfo is not None else None
    except (TypeError, ValueError):
        return None


def recent(value, now):
    time = timestamp(value)
    return time is not None and timedelta(0) <= now - time <= FRESHNESS


def decimal_price(value):
    return type(value) in (float, int) and 1 < value <= 1000 and math.isfinite(value)


def current_quote(row, now, market=None):
    quote = row.get("bookmaker_quote")
    kickoff = timestamp(row.get("kickoff"))
    if isinstance(quote, dict) and "received_at" in quote:
        received = timestamp(quote.get("received_at"))
        updated = timestamp(quote.get("updated_at"))
        if not (received and updated and kickoff and updated <= received <= now < kickoff):
            return None
    if (isinstance(quote, dict) and quote.get("source") == SOURCE
            and quote.get("market") == (market or row.get("market"))
            and isinstance(quote.get("bookmaker"), str) and quote["bookmaker"].strip()
            and timestamp(quote.get("kickoff")) == kickoff and kickoff and kickoff > now
            and recent(quote.get("updated_at"), now) and decimal_price(quote.get("price"))):
        # An incomplete modern record cannot bypass its identity check by
        # omitting just one field. Preserve display compatibility for legacy rows.
        modern = any(field in quote for field in ("provider_home", "provider_away",
                                                   "provider_kickoff", "provider_sport_key"))
        if not modern or quote_matches_fixture(row, quote, now, market):
            return quote
    return None


def usable_price(row, now):
    quote = current_quote(row, now)
    return quote is not None and quote["price"] >= MIN_PUBLIC_PRICE


def quote_cache_key(row):
    return (row.get("competition"), row.get("fixture_id"), timestamp(row.get("kickoff")),
            row.get("market"))


def quote_matches_fixture(row, quote, now, market=None):
    sport = SPORTS.get(row.get("competition"))
    provider_kickoff = timestamp(quote.get("provider_kickoff"))
    event_id = quote.get("source_event_id")
    received = timestamp(quote.get("received_at"))
    spec = MARKETS.get(market or row.get("market"))
    if not (spec and sport and quote.get("provider_sport_key") == sport
            and type(row.get("fixture_id")) is int and quote.get("fixture_id") == row["fixture_id"]
            and isinstance(event_id, str) and EVENT_ID.fullmatch(event_id)
            and received and provider_kickoff and received <= now < provider_kickoff
            and quote.get("updated_at_scope") == "market"
            and quote.get("provider_market_key") in spec[0]
            and (quote.get("side"), quote.get("line")) == spec[1:]):
        return False
    event = dict(home_team=quote.get("provider_home"), away_team=quote.get("provider_away"),
                 commence_time=quote["provider_kickoff"], sport_key=sport)
    return (outcome_matches(event, spec[1], quote.get("provider_outcome"), row.get("competition"))
            and match_event(row, [event]) is not None)


def discover_event(fixture, events):
    kickoff = timestamp(fixture.get("kickoff"))
    if not kickoff:
        return None, "discovery_invalid_kickoff"

    competition = fixture.get("competition")

    def names(name):
        return {league_team_key(competition, name, translate)
                for translate in (True, False)} - {""}

    home = names(fixture.get("home"))
    away = names(fixture.get("away"))
    if home and away:
        home |= names(fixture.get("home_short"))
        away |= names(fixture.get("away_short"))
    # Shared aliases cannot identify either side.
    common = home & away
    home -= common
    away -= common
    matches = []
    teams_found = False
    sport = SPORTS.get(competition)
    for event in events:
        if event.get("sport_key", sport) != sport:
            continue
        event_home, event_away = names(event.get("home_team")), names(event.get("away_team"))
        if (not (home & event_home and away & event_away)
                or home & event_away or away & event_home):
            continue
        teams_found = True
        if same_kickoff_minute(kickoff, timestamp(event.get("commence_time"))):
            matches.append(event)
    if len(matches) == 1:
        return matches[0], None
    if matches:
        return None, "discovery_ambiguous_event"
    return None, "discovery_kickoff_mismatch" if teams_found else "discovery_teams_not_found"


def match_event(fixture, events):
    return discover_event(fixture, events)[0]


def outcome_matches(event, side, name, competition):
    if side not in {"home_team", "away_team"}:
        return name == side
    other = "away_team" if side == "home_team" else "home_team"
    expected = league_team_key(competition, event.get(side), False)
    opposite = league_team_key(competition, event.get(other), False)
    return bool(expected and expected != opposite and
                league_team_key(competition, name, False) == expected)


def extract_quote(event, market, bookmaker, now, requested=None, rejected=None, *, competition=None):
    def reject(reason):
        if rejected is not None:
            rejected.append(reason)

    specification = MARKETS.get(market)
    if not specification:
        reject("unsupported_market")
        return None
    keys, side, line = specification
    name = event.get(side) if side in {"home_team", "away_team"} else side
    books = [entry for entry in event.get("bookmakers", []) if entry.get("key") == bookmaker]
    if not name:
        reject("missing_team")
        return None
    if len(books) != 1:
        reject("bookmaker_missing" if not books else "bookmaker_ambiguous")
        return None
    book = books[0]
    offers = []
    market_found = False
    for offer in book.get("markets", []):
        market_key = offer.get("key")
        if market_key not in keys or (requested is not None and market_key not in requested):
            continue
        market_found = True
        updated = timestamp(offer.get("last_update"))
        if updated is None:
            reject("missing_market_timestamp")
            continue
        if updated > now:
            reject("market_timestamp_in_future")
            continue
        if now - updated > FRESHNESS:
            reject("stale_market_timestamp")
            continue
        outcomes = offer.get("outcomes") or []
        if not outcomes:
            reject("outcomes_missing")
        for outcome in outcomes:
            if not outcome_matches(event, side, outcome.get("name"), competition):
                reject("wrong_side")
            elif outcome.get("point") != line or (line is not None
                    and type(outcome.get("point")) not in (float, int)):
                reject("wrong_line")
            elif not decimal_price(outcome.get("price")):
                reject("invalid_price")
            else:
                offers.append((updated, outcome["price"], market_key, outcome["name"]))
    if not market_found:
        reject("market_missing")
    if not offers:
        return None
    newest = max(offer[0] for offer in offers)
    latest = [(price, key, name) for updated, price, key, name in offers if updated == newest]
    prices = {price for price, _, _ in latest}
    if len(prices) != 1:
        reject("conflicting_prices")
        return None
    price, key, outcome = min(latest)
    return dict(source=SOURCE, bookmaker=book.get("title") or bookmaker, market=market,
                price=price, updated_at=newest.isoformat(), provider_market_key=key,
                updated_at_scope="market", side=side, line=line, provider_outcome=outcome)


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def fetch(path, token, **params):
    query = "?" + urlencode(params) if params else ""
    request = Request(f"https://api.the-odds-api.com/v4/sports/{path}{query}")
    request.add_unredirected_header("x-api-key", token)
    with build_opener(NoRedirect()).open(request, timeout=10) as response:
        return json.load(response), receipt(response.headers)


FEATURED = {"totals", "spreads"}


def request_jobs(candidates, now, optimize, quality, market_history=(), *, audit_alternates=False):
    """Rank batch coverage and rotate the priority window for long-tail markets."""
    cycle = int(now.timestamp()) // 21600
    if not optimize:
        for fixture, offers in candidates:
            sport = SPORTS.get(fixture.get("competition"))
            if not sport:
                continue
            keys = sorted({key for row in offers for key in MARKETS[row["market"]][0]})
            offset = cycle * PER_CYCLE % len(keys)
            yield sport, [(fixture, offers)], keys[offset:] + keys[:offset], False
        return

    batches = defaultdict(list)
    special = defaultdict(list)
    for fixture, offers in candidates:
        sport = SPORTS.get(fixture.get("competition"))
        if not sport:
            continue
        all_keys = {key for row in offers for key in MARKETS[row["market"]][0]}
        for key in sorted(all_keys):
            applicable = [row for row in offers if key in MARKETS[row["market"]][0]]
            weight = sum(3 if quality and quality(row) else 1 for row in applicable)
            if key in FEATURED:
                batches[sport, key].append((fixture, applicable, weight))
            else:
                special[sport, key].append((fixture, applicable, weight))

    def rotate(values):
        return values[cycle % len(values):] + values[:cycle % len(values)] if values else []

    batch_order = sorted(rotate(sorted(batches)), key=lambda pair: -sum(t[2] for t in batches[pair]))
    history = set(market_history)
    special_order = sorted(rotate(sorted(special)), key=lambda pair: pair not in history)
    if cycle % 2:
        # Reserve a turn for lower-coverage leagues as well as the highest-yield ones.
        batch_order = list(dict.fromkeys(rotate(sorted(batches))[:1] + batch_order))
    batch_jobs = [(sport, [(r, offers) for r, offers, _ in batches[sport, key]], [key], True)
                  for sport, key in batch_order]
    event_jobs = []
    for sport, key in special_order:
        ranked = sorted(special[sport, key], key=lambda item: -item[2])
        for fixture, offers, _ in ranked:
            event_jobs.append((sport, [(fixture, offers)], [key], False))
    # Use at most one priority request per exact-line family before the remaining batches.
    # A regular market can omit the required line even when the event is covered.
    priority = []
    for key in rotate(["alternate_spreads", "alternate_totals_h1"]):
        job = next((job for job in event_jobs if job[2] == [key]), None)
        if job:
            priority.append(job)
    priority.sort(key=lambda job: (job[0], job[2][0]) not in history)
    if not audit_alternates and cycle % 2:
        # Alternate exploration cycles with the established priority for exact handicap
        # and first-half lines. Choose by key so a busy league cannot dominate the slot.
        exploratory_keys = sorted({job[2][0] for job in event_jobs})
        if exploratory_keys:
            key = exploratory_keys[(cycle // 2) % len(exploratory_keys)]
            groups = [job for job in event_jobs if job[2] == [key]]
            sports = sorted({job[0] for job in groups})
            sport = sports[(cycle // (2 * len(exploratory_keys))) % len(sports)]
            exploration = next(job for job in groups if job[0] == sport)
            priority.insert(0, exploration)
    if not priority:
        priority = event_jobs[:1]

    first = int(bool(priority and (priority[0][0], priority[0][2][0]) in history))
    yield from priority[:first]
    yield from batch_jobs[:1]
    yield from priority[first:]
    remaining_events = [job for job in event_jobs if job not in priority]
    if audit_alternates:
        yield from (job for job in remaining_events if job[2][0] in AUDITED_ALTERNATES)
    yield from batch_jobs[1:]
    yield from (job for job in remaining_events
                if not audit_alternates or job[2][0] not in AUDITED_ALTERNATES)



def attach_quotes(rows, now, reader=fetch, clock=None, diagnostics=None, ledger=None,
                  *, optimize=None, quality=None, historical_rows=(), previous_rows=(),
                  details=None, credit_limit=PER_CYCLE, audit_key=None):
    production = reader is fetch
    optimize = production if optimize is None else optimize
    clock = clock or ((lambda: datetime.now(timezone.utc)) if production else lambda: now)
    audit = diagnostics if diagnostics is not None else {}
    audit.update(status="not_configured", events_checked=0, credits_requested=0,
                 credits_charged=0, quotes_by_market={}, requests_by_endpoint={})
    coverage = {market: Counter() for market in MARKETS}
    audit.update(market_coverage=coverage, rejections={})
    for row in rows:
        market = row.get("market")
        counts = coverage.setdefault(market, Counter())
        counts["rows"] += 1
        if market not in MARKETS:
            counts["unsupported_market"] += 1

    token = os.environ.get("ODDS_API_KEY", "").strip()
    bookmaker = os.environ.get("ODDS_BOOKMAKER_KEY", "").strip()
    if not token or not re.fullmatch(r"[a-z0-9_]+", bookmaker):
        return 0
    try:
        limit = min(5, max(0, int(os.environ.get("ODDS_MAX_EVENTS", "1"))))
        if production:
            if os.environ.get("ODDS_FREE_TIER_CONFIRMED") != "1":
                audit["status"] = "free_tier_not_confirmed"
                return 0
            if ledger is None:
                ledger = GithubLedger.configured()
    except ValueError:
        audit["status"] = "invalid_configuration"
        return 0

    working_comparison = bool(ledger and os.environ.get("ODDS_WORKING_COMPARISON") == "1")
    fallback = "onexbet" if working_comparison else None
    allowed_books = {key for key in (bookmaker, fallback) if key}
    cached = {}
    if optimize and not audit_key:
        for row in previous_rows:
            quote = current_quote(row, now)
            if quote and quote.get("bookmaker_key") in allowed_books and quote_matches_fixture(row, quote, now):
                key = quote_cache_key(row)
                # Conflicting rows in a snapshot cannot serve as a cache entry.
                cached[key] = quote if key not in cached or cached[key] == quote else None
    budget = min(PER_CYCLE, max(0, credit_limit))
    audit["status"] = "no_matching_events"
    kickoffs = {}
    grouped = defaultdict(list)
    for row in rows:
        kickoff = timestamp(row.get("kickoff"))
        if kickoff and kickoff > now and (row.get("schedule") or {}).get("status") == "verified":
            key = schedule_key(row.get("competition"), row["date"], row["home"], row["away"])
            kickoffs.setdefault(key, {})[row.get("fixture_id"), kickoff] = row
    for row in rows:
        market = row["market"]
        if market not in MARKETS:
            continue
        counts = coverage[market]
        if audit_key:
            if audit_key not in MARKETS[row["market"]][0]:
                continue
        elif not row.get("selected") or (working_comparison and quality is not None and not quality(row)):
            counts["model_filtered"] += 1
            continue
        kickoff = timestamp(row.get("kickoff"))
        if row.get("kickoff"):
            if (not kickoff or kickoff <= now or (row.get("schedule") or {}).get("status") != "verified"):
                counts["schedule_unverified"] += 1
                continue
            key = schedule_key(row.get("competition"), row["date"], row["home"], row["away"])
        elif row.get("league"):
            key = csv_schedule_key(row)
        else:
            counts["schedule_unverified"] += 1
            continue
        if key[0] not in SPORTS:
            counts["unsupported_competition"] += 1
            continue
        matches = kickoffs.get(key, {})
        if len(matches) == 1:
            anchor = next(iter(matches.values()))
            if type(anchor.get("fixture_id")) is not int:
                counts["schedule_unverified"] += 1
                continue
            grouped[key].append(row)
            counts["eligible"] += 1
            quote = cached.get(quote_cache_key(row))
            if quote and quote_matches_fixture(row, quote, now):
                row["bookmaker_quote"] = dict(quote)
                counts["reused"] += 1
        else:
            counts["schedule_ambiguous" if matches else "schedule_unverified"] += 1
    candidates = [(next(iter(kickoffs[key].values())), offers) for key, offers in grouped.items()]
    candidates.sort(key=lambda item: timestamp(item[0]["kickoff"]))
    audit["eligible_fixtures"] = len(candidates)
    audit["eligible_rows"] = sum(len(offers) for _, offers in candidates)
    if not limit or not budget:
        audit["status"] = "request_limit" if limit == 0 else "credit_limit"
    market_history = set()
    for row in historical_rows:
        quote = row.get("priced_forecast") or row.get("bookmaker_quote") or {}
        received = timestamp(quote.get("received_at"))
        if received and timedelta(0) <= now - received <= timedelta(days=14) and quote.get("bookmaker_key") in {bookmaker, fallback}:
            sport = SPORTS.get(row.get("competition"))
            if sport:
                market_history.add((sport, quote.get("provider_market_key")))
    audit_alternates = bool(ledger and os.environ.get("ODDS_COMPARE_ALTERNATES") == "1")
    jobs = request_jobs(candidates, now, optimize, quality, market_history,
                        audit_alternates=audit_alternates)
    compared_markets = set()

    def reject(fixture, offers, keys, endpoint, reasons, **context):
        for offer in offers:
            codes = sorted(set(reasons))
            for reason in codes:
                counts = audit["rejections"]
                counts[reason] = counts.get(reason, 0) + 1
                coverage[offer["market"]][reason] += 1
            if details is not None:
                details.append(dict(fixture_id=fixture.get("fixture_id"), market=offer["market"],
                                    endpoint=endpoint, keys=keys, reasons=codes, **context))

    fixtures_by_sport = defaultdict(list)
    for fixture, _ in candidates:
        fixtures_by_sport[SPORTS[fixture["competition"]]].append(fixture)
    events_by_sport = {}
    requested_rows = set()
    checked = attached = account_used = charged = 0
    examined = set()
    pending_charge = False
    for sport, fixtures, keys, batch in jobs:
        if audit_key:
            if audit_key not in keys:
                continue
            keys = [audit_key]
        if not limit or budget <= 0:
            break
        if not batch and checked >= limit:
            continue
        comparison = audit_alternates and not batch and keys[0] in AUDITED_ALTERNATES
        if comparison and keys[0] in compared_markets:
            continue
        if optimize and not audit_key:
            checked_at = clock()
            fixtures = [(fixture, [row for row in offers if not usable_price(row, checked_at)])
                        for fixture, offers in fixtures]
            fixtures = [(fixture, offers) for fixture, offers in fixtures if offers]
            if not fixtures:
                continue
        keys = keys[:budget]
        fixture = fixtures[0][0]
        endpoint = "league" if batch else "event"
        identity = (sport, "league" if batch else fixture.get("fixture_id"), bookmaker)
        try:
            if ledger:
                if not batch and type(fixture.get("fixture_id")) is not int:
                    continue
                before = clock()
                record = ledger.read()
                preview, reason, _ = plan(record, before, account_used, identity, keys)
                if not preview:
                    audit["status"] = reason
                    if reason != "already_requested":
                        break
                    continue
            if sport not in events_by_sport:
                result = reader(f"{sport}/events", token)
                if ledger:
                    result, usage = result
                    if usage is None or usage[2] != 0:
                        audit["status"] = "unverified_free_quota"
                        break
                    account_used = max(account_used, usage[0])
                    audit.update(provider_used=usage[0], provider_remaining=usage[1])
                    if account_used >= LIMIT:
                        audit["status"] = "monthly_limit"
                        break
                if not isinstance(result, list) or any(not isinstance(event, dict) for event in result):
                    raise ValueError("malformed discovery response")
                event_ids = Counter(event.get("id") for event in result
                                    if isinstance(event.get("id"), str))
                discovery = {id(row): discover_event(row, result) for row in fixtures_by_sport[sport]}
                linked_ids = Counter(event["id"] for event, _ in discovery.values()
                                     if event and isinstance(event.get("id"), str))
                ambiguous = {eid for eid in linked_ids if linked_ids[eid] != 1 or event_ids[eid] != 1}
                events_by_sport[sport] = result, discovery, ambiguous
            events, discovery, ambiguous = events_by_sport[sport]
            before = clock()
            matches = {}
            for row, offers in fixtures:
                event, reason = discovery[id(row)]
                event_id = event.get("id") if event else None
                if (not isinstance(event_id, str) or not EVENT_ID.fullmatch(event_id)
                        or (ledger and event.get("sport_key") != sport)):
                    nearby = [(item.get("home_team"), item.get("away_team"))
                              for item in events
                              if same_kickoff_minute(timestamp(row["kickoff"]),
                                                     timestamp(item.get("commence_time")))]
                    reject(row, offers, keys, endpoint, [reason or "discovery_invalid_event_identity"],
                           sport=sport, kickoff=row["kickoff"], teams=[row["home"], row["away"]],
                           provider_teams_at_kickoff=nearby[:12])
                    continue
                kickoff = min(timestamp(row["kickoff"]), timestamp(event["commence_time"]))
                if before >= kickoff:
                    reject(row, offers, keys, endpoint, ["kickoff_started"])
                    continue
                if event_id in ambiguous:
                    reject(row, offers, keys, endpoint, ["discovery_duplicate_event_id"])
                    continue
                matches[event_id] = (row, offers, kickoff)
            if not matches:
                continue
            if ledger:
                keys, reason = reserve(ledger, record, before, account_used, identity, keys)
                if not keys:
                    audit["status"] = reason
                    if reason != "already_requested":
                        break
                    continue
                after = clock()
                if int(before.timestamp()) // 21600 != int(after.timestamp()) // 21600:
                    audit["status"] = "request_window_closed"
                    break
                matches = {eid: item for eid, item in matches.items() if after < item[2]}
                if not matches:
                    continue
            if not batch:
                checked += 1
            examined.update((sport, eid) for eid in matches)
            for _, offers, _ in matches.values():
                for offer in offers:
                    if set(keys).intersection(MARKETS[offer["market"]][0]):
                        requested_rows.add(id(offer))
                        coverage[offer["market"]]["requested"] += 1
            budget -= len(keys)
            audit["events_checked"] = len(examined)
            audit["credits_requested"] += len(keys)
            if not attached:
                audit["status"] = "no_exact_quotes"
            if batch:
                path = f"{sport}/odds/"
                params = {"eventIds": ",".join(matches)}
            else:
                path = f"{sport}/events/{next(iter(matches))}/odds"
                params = {}
            endpoint = "league" if batch else "event"
            counts = audit["requests_by_endpoint"]
            counts[endpoint] = counts.get(endpoint, 0) + 1
            compare = comparison or working_comparison
            requested_books = ALTERNATE_AUDIT_BOOKS if comparison else ((fallback,) if fallback else ())
            books = tuple(dict.fromkeys((bookmaker, *requested_books)))
            if comparison:
                compared_markets.update(keys)
            pending_charge = True
            response = reader(path, token, **params, bookmakers=",".join(books),
                              markets=",".join(keys), oddsFormat="decimal")
            received = clock()
            if ledger:
                response, usage = response
                if (usage is None or usage[2] > len(keys) or usage[0] < account_used + usage[2]
                        or usage[0] > LIMIT):
                    audit["status"] = "unverified_charge"
                    audit["credits_charged"] = None
                    break
                pending_charge = False
                account_used = usage[0]
                charged += usage[2]
                audit.update(credits_charged=charged, provider_used=usage[0], provider_remaining=usage[1])
            data = response if batch else [response]
            if not isinstance(data, list) or any(not isinstance(event, dict) for event in data):
                raise ValueError("malformed odds response")
            returned = defaultdict(list)
            for event in data:
                if isinstance(event, dict) and isinstance(event.get("id"), str):
                    returned[event["id"]].append(event)
            for eid, (row, offers, kickoff) in matches.items():
                events = returned[eid]
                if len(events) != 1:
                    reject(row, offers, keys, endpoint,
                           ["event_missing" if not events else "event_ambiguous"])
                    continue
                event = events[0]
                if event.get("sport_key", None if ledger else sport) != sport or not match_event(row, [event]):
                    reject(row, offers, keys, endpoint, ["event_identity_mismatch"])
                    continue
                if received >= kickoff or received >= timestamp(event["commence_time"]):
                    reject(row, offers, keys, endpoint, ["received_after_kickoff"])
                    continue
                for offer in offers:
                    if not set(keys).intersection(MARKETS[offer["market"]][0]):
                        continue
                    candidates_by_book = {}
                    rejected = []
                    for key in books:
                        reasons = []
                        candidate = extract_quote(event, offer["market"], key, received, keys, reasons,
                                                  competition=row.get("competition"))
                        candidates_by_book[key] = candidate
                        if key == bookmaker or key == fallback:
                            rejected.extend(reasons)
                        if compare and details is not None:
                            comparisons = audit.setdefault("alternate_bookmakers", [])
                            comparisons.append(dict(fixture_id=row["fixture_id"], market=offer["market"],
                                                    bookmaker=key, key=keys[0], exact=bool(candidate),
                                                    reasons=[] if candidate else sorted(set(reasons))))
                    selected_book = bookmaker
                    quote = candidates_by_book[bookmaker]
                    alternative = candidates_by_book.get(fallback)
                    if alternative and (not quote or quote["price"] < MIN_PUBLIC_PRICE <= alternative["price"]):
                        selected_book, quote = fallback, alternative
                    if not quote:
                        if "wrong_line" in rejected or "invalid_price" in rejected:
                            rejected = [reason for reason in rejected if reason != "wrong_side"]
                        reject(row, [offer], keys, endpoint, rejected)
                        continue
                    if quote["price"] < MIN_PUBLIC_PRICE:
                        reject(row, [offer], keys, endpoint, ["below_min_price"])
                    previous = current_quote(offer, received)
                    if previous and (previous["price"] >= MIN_PUBLIC_PRICE, timestamp(previous["updated_at"])) >= (
                            quote["price"] >= MIN_PUBLIC_PRICE, timestamp(quote["updated_at"])):
                        continue
                    offer["bookmaker_quote"] = dict(quote, kickoff=row["kickoff"],
                        received_at=received.isoformat(), source_event_id=eid, bookmaker_key=selected_book,
                        fixture_id=row["fixture_id"], provider_kickoff=event["commence_time"],
                        provider_sport_key=sport, provider_home=event.get("home_team"),
                        provider_away=event.get("away_team"))
                    audit["status"] = "quotes_received"
                    if not previous:
                        counts = audit["quotes_by_market"]
                        counts[offer["market"]] = counts.get(offer["market"], 0) + 1
                        attached += 1
        except (OSError, HTTPException, AttributeError, ValueError, TypeError, KeyError):
            audit["provider_error"] = "request_failed"
            if ledger and pending_charge:
                audit["credits_charged"] = None
            break
    finished_at = clock()
    if not audit["credits_requested"] and audit["status"] == "no_matching_events":
        if any(counts["reused"] for counts in coverage.values()):
            audit["status"] = "quotes_reused"
    for _, offers in candidates:
        for offer in offers:
            counts = coverage[offer["market"]]
            if id(offer) not in requested_rows and not offer.get("bookmaker_quote"):
                counts["not_requested"] += 1
            quote = current_quote(offer, finished_at)
            if quote:
                counts["exact"] += 1
                if quote["price"] >= MIN_PUBLIC_PRICE:
                    counts["at_least_min_price"] += 1
    return attached


def quote_description(row, now, market=None):
    quote = current_quote(row, now, market)
    if not quote:
        return "Букмекерская линия и коэффициент не подтверждены."
    updated = timestamp(quote["updated_at"]).astimezone(now.tzinfo)
    return f"{quote['bookmaker']}: {quote['price']} · котировка на {updated:%d.%m %H:%M} Бишкек"
