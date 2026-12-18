"""Independent score enumeration, numerical oracles and feed-specific regressions."""
from decimal import Decimal, localcontext
from itertools import combinations_with_replacement, product
import json
from pathlib import Path
import unittest
from unittest.mock import patch

import panel
import prematch
from quality import Reject, check_markets
from transport import Stop

HERE = Path(__file__).resolve().parent
PANEL = (HERE / "outcomes.example.json").read_bytes()
FEEDS = (HERE / "feeds.example.json").read_bytes()


def encode(row):
    return json.dumps(row).encode()


def oracle():
    """Direct decimal score grid and count masses, independent of tasks/benchmark."""
    with localcontext() as ctx:
        ctx.prec = 56
        def masses(rate):
            rate = Decimal(rate)
            p = [(-rate).exp()]
            for i in range(1, 112):
                p.append(p[-1] * rate / i)
            return p

        h, a = masses("1.6"), masses("1.1")
        tau = {(0, 0): "1.088", (0, 1): "0.92", (1, 0): "0.945", (1, 1): "1.05"}
        grid = {(i, j): pi * pj * Decimal(tau.get((i, j), 1))
                for i, pi in enumerate(h[:56]) for j, pj in enumerate(a[:56])}
        out = {"o%d5" % k: sum(p for (i, j), p in grid.items() if i+j > k)
               for k in range(4)}
        out["btts"] = sum(p for (i, j), p in grid.items() if i and j)
        for key, rate, minimum in (("corners_o85", "9.5", 9), ("corners_o95", "9.5", 10),
                                   ("cards_o35", "3.2", 4), ("cards_o45", "3.2", 5),
                                   ("first_o05", "1.15", 1), ("second_o05", "1.55", 1)):
            out[key] = sum(masses(rate)[minimum:])
        return out


def feasible_counts(n):
    # Enumerate scores, not inequalities. Four goals suffice for all classes
    # of scorelines induced by O0.5 .. O3.5, draw and both teams scoring.
    types = {(min(i+j, 4), int(i == j), int(i*j > 0)) for i, j in product(range(5), repeat=2)}
    return {tuple(sorted(t for t, _, _ in sample)) +
            (sum(d for _, d, _ in sample), sum(b for _, _, b in sample))
            for sample in combinations_with_replacement(types, n)}


class ScoreLogic(unittest.TestCase):
    def test_impossible_panels(self):
        for updates in (dict(btts=.73, no_btts=.27), dict(o15=.75, o25=.72, u25=.28, o35=.02)):
            row = json.loads(PANEL)
            row["snapshot"]["markets"].update(updates)
            self.assertEqual(panel.decide(encode(row)), {"status":"ABSTAIN", "reason":"market_bound"})

    def test_complete_quarter_grid(self):
        n = 4
        feasible = feasible_counts(n)
        m = json.loads(PANEL)["snapshot"]["markets"]
        # Assign every non-draw to the home team and all goals to the first half.
        # Neither operation changes the five properties being tested.
        for totals in combinations_with_replacement(range(5), n):
            for i in range(4):
                m["o%d5" % i] = sum(g > i for g in totals) / n
            m.update(u25=1-m["o25"], first_o05=m["o05"], second_o05=0)
            for draws, both in product(range(n+1), repeat=2):
                x, b = draws/n, both/n
                m.update({"1X2":{"1":1-x, "X":x, "2":0}, "1X":1, "X2":x, "12":1-x,
                          "dnb_push":x, "btts":b, "no_btts":1-b})
                try:
                    check_markets(m)
                    accepted = True
                except Reject as exc:
                    self.assertEqual(str(exc), "market_bound")
                    accepted = False
                key = totals + (draws, both)
                self.assertEqual(accepted, key in feasible, key)

    def test_draw_limits(self):
        m = json.loads(PANEL)["snapshot"]["markets"]
        # P(scoring draw)=.187, P(T>=3)=.506
        for offset in (0, 4.9e-7, 5.1e-7):
            for update in (dict(btts=.693+offset, no_btts=.307-offset),
                           dict(o15=.673, o35=.02-offset)):
                if offset <= 5e-7:
                    check_markets(dict(m, **update))
                else:
                    with self.assertRaisesRegex(Reject, "market_bound"):
                        check_markets(dict(m, **update))


class Feeds(unittest.TestCase):
    def setUp(self):
        self.row = json.loads(PANEL)
        self.feeds = json.loads(FEEDS)
        self.snapshot = self.row["snapshot"]
        self.products = [self.feeds[k] for k in ("football", "tactic", "gol")]
        self.f, self.t, self.g = self.products

    def run_check(self):
        return prematch.audit(encode(self.row), encode(self.feeds))

    def reject(self, why):
        self.assertEqual(self.run_check(), {"status":"ABSTAIN", "reason":why})

    def test_reference(self):
        result = self.run_check()
        self.assertEqual(result["status"], "SHADOW_ONLY")
        products = result.pop("products")
        self.assertEqual(result, panel.decide(PANEL))
        expected = oracle()
        self.assertEqual(products["reference"].keys(), expected.keys())
        for k, value in expected.items():
            self.assertAlmostEqual(products["reference"][k], float(value), delta=1e-14)
        self.assertEqual(products["input"], dict(o25=.5, btts=.53, corners_o85=.6,
                                                  cards_o35=.4, first_o05=.68))
        for k, p in products["input"].items():
            self.assertAlmostEqual(products["difference"][k], float(expected[k])-p, delta=1e-14)

    def test_existing_export_contract(self):
        export = prematch._project(self.feeds, self.row)
        self.assertEqual(export, json.loads((HERE / "exports.example.json").read_bytes()))

    def test_panel_refusal_is_final(self):
        self.row["responses"][0]["confidence"] = .01
        self.reject("low_confidence")
        self.feeds.clear()
        self.reject("low_confidence")

    def test_identity_rejection_propagates(self):
        a, b, _ = self.row["responses"]
        a["source_id"] = b["source_id"]
        self.reject("untrusted_source")

    def test_no_legacy_fallback(self):
        self.row = json.loads((HERE / "panel.example.json").read_bytes())
        self.reject("panel_version")

    def test_source(self):
        for key, value in (("synthetic", False), ("synthetic", 1), ("schema", "exports.v1")):
            with patch.dict(self.feeds, {key:value}):
                self.reject("synthetic_only")

    def test_scope(self):
        for src in self.products:
            for key, val in (("case", "sim-wrong"), ("league", "sim-other"),
                             ("kickoff_ts", self.row["kickoff_ts"]+1)):
                with patch.dict(src, {key:val}):
                    self.reject("feed_scope")

    def test_exact_version_and_fields(self):
        for k in ("football", "tactic", "gol"):
            with patch.dict(self.feeds):
                del self.feeds[k]
                self.reject("schema")
        for src in self.products:
            with patch.dict(src, final_score="1-0"):
                self.reject("schema")
        self.f["rates"]["first"] = 1.15
        self.reject("schema")

    def test_revision_after_snapshot(self):
        for src in self.products:
            t = self.snapshot["observed_ts"]
            for late in (t, t+1, self.snapshot["available_ts"], self.row["decision_ts"]-1):
                with patch.dict(src, available_ts=late):
                    self.reject("late_feed")
            with patch.dict(src, available_ts=t-1):
                self.assertEqual(self.run_check()["status"], "SHADOW_ONLY")

    def test_future_and_reversed(self):
        for src in self.products:
            with patch.dict(src, available_ts=self.row["decision_ts"]):
                self.reject("future_data")
            with patch.dict(src, observed_ts=src["available_ts"]+1):
                self.reject("time_order")

    def test_feed_age(self):
        for src in self.products:
            with patch.dict(src, observed_ts=self.row["decision_ts"]-3600):
                self.assertEqual(self.run_check()["status"], "SHADOW_ONLY")
                src["observed_ts"] -= 1
                self.reject("stale")

    def test_time_types(self):
        for src in self.products:
            for key in ("observed_ts", "available_ts", "kickoff_ts"):
                with patch.dict(src, {key:float(src[key])}):
                    self.reject("timestamp")

    def test_corner_line(self):
        self.t["corners"]["picks"]["0"][0]["p"] = .478
        self.reject("feed_deviation")
        self.t["corners"]["picks"] = {"1":[{"expected":9.5, "p":.478}]}
        self.reject("invalid_input")

    def test_joint_replacement(self):
        # Both numbers pass the independent tolerance. As a pair O9.5 exceeds O8.5.
        self.snapshot["markets"]["corners_o95"] = .55
        self.t["corners"]["picks"]["0"][0]["p"] = .54
        self.reject("market_bound")

    def test_compare_all_three_values(self):
        self.snapshot["markets"]["cards_o35"] = .45
        self.t["cards"]["picks"]["1"][0]["p"] = .34
        self.reject("feed_deviation")

    def test_all_reference_lines(self):
        changes = [dict(o05=.84), dict(o15=.66), dict(o25=.41, u25=.59), dict(o35=.19),
                   dict(btts=.45, no_btts=.55), dict(first_o05=.58), dict(second_o05=.69),
                   dict(corners_o85=.71), dict(corners_o95=.38), dict(cards_o35=.49),
                   dict(cards_o45=.12)]
        for updates in changes:
            with self.subTest(updates), patch.dict(self.snapshot["markets"], updates):
                self.reject("feed_deviation")

    def test_rates(self):
        with patch.dict(self.f["rates"], home=1.1, away=1.6):
            self.reject("feed_rate")
        self.g["rates"]["first"] += .01
        self.reject("half_rates")

    def test_limits_and_malformed_inputs(self):
        self.assertEqual(prematch.audit(PANEL, FEEDS.ljust(4096))["status"], "SHADOW_ONLY")
        for raw in (FEEDS.ljust(4097), FEEDS.decode(), None):
            self.assertEqual(prematch.audit(PANEL, raw), {"status":"ABSTAIN", "reason":"size"})
        for raw in (b'{"x":1,"x":2}', b'{"x":NaN}', b'{"x":1e999}', b'\xff', FEEDS[:-3]):
            self.assertEqual(prematch.audit(PANEL, raw), {"status":"ABSTAIN", "reason":"invalid_input"})

    def test_numbers(self):
        for bad in (True, -1, 1.01, 10**400, "0.6", None):
            self.g["goals"]["p"]["0"] = bad
            self.reject("invalid_input")
        self.g["goals"]["p"]["0"] = .68
        self.t["cards"]["picks"]["1"][0]["expected"] = 10**400
        self.reject("invalid_input")

    def test_guard_spans_adapter(self):
        import socket
        with patch.object(prematch, "_project", side_effect=lambda *_: socket.socket()):
            with self.assertRaisesRegex(Stop, "offline_io_denied"):
                self.run_check()
