"""Replay a saved V33.2 snapshot and inspect static CSV coverage without network."""
from argparse import ArgumentParser
from collections import Counter
import csv
from datetime import datetime
from io import TextIOWrapper
import json
from pathlib import Path
import sys
import tarfile

MARKET = "ЖК ТБ 3.5"
CORNERS = "Угловые ТБ 8.5"


def members(archive, league, kind):
    suffix = f"/data/{league}/{kind}_2627.csv"
    matching = [m for m in archive.getmembers() if m.isfile() and m.name.endswith(suffix)]
    if len(matching) != 1:
        return []
    with TextIOWrapper(archive.extractfile(matching[0]), encoding="utf-8-sig") as file:
        return list(csv.DictReader(file))


def identity(row):
    return (row["date"], row["home"], row["away"])


def audit(snapshot, cards_artifact, archive_path):
    from cards import pair
    from commands import future_kickoff, reconcile, rejection_reasons, shortlist_candidates
    from corners import LEAGUES, unique_result_rows, unique_fixture_rows, valid_future_fixture

    now = datetime.fromisoformat(snapshot["created"])
    selected, _, markets = shortlist_candidates(snapshot, now)
    details = []
    for row in reconcile(snapshot["rows"]):
        if row["market"] not in (MARKET, CORNERS):
            continue
        details.append({**{k: row.get(k) for k in ("league", "date", "home", "away", "kickoff", "market", "p", "sample", "selected")},
                        "future_with_time": bool(future_kickoff(row, now)),
                        "reasons": rejection_reasons(row, snapshot, now)})
    published = {identity(row): row for row in cards_artifact["picks"]["1"]}
    unmodeled = []
    coverage = {}
    with tarfile.open(archive_path, "r:*") as archive:
        for league in LEAGUES:
            history = [row for row in unique_result_rows(members(archive, league, "results"))
                       if row.get("date") and row["date"] < str(now.date())]
            usable = [row for row in history if pair(row, "yellow") is not None]
            teams = Counter(team for row in usable for team in (row["home"], row["away"]))
            n = cards_artifact["coverage"].get(league, [None])[0]
            coverage[league] = {
                "run_usable": n,
                "archive_history": len(history), "archive_usable_yellow": len(usable),
                "archive_yellow_pct": round(100*len(usable)/len(history), 2) if history else None,
                "archive_has_red": sum(pair(row, "red") is not None for row in usable),
                "archive_yellow_provider_counts": Counter(row.get("source") for row in usable),
            }
            seen = {identity(row) for row in usable}
            for row in unique_fixture_rows(members(archive, league, "fixtures")):
                if not valid_future_fixture(row, now.date(), seen) or identity(row) in published:
                    continue
                reason = "league_lt_30" if len(usable) < 30 else (
                    "team_lt_6" if min(teams[row["home"]], teams[row["away"]]) < 6 else "not_in_saved_run")
                unmodeled.append({"league": league, "fixture": identity(row), "archive_reason": reason})
    return {"created": snapshot["created"], "coverage": coverage,
            "strict": {market: dict(markets.get(market, {})) for market in (MARKET, CORNERS)},
            "details": details, "archive_fixtures_without_saved_prediction": unmodeled,
            "strict_selected_total": len(selected)}


if __name__ == "__main__":
    parser = ArgumentParser(description=__doc__)
    for argument in ("production_tree", "snapshot", "cards_artifact", "archive"):
        parser.add_argument(argument, type=Path)
    args = parser.parse_args()
    sys.path.insert(0, str(args.production_tree.resolve()))
    print(json.dumps(audit(json.loads(args.snapshot.read_text()), json.loads(args.cards_artifact.read_text()),
                           args.archive), ensure_ascii=False, indent=2))
