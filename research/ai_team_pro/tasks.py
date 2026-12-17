"""Read-only product adapters for sanitized synthetic event counts. No IO or clients."""
from dataclasses import dataclass
from math import exp, expm1, fsum, isfinite
from types import MappingProxyType

from benchmark import parse


@dataclass(frozen=True)
class Snapshot:
    home: float
    away: float
    corners: float
    cards: float
    first: float
    second: float

    @classmethod
    def read(cls, raw):
        if type(raw) not in (bytes, str) or len(raw) > 4096:
            raise ValueError("snapshot_size")
        row = parse(raw)
        if type(row) is not dict or row.keys() != cls.__annotations__.keys():
            raise ValueError("snapshot_schema")
        if any(type(v) not in (int, float) or not 0 <= v <= 30 or not isfinite(v)
               for v in row.values()):
            raise ValueError("snapshot_rate")
        return cls(**row)


def poisson_tail(rate, minimum):
    term = exp(-rate)
    terms = [term]
    for k in range(1, minimum):
        term *= rate/k
        terms.append(term)
    return max(0.0, 1-fsum(terms))


def football(x):
    return {"goals_over25": poisson_tail(x.home+x.away, 3),
            "both_score": expm1(-x.home)*expm1(-x.away)}


def tactic(x):
    return {"corners_over95": poisson_tail(x.corners, 10),
            "cards_over35": poisson_tail(x.cards, 4)}


def gol(x):
    return {"first_over05": -expm1(-x.first), "second_over05": -expm1(-x.second)}


TASKS = MappingProxyType({"football": football, "tactic": tactic, "gol": gol})


def shadow(raw):
    snapshot = Snapshot.read(raw)
    return {product: fn(snapshot) for product, fn in TASKS.items()}
