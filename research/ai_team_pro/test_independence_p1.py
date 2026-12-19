"""Independent admission probes with a positive control."""
import random
import unittest
from test_source_independence import _hist_obs, _trusted_verifier
from source_independence import SourceIndependenceEvaluator


def batch(root=lambda s, i: s, shift=False, clone=False):
    rng = random.Random(71)
    rows = []
    for i in range(64):
        y = i % 2
        errors = [rng.random()**3 for _ in range(3)]
        for j, s in enumerate("abc"):
            err = errors[0 if clone and j == 1 else j]
            rows.append(_hist_obs(s, i + (0.01 if shift and j == 1 else 0),
                                  abs(y-err), y, str(i), upstream_id=root(s, i)))
    return rows


def evaluator(rows, **options):
    return SourceIndependenceEvaluator(100, provenance_verifier=_trusted_verifier(rows), **options)


class Admission(unittest.TestCase):
    def test_positive(self):
        rows = batch()
        self.assertEqual(evaluator(rows).evaluate(rows).decision, "ACCEPT")

    def test_immutable(self):
        gate = evaluator(batch(), weights={"a": 1})
        for obj, name in [(gate, "min_effective_n"), (gate.leakage_guard, "cutoff_timestamp"),
                          (gate.provenance_verifier, "verify_content_hash")]:
            with self.assertRaises(AttributeError):
                setattr(obj, name, False)
            with self.assertRaises(AttributeError):
                delattr(obj, name)
        with self.assertRaises(TypeError):
            gate.weights_map["a"] = 0
        with self.assertRaises(AttributeError):
            gate.provenance_verifier._trusted_set.clear()

    def test_dependencies(self):
        for rows, code in [
            (batch(lambda s,i: None), "missing_upstream"),
            (batch(lambda s,i: " A " if s == "b" else s), "shared_upstream"),
            (batch(lambda s,i: "d" if i == 1 else s), "conflicting_upstream"),
            (batch(shift=True), "kickoff_conflict"),
            (batch(clone=True), "dependent_errors"),
            (batch()[:12], "small_shared_sample"),
            (batch()+batch()[:1], "rejected_observations"),
        ]:
            with self.subTest(code=code):
                gate = evaluator(rows)
                report = gate.evaluate(rows)
                self.assertEqual(report.decision, "ABSTAIN")
                self.assertIn(code, report.reasons)
                self.assertEqual(report, gate.evaluate(reversed(rows)))
