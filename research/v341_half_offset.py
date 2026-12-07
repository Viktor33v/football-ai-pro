"""Retrospective calibration experiment; no production or frozen-cohort changes."""
from argparse import ArgumentParser
import json
from math import exp
from pathlib import Path
from statistics import mean

from audit_btts_v34 import END, confidence, logit, split
from audit_half_v34 import distribution, walk
from btts_v31 import metrics

OFFSETS = (0., -.05, .05, -.10, .10, -.15, .15, -.20, .20)
CUTOFF = .75


def adjust(p, offset):
    return p if offset == 0 else 1/(1+exp(-logit(p)-offset))


def research(archive, lock):
    _, tune, replay = split(list(walk(archive, END)))
    offset = min(OFFSETS, key=lambda z: mean(
        (adjust(r["reference"], z)-(r["goals"] > 0))**2 for r in tune))
    actual = [int(r["goals"] > 0) for r in replay]
    before = [r["reference"] for r in replay]
    after = [adjust(p, offset) for p in before]

    def score(probabilities):
        subset = [y for p, y in zip(probabilities, actual) if p >= CUTOFF]
        return dict(metrics(probabilities, actual), selected=len(subset), wins=sum(subset))

    deltas = [(p-y)**2-(q-y)**2 for p,q,y in zip(before,after,actual)]
    interval, blocks = confidence(replay, deltas, 1, width=14)
    logistic = [1-distribution(r, "logistic", lock["parameters"])[0] for r in replay]
    return dict(logistic=score(logistic), active=False, previously_examined=True, tune=len(tune), offset=offset,
                threshold=CUTOFF, before=score(before), after=score(after), brier_gain=mean(deltas),
                ci95=interval, blocks=blocks)


if __name__ == "__main__":
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path)
    args = parser.parse_args()
    lock = json.loads((Path(__file__).resolve().parents[1]/"v34_first_half_lock.json").read_text())
    print(json.dumps(research(json.loads(args.archive.read_text()), lock), indent=2))
