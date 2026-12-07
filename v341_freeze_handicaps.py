"""Reproduce Elo + form from the original OpenFootball training seasons only."""
from argparse import ArgumentParser
from datetime import date
from hashlib import sha256
from pathlib import Path
import json
import subprocess

from v341_handicaps import LEAGUES, TRAIN_END, fit_elo_form, rows_for

SOURCE = "e0819dc1af0f2e38c95e7c402529725d16316b71"


def freeze(repo, previous):
    games, hashes = [], {}
    for year in range(2014, int(TRAIN_END[:4])):
        season = f"{year}-{(year+1)%100:02d}"
        for league in sorted(LEAGUES.values()):
            name = f"{season}/{league}.json"
            raw = subprocess.check_output(["git", "-C", str(repo), "show", f"{SOURCE}:{name}"])
            hashes[name] = sha256(raw).hexdigest()
            for row in json.loads(raw)["matches"]:
                score = row.get("score") or {}
                full = score.get("ft") if isinstance(score, dict) else score
                half = score.get("ht") if isinstance(score, dict) else None
                if not full:
                    continue
                if full == [0, 0] and half is None:
                    half = [0, 0]
                if half is not None:
                    games.append((date.fromisoformat(row["date"]), season, league,
                                  row["team1"], row["team2"], full, half))
    train = list(rows_for(sorted(games)))
    if len(train) != 12952:
        raise ValueError(f"Unexpected training sample count {len(train)}")
    return dict(previous, state="frozen", schema="v341-handicap-v1",
                training_revision=SOURCE, training_ends_before_season=TRAIN_END,
                training_rows=len(train), training_inputs_sha256=hashes,
                elo_form_fitted_coefficients=fit_elo_form(train))


if __name__ == "__main__":
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("openfootball", type=Path)
    args = parser.parse_args()
    path = Path(__file__).with_name("v341_handicap_research.json")
    result = freeze(args.openfootball, json.loads(path.read_text()))
    print(json.dumps(result, sort_keys=True, indent=2))
