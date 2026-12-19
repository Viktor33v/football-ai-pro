"""Strict single-product inputs for the synthetic V4 integration study."""
from dataclasses import dataclass
from decimal import Decimal

from benchmark import parse
from quality import MAX_AGE, identifier, require, shape, timestamp

LIMIT = 4096


@dataclass(frozen=True)
class Fixture:
    case: str
    league: str
    kickoff_ts: int
    home_id: str
    away_id: str

    @classmethod
    def read(cls, data):
        shape(data, "case", "league", "kickoff_ts", "home_id", "away_id")
        require(data["home_id"] != data["away_id"], "same_team")
        return cls(identifier(data["case"]), identifier(data["league"]),
                   timestamp(data["kickoff_ts"]), identifier(data["home_id"]),
                   identifier(data["away_id"]))


def number(value, upper=1):
    """Reject a lossy conversion before re-encoding a physical measurement."""
    require(type(value) in (int, Decimal) and 0 <= value <= upper, "adapter_number")
    if type(value) is int:
        return value
    converted = float(value)
    require(Decimal(str(converted)) == value, "adapter_precision")
    return converted


def read(raw, schema, *fields):
    require(type(raw) is bytes and len(raw) <= LIMIT, "adapter_size")
    data = parse(raw, parse_float=Decimal)
    shape(data, "schema", "synthetic", "fixture", "feature_cutoff_ts",
          "observed_ts", "available_ts", "values")
    require(data["schema"] == schema and data["synthetic"] is True, "adapter_source")
    match = Fixture.read(data["fixture"])
    latest, observed, available = (timestamp(data[key]) for key in
                                   ("feature_cutoff_ts", "observed_ts", "available_ts"))
    # Latest feature availability must strictly precede observation, even
    # when the provider delivers a correction in the same clock second.
    require(latest < observed <= available < match.kickoff_ts, "adapter_clock")
    require(available - observed <= MAX_AGE, "adapter_stale")
    shape(data["values"], *fields)
    envelope = dict(case=match.case, league=match.league, kickoff_ts=match.kickoff_ts,
                    observed_ts=observed, available_ts=available)
    return match, envelope, data["values"]


def verify_snapshot(raw, schema):
    """Pins from 0ae29b4. No runtime enrollment from files or requests."""
    from shadow_study import digest
    pins = {
        "football.snapshot.v1": "94198aeb06a2d5e75abc5e2867b4562875c50e921d2662c8d18fc44166cd7a17",
        "tactic.snapshot.v1": "6a538476e333ce009b442f652387ecb7dcdc7acdd92bb34ac13646eacf5b13e5",
        "gol.snapshot.v1": "64bba32ed75c3ce638bc0cf26a27d347cccb72373f81328ab231061070a93e09",
    }
    require(digest(parse(raw, parse_float=Decimal)) == pins[schema], "unregistered_adapter")
