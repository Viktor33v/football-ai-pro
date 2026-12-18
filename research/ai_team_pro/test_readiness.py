"""Offline integration acceptance tests. No provider, bot or writable ledger."""
import decimal
from itertools import permutations
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

import benchmark
import crosscheck
import panel
import prematch
from quality import Reject, check_markets, within
from test_audit59 import CASES, encode, inputs, outcome
from test_consistency import half_scan


HERE = Path(__file__).resolve().parent
FAIL_KEYS = {"status", "reason"}


def decisions():
    output = []
    for name in CASES:
        row, feeds = inputs(name)
        expected = outcome(name, row, feeds)
        result = prematch.audit(encode(row), encode(feeds))
        output.append((name, expected, result))
    return output


def hostile():
    # All arithmetic traps enabled, deliberately too little precision/range.
    ctx = decimal.Context(prec=2, rounding=decimal.ROUND_FLOOR,
                          Emin=-2, Emax=2, clamp=1, capitals=0)
    for key in ctx.traps:
        ctx.traps[key] = True
    ctx.clear_flags()
    return decimal.localcontext(ctx)


class Context(unittest.TestCase):
    def test_independent_reference(self):
        original = crosscheck.conditional()
        with hostile() as outer:
            try:
                actual = crosscheck.conditional()
            except decimal.DecimalException as exc:
                self.fail("inherited arithmetic trap: " + type(exc).__name__)
            self.assertEqual(actual, original)
            self.assertFalse(any(outer.flags.values()))

    def test_hostile_context(self):
        clean, grid = decisions(), list(half_scan())
        with hostile() as outer:
            self.assertEqual(clean, decisions())
            self.assertEqual(grid, list(half_scan()))
            self.assertFalse(any(outer.flags.values()))
            self.assertEqual(outer.prec, 2)
            self.assertEqual(outer.rounding, decimal.ROUND_FLOOR)

    def test_rounding_modes(self):
        modes = (decimal.ROUND_UP, decimal.ROUND_DOWN, decimal.ROUND_CEILING,
                 decimal.ROUND_FLOOR, decimal.ROUND_HALF_UP, decimal.ROUND_HALF_DOWN,
                 decimal.ROUND_HALF_EVEN, decimal.ROUND_05UP)
        clean = crosscheck.conditional()
        for mode in modes:
            with decimal.localcontext() as ctx:
                ctx.prec, ctx.rounding = 1, mode
                self.assertEqual(clean, crosscheck.conditional())
                self.assertTrue(within(.08, decimal.Decimal(".66"), decimal.Decimal(".58")))
                self.assertFalse(within(.08, decimal.Decimal(".66000000000000000001"),
                                        decimal.Decimal(".58")))


class Boundaries(unittest.TestCase):
    def legacy_guard(self, probabilities, reason):
        # The JSON guard can mask a missing constraint inside evaluate().
        row = json.loads((HERE / "panel.example.json").read_bytes())
        for r,p in zip(row["responses"], probabilities):
            r["probability"] = p
        self.assertEqual(panel.decide(encode(row)), dict(status="ABSTAIN", reason=reason))
        with self.assertRaisesRegex(Reject, "^"+reason+"$"):
            panel.evaluate(row)

    def test_inner_spread(self):
        self.legacy_guard((.49,.58,.51), "disagreement")

    def test_inner_reference(self):
        self.legacy_guard((.63,.63,.63), "reference_conflict")

    def test_panel_wire(self):
        row,_ = inputs("base")
        for r,p in zip(row["responses"], (.44,.48,.52)):
            r["probabilities"] = {"1":p, "X":.26, "2":round(.74-p,2)}
        self.assertEqual(panel.decide(encode(row))["status"], "SHADOW_ONLY")
        raw = encode(row).replace(b'"1": 0.52, "X": 0.26, "2": 0.22',
                                  b'"1": 0.5200000000000000001, "X": 0.26, "2": 0.2199999999999999999',1)
        self.assertNotEqual(raw, encode(row))
        self.assertEqual(panel.decide(raw), dict(status="ABSTAIN",reason="disagreement"))

    def test_legacy_wire(self):
        row = json.loads((HERE / "panel.example.json").read_bytes())
        for r,p in zip(row["responses"], (.48,.54,.56)):
            r["probability"] = p
        self.assertEqual(panel.decide(encode(row))["status"], "SHADOW_ONLY")
        bad = encode(row).replace(b'"probability": 0.56', b'"probability": 0.5600000000000000001')
        self.assertEqual(panel.decide(bad), dict(status="ABSTAIN",reason="disagreement"))

    def test_all_hundredths(self):
        for n in range(93):
            for step in (-1,0,1):
                first = decimal.Decimal(str(n/100))
                last = decimal.Decimal(str(((n+8)*10**6+step)/10**8))
                self.assertEqual(within(.08, first, last), step <= 0)

    def test_all_18_market_fields(self):
        row,_ = inputs("base")
        fields = row["snapshot"]["markets"]
        self.assertEqual(len(fields), 18)
        for k in fields:
            bad = dict(fields)
            del bad[k]
            with self.assertRaises(Reject):
                check_markets(bad)
            with self.assertRaisesRegex(ValueError, "^schema$" if k == "1X2" else "^probability$"):
                check_markets(dict(fields, **{k:True}))
            damaged = dict(row, snapshot=dict(row["snapshot"], markets=dict(fields, **{k:True})))
            self.assertEqual(panel.decide(encode(damaged)), dict(status="ABSTAIN",
                             reason="schema" if k == "1X2" else "invalid_input"))
        for low,high in (("corners_o85","corners_o95"),("cards_o35","cards_o45")):
            check_markets(dict(fields, **{low:.5, high:.5000005}))
            with self.assertRaises(Reject):
                check_markets(dict(fields, **{low:.5, high:.500000501}))

    def test_benchmark(self):
        matrix = benchmark.reference()
        self.assertEqual(len(matrix),20)
        for independent in (crosscheck.conditional(),crosscheck.difference()):
            self.assertEqual(independent.keys(),matrix.keys())
            for market in matrix:
                self.assertLess(abs(float(independent[market])-matrix[market]),1e-14)
        for residual in benchmark.identities(matrix):
            self.assertLess(abs(residual),1e-14)


class Channels(unittest.TestCase):
    def test_output_contract(self):
        for name,expected,out in decisions():
            self.assertEqual(out["reason"],expected,name)
            if out["status"] == "ABSTAIN":
                self.assertEqual(set(out),FAIL_KEYS,name)
                continue
            self.assertEqual(out["status"],"SHADOW_ONLY")
            self.assertEqual(set(out), {"status","reason","synthetic","market","product",
                             "reference","linear","logarithmic","unique_count","duplicates_count",
                             "sample","weights","effective_sample","max_abs_brier_correlation","products"})
            self.assertEqual(set(out["products"]),{"reference","input","difference"})
            self.assertEqual(set(out["products"]["reference"]),
                             {"o05","o15","o25","o35","btts","first_o05","second_o05",
                              "cards_o35","cards_o45","corners_o85","corners_o95"})

    def test_cli_closed(self):
        with tempfile.TemporaryDirectory() as folder:
            a,b = Path(folder)/"panel.json",Path(folder)/"feeds.json"
            for name in ("output-join","halves-second-02","corners-58-+1","late-feed","bad"):
                row,feeds = inputs("base" if name=="bad" else name)
                a.write_bytes(encode(row))
                b.write_bytes(b'{"note":"do_not_echo"}' if name=="bad" else encode(feeds))
                proc = subprocess.run([sys.executable,"-B","-S","prematch.py",str(a),str(b)],
                                      cwd=HERE, capture_output=True, timeout=10, check=True)
                self.assertEqual(proc.stderr,b"")
                out = json.loads(proc.stdout)
                expected = "schema" if name=="bad" else outcome(name,row,feeds)
                self.assertEqual(out,dict(status="ABSTAIN",reason=expected))

    def test_rejection_never_returns_a_partial_prediction(self):
        for name in ("late-feed","output-join","halves-first-00","corners-58-+1"):
            row,feeds = inputs(name)
            expected = dict(status="ABSTAIN",reason=outcome(name,row,feeds))
            for order in permutations(row["responses"]):
                self.assertEqual(prematch.audit(encode(dict(row,responses=order)),encode(feeds)),
                                 expected)
