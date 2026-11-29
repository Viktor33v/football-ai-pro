"""Exact pre-match lines from the opt-in The Odds API free tier."""
import json
import math
import os
import re
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from http.client import HTTPException
from urllib.parse import urlencode
from urllib.request import urlopen

from schedule import csv_schedule_key, league_team_key, schedule_key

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
        if (time and abs(kickoff - time) < timedelta(minutes=1)
                and all(names(fixture[side]) & names(event.get(side + "_team"))
                        for side in ("home", "away"))):
            matches.append(event)
    return matches[0] if len(matches) == 1 else None


def extract_quote(event, market, bookmaker, now, requested=None):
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
        updated = offer.get("last_update")
        market_key = offer.get("key")
        if market_key not in keys or (requested is not None and market_key not in requested) or not recent(updated, now):
            continue
        for outcome in offer.get("outcomes", []):
            if (outcome.get("name") == name and outcome.get("point") == line
                    and decimal_price(outcome.get("price"))):
                offers.append((timestamp(updated), outcome["price"], market_key))
    if not offers:
        return None
    newest = max(updated for updated, _, _ in offers)
    prices = {price for updated, price, _ in offers if updated == newest}
    if len(prices) != 1:
        return None
    return dict(source=SOURCE, bookmaker=book.get("title") or bookmaker, market=market,
                price=prices.pop(), updated_at=newest.isoformat(),
                provider_market_key=min(key for updated, _, key in offers if updated == newest))


def fetch(path, token, **params):
    query = urlencode(dict(params, apiKey=token))
    with urlopen(f"https://api.the-odds-api.com/v4/sports/{path}?{query}", timeout=10) as response:
        return json.load(response)


def attach_quotes(rows, now, reader=fetch, clock=None, diagnostics=None):
    clock = clock or ((lambda: datetime.now(timezone.utc)) if reader is fetch else lambda: now)
    audit = diagnostics if diagnostics is not None else {}
    audit.update(status="not_configured", events_checked=0, credits_requested=0, quotes_by_market={})
    token = os.environ.get("ODDS_API_KEY", "").strip()
    bookmaker = os.environ.get("ODDS_BOOKMAKER_KEY", "").strip()
    if not token or not re.fullmatch(r"[a-z0-9_]+", bookmaker):
        return 0
    try:
        limit = min(5, max(0, int(os.environ.get("ODDS_MAX_EVENTS", "1"))))
    except ValueError:
        return 0

    # Four credits per cycle fit the documented 500-credit free monthly tier
    # at four scheduled runs a day, including a 31-day month.
    budget = 4
    audit["status"] = "no_matching_events"
    kickoffs = {}
    grouped = defaultdict(list)
    for row in rows:
        kickoff = timestamp(row.get("kickoff"))
        if kickoff and kickoff > now and (row.get("schedule") or {}).get("status") == "verified":
            key = schedule_key(row.get("competition"), row["date"], row["home"], row["away"])
            kickoffs.setdefault(key, {})[row.get("fixture_id"), row["kickoff"]] = row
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
            grouped[key].append(row)
    events_by_sport = {}
    checked = attached = 0
    for key in sorted(grouped, key=lambda key: timestamp(next(iter(kickoffs[key].values()))["kickoff"])):
        if checked >= limit or budget <= 0:
            break
        fixture = next(iter(kickoffs[key].values()))
        sport = SPORTS.get(fixture.get("competition"))
        if not sport:
            continue
        try:
            if sport not in events_by_sport:
                events_by_sport[sport] = reader(f"{sport}/events", token)
            event = match_event(fixture, events_by_sport[sport])
            event_id = event.get("id") if event else None
            if not isinstance(event_id, str) or not re.fullmatch(r"[a-zA-Z0-9_-]+", event_id):
                continue
            offers = grouped[key]
            keys = sorted({item for row in offers for item in MARKETS[row["market"]][0]})
            # Rotate the requested market keys over successive six-hour cycles.
            offset = int(now.timestamp() // 21600) * 4 % len(keys)
            keys = (keys[offset:] + keys[:offset])[:budget]
            checked += 1
            budget -= len(keys)
            audit["events_checked"] = checked
            audit["credits_requested"] += len(keys)
            audit["status"] = "no_exact_quotes"
            response = reader(f"{sport}/events/{event['id']}/odds", token,
                              bookmakers=bookmaker, markets=",".join(keys), oddsFormat="decimal")
            if (response.get("id") != event["id"] or response.get("sport_key", sport) != sport
                    or not match_event(fixture, [response])):
                continue
            received = clock()
            if received >= timestamp(fixture["kickoff"]) or received >= timestamp(response["commence_time"]):
                continue
            for row in offers:
                quote = extract_quote(response, row["market"], bookmaker, received, keys)
                if quote:
                    row["bookmaker_quote"] = dict(
                        quote, kickoff=fixture["kickoff"], received_at=received.isoformat(),
                        source_event_id=event_id, bookmaker_key=bookmaker,
                    )
                    audit["status"] = "quotes_received"
                    counts = audit["quotes_by_market"]
                    counts[row["market"]] = counts.get(row["market"], 0) + 1
                    attached += 1
        except (OSError, HTTPException, AttributeError, ValueError, TypeError, KeyError):
            # Do not print provider exception URLs, which may contain the API key.
            audit["provider_error"] = "request_failed"
            break
    return attached


def quote_description(row, now, market=None):
    quote = current_quote(row, now, market)
    if not quote:
        return "Букмекерская линия и коэффициент не подтверждены."
    updated = timestamp(quote["updated_at"]).astimezone(now.tzinfo)
    return f"{quote['bookmaker']}: {quote['price']} · котировка на {updated:%d.%m %H:%M} Бишкек"
