"""Run one protected comparison using a fresh snapshot without publishing state."""
import argparse
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

from bookmaker import attach_quotes, timestamp

REPORT = Path("odds_diagnostics.json")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("snapshot", type=Path)
    args = parser.parse_args()
    now = datetime.now(timezone.utc)
    snapshot = json.loads(args.snapshot.read_text(encoding="utf-8"))
    created = timestamp(snapshot.get("created"))
    audit, details = {"status": "stale_snapshot", "credits_charged": 0}, []
    if created and timedelta(0) <= now-created <= timedelta(hours=12):
        attach_quotes(snapshot["rows"], now, diagnostics=audit, details=details)
    REPORT.write_text(json.dumps({"summary": audit, "rejected": details}, ensure_ascii=False),
                      encoding="utf-8")


if __name__ == "__main__":
    main()
