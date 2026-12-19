"""Fixed evidence for the offline experiment. Nothing is enrolled from a request."""
from decimal import Decimal
from hashlib import sha256
import json
from pathlib import Path

from benchmark import parse
from quality import require
from registry import MODELS, SYNTHETIC_SOURCES

STUDY_SHA256 = "01f138e7a35c10b5070dca2260c23e88d03c1f89228c6500a91e2e8e11aa526e"


def digest(value):
    # Decimal.as_integer_ratio is exact and independent of the caller's context.
    # V4 has already validated the types before any untrusted row is fingerprinted.
    def ratio(d):
        return {"decimal_ratio": d.as_integer_ratio()}
    return sha256(json.dumps(value, default=ratio, sort_keys=True,
                             separators=(",", ":"), allow_nan=False).encode()).hexdigest()


def load_study():
    path = Path(__file__).with_name("shadow_study.json")
    require(path.is_file() and not path.is_symlink(), "study_file")
    data = path.read_bytes().replace(b"\r\n", b"\n")
    require(sha256(data).hexdigest() == STUDY_SHA256, "study_checksum")
    return parse(data)


def identity(row):
    return tuple(row[k].strip().lower() for k in ("source_id", "origin_trace", "request_id"))


def receipt(row):
    return digest([identity(row), row["predicted_ts"], row["available_ts"],
                   row["confidence"], row["probabilities"]])


def verify(raw, fixture):
    """Verify a successful V4 panel against a *separate*, frozen control."""
    study = load_study()
    row = parse(raw, parse_float=Decimal)
    require(study["fixture"] == vars(fixture) and row["decision_ts"] == study["decision_ts"],
            "unregistered_fixture")
    require(row["snapshot"]["available_ts"] < min(r["predicted_ts"] for r in row["responses"]),
            "ambiguous_snapshot_time")
    holdout = sorted(row["holdout"], key=lambda o: o["id"])
    # V4 has no team IDs in history. Only the pinned one-game-per-slot
    # cohort is supported. Ambiguous slots must never increase sample size.
    slots = {(o["league"], o["kickoff_ts"]) for o in holdout}
    require(len(slots) == len(holdout), "duplicate_history")
    require(digest(holdout) == study["cohort"], "unregistered_cohort")
    require(digest(row["snapshot"]) == study["snapshot"], "unregistered_snapshot")
    sources = study["sources"]
    require(set(sources) == set(MODELS), "study_registry")
    roots = {v["upstream"] for v in sources.values()}
    require(len(roots) == len(MODELS) and all(roots), "shared_upstream")

    # Match a complete, pre-recorded trial. No alias, permutation or hybrid
    # of deliveries from two different trials can supply a new vote.
    for member in row["responses"]:
        mid = member["model"]
        require(identity(member)[0] == SYNTHETIC_SOURCES[mid], "study_source")
        require(digest(member["history"]) == sources[mid]["history"], "unregistered_history")
    deliveries = {}
    for member in row["responses"]:
        mid = member["model"]
        proof = receipt(member)
        require(deliveries.setdefault(mid, proof) == proof, "unregistered_delivery")
    require(deliveries in study["trials"], "unregistered_delivery")
    return digest([fixture.league, fixture.case, fixture.home_id, fixture.away_id, "1X2"])
