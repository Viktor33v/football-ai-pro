"""Exact pre-match lines from the opt-in The Odds API free tier."""
import json
import math
import os
import re
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from http.client import HTTPException
from urllib.parse import urlencode
from urllib.request import HTTPRedirectHandler, Request, build_opener

from schedule import csv_schedule_key, league_team_key, schedule_key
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


def timestamp(value):
    try:
        time = datetime.fromisoformat(value)
        return time if time.tzinfo is not None else None
    except (TypeError, ValueError):
        return None


def same_kickoff_minute(first, second):
    return (first is not None and second is not None
            and first.astimezone(timezone.utc).replace(second=0, microsecond=0)
            == second.astimezone(timezone.utc).replace(second=0, microsecond=0))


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
        return quote
    return None


def match_event(fixture, events):
    kickoff = timestamp(fixture.get("kickoff"))
    if not kickoff:
        return None

    def names(name):
        return {league_team_key(fixture.get("competition"), name, translate) for translate in (True, False)} - {""}

    matches = []
    for event in events:
        time = timestamp(event.get("commence_time"))
        if (same_kickoff_minute(kickoff, time)
                and all(names(fixture[side]) & names(event.get(side + "_team"))
                        for side in ("home", "away"))):
            matches.append(event)
    return matches[0] if len(matches) == 1 else None


def extract_quote(event, market, bookmaker, now, requested=None, allow_book_time=False):
    specification = MARKETS.get(market)
    if not specification:
        return None
    keys, side, line = specification
    name = event.get(side) if side in {"home_team", "away_team"} else side
    books = [entry for entry in event.get("bookmakers", []) if entry.get("key") == bookmaker]
    if len(books) != 1 or not name:
        return None
    book = books[0]
    offers = []
    for offer in book.get("markets", []):
        market_updated = offer.get("last_update")
        updated = market_updated or (book.get("last_update") if allow_book_time else None)
        market_key = offer.get("key")
        if market_key not in keys or (requested is not None and market_key not in requested) or not recent(updated, now):
            continue
        for outcome in offer.get("outcomes", []):
            if (outcome.get("name") == name and outcome.get("point") == line
                    and decimal_price(outcome.get("price"))):
                offers.append((timestamp(updated), outcome["price"], market_key,
                               "market" if market_updated else "bookmaker"))
    if not offers:
        return None
    newest = max(updated for updated, _, _, _ in offers)
    prices = {price for updated, price, _, _ in offers if updated == newest}
    if len(prices) != 1:
        return None
    provider_key, freshness_source = min((key, scope) for updated, _, key, scope in offers if updated == newest)
    return dict(source=SOURCE, bookmaker=book.get("title") or bookmaker, market=market,
                price=prices.pop(), updated_at=newest.isoformat(), provider_market_key=provider_key,
                updated_at_scope=freshness_source)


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


def request_jobs(candidates, now, optimize, quality):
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
    special_order = rotate(sorted(special))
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
    head = 1 if cycle % 2 == 0 else 0
    yield from batch_jobs[:head]
    yield from event_jobs[:1]
    yield from batch_jobs[head:]
    yield from event_jobs[1:]


def attach_quotes(rows, now, reader=fetch, clock=None, diagnostics=None, ledger=None,
                  *, optimize=None, quality=None):
    production = reader is fetch
    optimize = production if optimize is None else optimize
    clock = clock or ((lambda: datetime.now(timezone.utc)) if production else lambda: now)
    audit = diagnostics if diagnostics is not None else {}
    audit.update(status="not_configured", events_checked=0, credits_requested=0,
                 credits_charged=0, quotes_by_market={}, requests_by_endpoint={})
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

    budget = PER_CYCLE
    audit["status"] = "no_matching_events"
    kickoffs = {}
    grouped = defaultdict(list)
    for row in rows:
        kickoff = timestamp(row.get("kickoff"))
        if kickoff and kickoff > now and (row.get("schedule") or {}).get("status") == "verified":
            key = schedule_key(row.get("competition"), row["date"], row["home"], row["away"])
            kickoffs.setdefault(key, {})[row.get("fixture_id"), kickoff] = row
    for row in rows:
        if not row.get("selected") or row["market"] not in MARKETS:
            continue
        if row.get("kickoff"):
            key = schedule_key(row.get("competition"), row["date"], row["home"], row["away"])
        elif row.get("league"):
            key = csv_schedule_key(row)
        else:
            continue
        matches = kickoffs.get(key, {})
        if len(matches) == 1:
            anchor = next(iter(matches.values()))
            if row.get("kickoff") and (timestamp(row["kickoff"]) != timestamp(anchor["kickoff"])
                                       or row.get("fixture_id") != anchor.get("fixture_id")):
                continue
            grouped[key].append(row)
    candidates = [(next(iter(kickoffs[key].values())), offers) for key, offers in grouped.items()]
    candidates.sort(key=lambda item: timestamp(item[0]["kickoff"]))
    audit["eligible_fixtures"] = len(candidates)
    if not limit:
        return 0
    jobs = request_jobs(candidates, now, optimize, quality)
    events_by_sport = {}
    checked = attached = account_used = charged = 0
    examined = set()
    pending_charge = False
    for sport, fixtures, keys, batch in jobs:
        if budget <= 0 or (not optimize and checked >= limit):
            break
        if not batch and checked >= limit:
            continue
        if optimize:
            fixtures = [(fixture, [row for row in offers if not current_quote(row, now)])
                        for fixture, offers in fixtures]
            fixtures = [(fixture, offers) for fixture, offers in fixtures if offers]
            if not fixtures:
                continue
        keys = keys[:budget]
        fixture = fixtures[0][0]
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
                events_by_sport[sport] = result
            before = clock()
            matches = {}
            for row, offers in fixtures:
                event = match_event(row, events_by_sport[sport])
                event_id = event.get("id") if event else None
                if (not isinstance(event_id, str) or not re.fullmatch(r"[a-zA-Z0-9_-]+", event_id)
                        or (ledger and event.get("sport_key") != sport)):
                    continue
                kickoff = min(timestamp(row["kickoff"]), timestamp(event["commence_time"]))
                if before < kickoff and event_id not in matches:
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
            budget -= len(keys)
            audit["events_checked"] = len(examined)
            audit["credits_requested"] += len(keys)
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
            pending_charge = True
            response = reader(path, token, **params, bookmakers=bookmaker,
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
            if not isinstance(data, list):
                continue
            returned = defaultdict(list)
            for event in data:
                if isinstance(event, dict) and isinstance(event.get("id"), str):
                    returned[event["id"]].append(event)
            for eid, (row, offers, kickoff) in matches.items():
                events = returned[eid]
                if len(events) != 1:
                    continue
                event = events[0]
                if (event.get("sport_key", None if ledger else sport) != sport
                        or not match_event(row, [event]) or received >= kickoff
                        or received >= timestamp(event["commence_time"])):
                    continue
                for offer in offers:
                    quote = extract_quote(event, offer["market"], bookmaker, received, keys, allow_book_time=batch)
                    if not quote:
                        continue
                    previous = offer.get("bookmaker_quote")
                    if previous and timestamp(previous["updated_at"]) >= timestamp(quote["updated_at"]):
                        continue
                    offer["bookmaker_quote"] = dict(quote, kickoff=row["kickoff"],
                        received_at=received.isoformat(), source_event_id=eid, bookmaker_key=bookmaker)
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
    return attached


def quote_description(row, now, market=None):
    quote = current_quote(row, now, market)
    if not quote:
        return "Букмекерская линия и коэффициент не подтверждены."
    updated = timestamp(quote["updated_at"]).astimezone(now.tzinfo)
    return f"{quote['bookmaker']}: {quote['price']} · котировка на {updated:%d.%m %H:%M} Бишкек"
