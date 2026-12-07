"""Research-only replay. Uses the known V34 replay, never reports it as independent."""
from argparse import ArgumentParser
import json
from pathlib import Path
from statistics import mean

from audit_btts_v34 import END, confidence, split
from audit_half_v34 import distribution, walk
from btts_v31 import metrics

ROOT = Path(__file__).resolve().parents[1]


def probabilities(row, lock, weight):
    candidate = 1 - distribution(row, "logistic", lock["parameters"])[0]
    return row["reference"] + weight * (candidate-row["reference"])


def select_weight(tune, lock):
    return min((0, .25, .5, .75, 1), key=lambda weight: mean(
        (probabilities(row, lock, weight) - (row["goals"] > 0))**2 for row in tune))


def research(archive, lock):
    _, tune, replay = split(list(walk(archive, END)))
    weight = select_weight(tune, lock)
    groups = {"pooled": replay}
    groups.update({league: [r for r in replay if r["league"] == league]
                   for league in sorted({r["league"] for r in replay})})
    output = {}
    for league, rows in groups.items():
        y = [int(r["goals"] > 0) for r in rows]
        base = [r["reference"] for r in rows]
        predictions = {"reference": base, "league": [1-r["base"][0] for r in rows],
                       "logistic": [probabilities(r, lock, 1) for r in rows],
                       "blend": [probabilities(r, lock, weight) for r in rows]}
        output[league] = {name: metrics(p, y) for name, p in predictions.items()}
        deltas = [(b-actual)**2-(p-actual)**2 for b,p,actual in zip(base,predictions["blend"],y)]
        ci, blocks = confidence(rows, deltas, len(groups))
        output[league]["blend"].update(gain=mean(deltas), ci95=ci, blocks=blocks)
    return {"previously_examined": True, "enabled": False, "tune": len(tune),
            "weight": weight, "metrics": output}


if __name__ == "__main__":
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path)
    args = parser.parse_args()
    lock = json.loads((ROOT/"v34_first_half_lock.json").read_text())
    print(json.dumps(research(json.loads(args.archive.read_text()), lock), indent=2))
