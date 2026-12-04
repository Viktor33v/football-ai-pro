"""Offline evidence checks for provider quotes and stored V33 records."""
import argparse
from collections import Counter, defaultdict
from datetime import timedelta
import json
from pathlib import Path

from bookmaker import FRESHNESS, MARKETS, SOURCE, SPORTS, decimal_price, discover_event, extract_quote, same_kickoff_minute, timestamp


def replay_quote(fixture, events, bookmaker, requested_key, received_at):
    """Reconstruct an exact quote from an already saved provider response."""
    spec = MARKETS.get(fixture.get("market"))
    if not spec or requested_key not in spec[0]:
        return None, ["market_key_mismatch"]
    if (fixture.get("schedule") or {}).get("status") != "verified":
        return None, ["schedule_unverified"]
    sport = SPORTS.get(fixture.get("competition"))
    if not sport:
        return None, ["unsupported_competition"]
    if not isinstance(events, list) or any(not isinstance(event, dict) for event in events):
        return None, ["malformed_response"]
    matched, reason = discover_event(fixture, [event for event in events if event.get("sport_key") == sport])
    if not matched:
        return None, [reason]
    provider_id = matched.get("id")
    if not isinstance(provider_id, str) or not provider_id.strip():
        return None, ["missing_event_id"]
    if sum(event.get("id") == provider_id for event in events) != 1:
        return None, ["duplicate_event_id"]
    received, kickoff = timestamp(received_at), timestamp(fixture.get("kickoff"))
    if not received or received >= min(kickoff, timestamp(matched["commence_time"])):
        return None, ["received_after_kickoff_or_invalid"]
    rejections = []
    try:
        quote = extract_quote(matched, fixture["market"], bookmaker, received, (requested_key,), rejections)
    except (TypeError, AttributeError, KeyError):
        return None, ["malformed_response"]
    if not quote:
        return None, sorted(set(rejections))
    _, side, line = spec
    return dict(quote, fixture_id=fixture.get("fixture_id"), kickoff=fixture["kickoff"],
                received_at=received.isoformat(), source_event_id=provider_id,
                bookmaker_key=bookmaker, side=side, line=line,
                provider_kickoff=matched["commence_time"]), []


def stored_quote_issues(row, quote):
    """Audit at the historical receipt time, without treating old quotes as fresh."""
    issues = []
    spec = MARKETS.get(row.get("market"))
    if not spec or quote.get("provider_market_key") not in spec[0]:
        issues.append("market_key_mismatch")
    if quote.get("market") != row.get("market"):
        issues.append("market_label_mismatch")
    if quote.get("source") != SOURCE or not all(
            isinstance(quote.get(key), str) and quote[key].strip()
            for key in ("bookmaker_key", "source_event_id")):
        issues.append("missing_provenance")
    if not decimal_price(quote.get("price")):
        issues.append("invalid_price")
    kickoff = timestamp(row.get("kickoff"))
    if kickoff is None or timestamp(quote.get("kickoff")) != kickoff:
        issues.append("kickoff_mismatch")
    updated, received = timestamp(quote.get("updated_at")), timestamp(quote.get("received_at"))
    if not (updated and received and kickoff and timedelta(0) <= received-updated <= FRESHNESS
            and received < kickoff):
        issues.append("invalid_quote_timing")
    if "provider_kickoff" in quote:
        provider_kickoff = timestamp(quote["provider_kickoff"])
        if not same_kickoff_minute(kickoff, provider_kickoff):
            issues.append("provider_kickoff_mismatch")
        elif received and received >= provider_kickoff:
            issues.append("received_after_provider_kickoff")
    if "fixture_id" in quote and quote["fixture_id"] != row.get("fixture_id"):
        issues.append("fixture_mismatch")
    if spec and (("side" in quote and quote["side"] != spec[1])
                 or ("line" in quote and quote["line"] != spec[2])):
        issues.append("side_or_line_mismatch")
    return issues


def archive_report(journal):
    by_market = defaultdict(Counter)
    rejected = Counter()
    for row in journal.values():
        quote = row.get("priced_forecast")
        if not isinstance(quote, dict):
            continue
        counts = by_market[row["market"]]
        counts["observed"] += 1
        issues = stored_quote_issues(row, quote)
        if issues:
            rejected.update(issues)
            counts["inconsistent"] += 1
        else:
            counts["consistent_metadata"] += 1
        if not {"side", "line", "fixture_id", "provider_kickoff"} <= quote.keys():
            counts["incomplete_exact_line_evidence"] += 1
    return {"markets": by_market, "issues": rejected}


def diagnostics_report(payload):
    counts = defaultdict(Counter)
    for item in payload.get("summary", {}).get("alternate_bookmakers", []):
        label = f"{item['bookmaker']}:{item['key']}"
        counts[label]["checked"] += 1
        counts[label]["reported_exact"] += int(item["exact"] is True)
        for reason in set(item.get("reasons", [])):
            counts[label][reason] += 1
    return counts


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("kind", choices=("archive", "diagnostics"))
    parser.add_argument("json_file", type=Path)
    args = parser.parse_args()
    content = json.loads(args.json_file.read_text())
    print(json.dumps((archive_report if args.kind == "archive" else diagnostics_report)(content),
                     indent=2, ensure_ascii=False))
