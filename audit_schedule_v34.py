"""Capture permitted fixture feeds once and replay them against either checkout."""
from argparse import ArgumentParser
from collections import Counter
from datetime import datetime, timezone
import json
from pathlib import Path
from time import sleep
from urllib.error import HTTPError

import schedule
import schedule_public


def fixtures_from(snapshot):
    unique = {}
    for row in sorted(snapshot["rows"], key=lambda r: r.get("group") != "goals"):
        if not all(row.get(k) for k in ("fixture_id", "competition", "kickoff")):
            continue
        match = dict(id=int(row["fixture_id"]), status="TIMED", utcDate=row["kickoff"],
                     competition={"code": row["competition"]})
        for side in ("home", "away"):
            match[side+"Team"] = {"name": row[side], "shortName": row.get(side+"_short")}
        previous = unique.setdefault(match["id"], match)
        if (datetime.fromisoformat(previous["utcDate"]) != datetime.fromisoformat(match["utcDate"])
                or previous["competition"] != match["competition"]):
            raise ValueError(f"Inconsistent primary fixture {match['id']}")
    return list(unique.values())


def run(snapshot, feeds, capture=False):
    matches = fixtures_from(snapshot)
    now = datetime.fromisoformat(snapshot["created"])

    def reader(source, fetch, delay):
        def read(*args):
            requests = feeds.setdefault(source, {})
            key = "|".join(map(str, args))
            if key not in requests:
                if not capture:
                    raise ValueError("Request missing from capture")
                if any(entry.get("error") == 429 for entry in requests.values()):
                    raise HTTPError(source, 429, "Quota exhausted", {}, None)
                if requests:
                    sleep(delay)
                try:
                    requests[key] = {"payload": fetch(*args)}
                except HTTPError as error:
                    requests[key] = {"error": error.code}
                except (OSError, ValueError) as error:
                    requests[key] = {"error": type(error).__name__}
            entry = requests[key]
            if "error" in entry:
                if isinstance(entry["error"], int):
                    raise HTTPError(source, entry["error"], "HTTP error", {}, None)
                raise ValueError(entry["error"])
            return entry["payload"]
        return read

    openliga = reader("OpenLigaDB", schedule.fetch_openliga, 2.1)
    sportsdb = reader("TheSportsDB", schedule.fetch_sportsdb, 2.1)
    public = reader("SportsEvents24", schedule_public.fetch, 6.1)

    def verify(fixtures):
        fixtures = list(fixtures)
        # Capture all relevant requests once, including those skipped after a veto.
        if capture:
            schedule.verify_openliga(fixtures, openliga)
            schedule.verify_sportsdb(fixtures, sportsdb)
            schedule_public.verify_public(fixtures, public)
        return schedule.verify_independently(
            fixtures, espn=lambda _: {m["id"]: {"status": "not_found"} for m, _ in fixtures},
            openliga=lambda items: schedule.verify_openliga(items, openliga),
            sportsdb=lambda items: schedule.verify_sportsdb(items, sportsdb),
            public=lambda items: schedule_public.verify_public(items, public),
            soccer=lambda _: {})

    active, evidence, blocked = schedule.screen_fixtures(matches, now, verify)
    return dict(sample=len(matches), active=len(active), blocked=len(blocked),
                as_of=datetime.now(timezone.utc).isoformat(),
                statuses=Counter(e["status"] for e in evidence.values()),
                evidence=evidence)


if __name__ == "__main__":
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("snapshot", type=Path)
    parser.add_argument("feeds", type=Path)
    parser.add_argument("--capture", action="store_true")
    args = parser.parse_args()
    data = {} if args.capture else json.loads(args.feeds.read_text())
    report = run(json.loads(args.snapshot.read_text()), data, args.capture)
    if args.capture:
        args.feeds.write_text(json.dumps(data))
    print(json.dumps(report, ensure_ascii=False, indent=2))
