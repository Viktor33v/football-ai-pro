"""Run one protected comparison using a fresh snapshot without publishing state."""
import argparse
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

from bookmaker import attach_quotes, current_quote, timestamp
from commands import reasons, rejection_reasons, shortlist_candidates
from priced_audit import capture
from model_versions import VERSION
from reliability26 import baseline_evidence, calibration_summary, reliability

REPORT = Path("odds_diagnostics.json")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("snapshot", type=Path)
    parser.add_argument("--market", choices=("auto", "totals", "btts", "alternate_totals_h1"), default="auto")
    args = parser.parse_args()
    now = datetime.now(timezone.utc)
    snapshot = json.loads(args.snapshot.read_text(encoding="utf-8"))
    created = timestamp(snapshot.get("created"))
    qualified = []
    captured = []
    audit, details = {"status": "stale_snapshot", "credits_charged": 0}, []
    version = snapshot.get("model_version")
    if version != VERSION:
        audit["status"] = "wrong_snapshot_version"
    elif created and timedelta(0) <= now-created <= timedelta(hours=12):
        original = dict(snapshot, rows=[row.copy() for row in snapshot["rows"]])
        previous_quotes = [row.get("bookmaker_quote") for row in snapshot["rows"]]
        attach_quotes(snapshot["rows"], now, diagnostics=audit, details=details, credit_limit=1,
                      quality=lambda row: not reasons(row, snapshot),
                      audit_key=None if args.market == "auto" else args.market)
        # Compare against the same clock after receipt, including expirations.
        checked_at = datetime.now(timezone.utc)
        before, _, markets = shortlist_candidates(original, checked_at)
        after, _, _ = shortlist_candidates(snapshot, checked_at)
        received = [row for row, previous in zip(snapshot["rows"], previous_quotes)
                    if row.get("bookmaker_quote") and row["bookmaker_quote"] != previous]
        for row in received:
            stats = snapshot.get("diagnostics", {}).get(row["market"], {})
            calibration = snapshot.get("calibration", {}).get("markets", {}).get(row["market"])
            reliability_status = reliability(calibration_summary(calibration, 0, 100), stats,
                                             row.get("sample"), created.isoformat(), checked_at)["status"]
            archive_failures = rejection_reasons(row, snapshot, checked_at, quality_failed=(
                not reliability_status.startswith("🟢")
                or not baseline_evidence(stats)["status"].startswith("🟢")
            ))
            entry = {"created": created.isoformat(), "result": None}
            capture(entry, row, checked_at, not archive_failures)
            captured.append({
                **{field: row.get(field) for field in
                   ("fixture_id", "home", "away", "kickoff", "market", "p")},
                "quote": row["bookmaker_quote"],
                "archive_preview": entry.get("priced_forecast"),
                "archive_rejections": archive_failures,
            })
        for key in after.keys()-before.keys():
            row = after[key]
            qualified.append({
                **{field: row.get(field) for field in
                   ("fixture_id", "home", "away", "kickoff", "market", "p", "sample", "schedule")},
                "diagnostics": snapshot.get("diagnostics", {}).get(row["market"], {}),
                "quote": current_quote(row, checked_at),
                "rejections": rejection_reasons(row, snapshot, checked_at),
            })
        qualified.sort(key=lambda row: (row["kickoff"], row["market"], row["home"], row["away"]))
        audit["strict_selection"] = {
            "before": len(before), "after": len(after),
            "newly_qualified": len(after.keys()-before.keys()),
            "quote_only_blockers_before": sum(counts["market_only"] for counts in markets.values()),
            "fresh_quotes_attached": len(received),
        }
    audit["requested_market"] = args.market
    audit["snapshot_version"] = version
    audit["snapshot_created"] = snapshot.get("created")
    REPORT.write_text(json.dumps({"summary": audit, "rejected": details, "newly_qualified": qualified, "captured_quotes": captured}, ensure_ascii=False),
                      encoding="utf-8")


if __name__ == "__main__":
    main()
