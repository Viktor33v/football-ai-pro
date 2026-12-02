"""Replay BTTS against the repository's historical football-data.org archive."""
import argparse
import json
from datetime import date, datetime, time, timezone
from pathlib import Path

from smart import completed_score, goal_forecasts


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--archive", type=Path, default=Path("state/v28_results.json"))
    parser.add_argument("--as-of", type=date.fromisoformat, required=True)
    parser.add_argument("--team-challengers", action="store_true",
                        help="include experimental team scoring and BTTS frequency models")
    args = parser.parse_args()
    archive = json.loads(args.archive.read_text(encoding="utf-8"))
    now = datetime.combine(args.as_of, time.min, timezone.utc)
    usable = [match for match in archive.values() if match["utcDate"][:10] < str(args.as_of)
              and completed_score(match) is not None]
    _, _, result, _ = goal_forecasts(usable, [], now, team_challengers=args.team_challengers)
    result.update(as_of=str(args.as_of), archived=len(archive), usable=len(usable),
                  source="football-data.org/v4")
    print(json.dumps(result, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
