"""One named regression per immutable observation from the bcfcaac audit."""
from decimal import Decimal as D
from numeric import decimal_scope
from hashlib import sha256
import json
from pathlib import Path
import unittest

from prematch import audit

HERE = Path(__file__).resolve().parent
ORIGINAL = "e66658a497a53b2f831a119b9912b42b22ae28dcd856c695ad407f24e5f5707e"
PANEL = "outcomes.example.json"
FEEDS = "feeds.example.json"


def verified(name, digest):
    data = (HERE / name).read_bytes().replace(b"\r\n", b"\n")
    if sha256(data).hexdigest() != digest:
        raise ValueError("audit fixture mismatch")
    return data


DATA = json.loads(verified("audit59.json", ORIGINAL))
CASES = {r["id"]: r for r in DATA["observations"]}
if len(CASES) != 59 or len(DATA["observations"]) != 59:
    raise ValueError("audit case count")
INPUT = {k: verified(k, digest) for k, digest in DATA["fixtures"].items()}


def inputs(name):
    """Start from clean fixtures and replace only the observed numeric/string leaves."""
    values = []
    for file in (PANEL, FEEDS):
        obj = json.loads(INPUT[file])
        for pointer, value in CASES[name]["changes"][file].items():
            parent = obj
            *path, key = pointer[1:].split("/")
            for part in path:
                parent = parent[int(part)] if isinstance(parent, list) else parent[part]
            if key not in parent:
                raise ValueError("unknown field")
            parent[key] = value
        values.append(obj)
    return tuple(values)


def encode(obj):
    return json.dumps(obj, allow_nan=False).encode()


def outcome(name, row, feeds):
    # Derive the new decisions from decimal inputs, not from old float decisions.
    if name.startswith("halves-"):
        rates = feeds["gol"]["rates"]
        with decimal_scope(60):
            short = D(str(min(rates.values())))
            # exp(-max_half) >= exp(-total) * (1 + 0.05 * 1.6 * 1.1)
            if short.exp() < D("1.088"):
                return "half_reference_conflict"
    elif name.startswith("corners-"):
        a = D(str(row["snapshot"]["markets"]["corners_o85"]))
        b = D(str(feeds["tactic"]["corners"]["picks"]["0"][0]["p"]))
        with decimal_scope(60):
            return "feed_deviation" if abs(a-b) > D(".08") else "synthetic_checks_passed"
    elif name == "output-join":
        return "linear_market_conflict"
    return CASES[name]["reason"]


class Audit59(unittest.TestCase):
    pass


def regression(name):
    def check(self):
        row, feeds = inputs(name)
        expected = outcome(name, row, feeds)
        result = audit(encode(row), encode(feeds))
        if expected != "synthetic_checks_passed":
            self.assertEqual(result, {"status": "ABSTAIN", "reason": expected})
            return
        self.assertEqual((result["status"], result["reason"]), ("SHADOW_ONLY", expected))
        ref = result["products"]["reference"]
        a, b = ref["first_o05"], ref["second_o05"]
        self.assertLessEqual(max(a, b), ref["o05"])
        self.assertLessEqual(ref["o05"], a+b)
        self.assertLessEqual(a+b-ref["o05"], ref["o15"])
        for pool in ("linear", "logarithmic"):
            scoring_draw = result[pool]["X"] + ref["o05"] - 1
            self.assertGreaterEqual(scoring_draw, max(0, ref["btts"]-ref["o25"]))
            self.assertLessEqual(scoring_draw, min(ref["btts"], ref["o15"]-ref["o25"]+ref["o35"]))
    return check


for index, case in enumerate(CASES, 1):
    test = regression(case)
    test.__name__ = f"test_{index:02d}_" + case.replace("-", "_").replace("+", "plus")
    setattr(Audit59, test.__name__, test)
