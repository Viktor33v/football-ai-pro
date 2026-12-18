"""Read-only product adapters for sanitized synthetic event counts. No IO or clients."""
from dataclasses import dataclass
from decimal import Decimal
from math import exp, expm1, fsum, isfinite
from types import MappingProxyType

from benchmark import parse
from numeric import distribution_inputs
from offline import isolated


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
        return cls.from_row(read_row(raw))

    @classmethod
    def from_row(cls, row):
        if type(row) is dict and "schema" in row:
            row = project(row)
        if type(row) is not dict or row.keys() != cls.__annotations__.keys():
            raise ValueError("snapshot_schema")
        if any(type(v) not in (int, float) or not 0 <= v <= 30 or not isfinite(v)
               for v in row.values()):
            raise ValueError("snapshot_rate")
        return cls(**{k:0.0 if v == 0 else v for k,v in row.items()})


def read_row(raw):
    if type(raw) is str:
        raw = raw.encode("utf-8")
    if type(raw) is not bytes or len(raw) > 4096:
        raise ValueError("snapshot_size")
    return parse(raw)


def exact(obj, *keys):
    if type(obj) is not dict or obj.keys() != set(keys):
        raise ValueError("adapter_schema")


def project(row):
    """Map only versioned, synthetic numeric exports. Never accept live payloads."""
    exact(row, "schema", "synthetic", "football", "tactic", "gol")
    if row["schema"] != "shadow.v1" or row["synthetic"] is not True:
        raise ValueError("adapter_source")
    football, tactic, gol = row["football"], row["tactic"], row["gol"]
    exact(football, "home", "away")
    exact(tactic, "corners", "cards")
    exact(tactic["corners"], "expected")
    exact(tactic["cards"], "expected")
    exact(gol, "first", "second")
    return dict(home=football["home"], away=football["away"],
                corners=tactic["corners"]["expected"], cards=tactic["cards"]["expected"],
                first=gol["first"], second=gol["second"])


def export_projection(row):
    """One synthetic fixture, numeric subsets of goals.json and two picks.

    Do not infer goal rates from blended/calibrated probabilities.
    A second-half baseline is absent from this export.
    """
    exact(row, "schema", "synthetic", "rates", "goals", "corners", "cards")
    if row["synthetic"] is not True or row["schema"] != "exports.v1":
        raise ValueError("adapter_source")
    exact(row["rates"], "home", "away", "first", "second")
    exact(row["goals"], "p")
    probs = row["goals"]["p"]
    exact(probs, "0", "2", "3")

    def pick(product,index):
        exact(row[product],"picks")
        picks = row[product]["picks"]
        exact(picks,index)
        group = picks[index]
        if type(group) is not list or len(group) != 1:
            raise ValueError("adapter_count")
        exact(group[0],"p","expected")
        return group[0]

    corners, cards = pick("corners","0"), pick("cards","1")
    rates = dict(row["rates"], corners=corners["expected"],cards=cards["expected"])
    base = dict(first_over05=probs["0"], goals_over25=probs["2"], both_score=probs["3"],
                corners_over85=corners["p"], cards_over35=cards["p"])
    if any(type(p) not in (float, int, Decimal) or not 0 <= p <= 1 for p in base.values()):
        raise ValueError("adapter_probability")
    return rates, base


def poisson_tail(rate, minimum):
    rate = distribution_inputs(rate, minimum)
    if minimum == 0:
        return 1.0
    if rate < minimum:
        # Avoid subtracting two nearly equal numbers when P(X >= k) is tiny.
        term = exp(-rate)
        for count in range(1,minimum+1):
            term *= rate/count
            if not term:
                return 0.0
        terms = [term]
        k = minimum
        while term:
            k += 1
            term *= rate/k
            terms.append(term)
            if term <= 1e-17*terms[0]:
                break
        return fsum(terms)
    term = exp(-rate)
    terms = [term]
    for k in range(1, minimum):
        term *= rate/k
        terms.append(term)
    return max(0.0, 1-fsum(terms))


def football(x):
    independent = expm1(-x.home)*expm1(-x.away)
    # The benchmark's rho is an explicit sensitivity scenario, not a fitted
    # parameter. Outside its admissible range never emit an invalid DC result.
    rho = -0.05
    dc = independent - rho*x.home*x.away*exp(-x.home-x.away)
    return {"goals_over25": poisson_tail(x.home+x.away, 3),
            "both_score": independent or 0.0,
            "both_score_dc_rho_minus_005": dc if max(x.home,x.away) <= 20 else None}


def tactic(x):
    return {"corners_over95": poisson_tail(x.corners, 10),
            "cards_over35": poisson_tail(x.cards, 4)}


def gol(x):
    return {"first_over05": -expm1(-x.first) or 0.0, "second_over05": -expm1(-x.second) or 0.0}


TASKS = MappingProxyType({"football": football, "tactic": tactic, "gol": gol})


@isolated()
def shadow(raw):
    row, base = read_row(raw), None
    if type(row) is dict and row.get("schema") == "exports.v1":
        row, base = export_projection(row)
    snapshot = Snapshot.from_row(row)
    result = {product: fn(snapshot) for product, fn in TASKS.items()}
    if base is not None:
        # Active corner market 0 is over 8.5, not the benchmark's over 9.5.
        result["tactic"]["corners_over85"] = poisson_tail(snapshot.corners, 9)
        estimates = {k:v for group in result.values() for k,v in group.items()}
        result["shadow_minus_input"] = {k:estimates[k]-p for k,p in base.items()}
    return result
