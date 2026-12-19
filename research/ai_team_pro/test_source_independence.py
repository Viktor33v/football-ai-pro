"""Unit & regression tests for AI TEAM PRO V5.3 source_independence module (58 tests)."""

import math
import random
import unittest

from source_independence import (
    LeakageGuard,
    ProvenanceVerifier,
    SourceIndependenceEvaluator,
    SourceObservation,
    compute_effective_n,
    compute_provenance_hash,
    is_psd,
    project_to_valid_correlation_matrix,
)


def _obs(
    source_id: str,
    timestamp: float,
    value: float,
    *,
    match_id: str | None = "m1",
    upstream_id: str | None = None,
    outcome: float | None = None,
    decision_timestamp: float | None = None,
    event_timestamp: float | None = None,
    outcome_timestamp: float | None = None,
    outcome_available_timestamp: float | None = None,
    contains_future_outcome: bool = False,
    tamper_hash: bool = False,
) -> SourceObservation:
    h = compute_provenance_hash(
        source_id,
        timestamp,
        value,
        match_id=match_id,
        upstream_id=upstream_id,
        outcome=outcome,
        decision_timestamp=decision_timestamp,
        event_timestamp=event_timestamp,
        outcome_timestamp=outcome_timestamp,
        outcome_available_timestamp=outcome_available_timestamp,
        contains_future_outcome=contains_future_outcome,
    )
    if tamper_hash:
        h = "0" * 64
    return SourceObservation(
        source_id=source_id,
        timestamp=timestamp,
        value=value,
        provenance_hash=h,
        match_id=match_id,
        upstream_id=upstream_id,
        outcome=outcome,
        decision_timestamp=decision_timestamp,
        event_timestamp=event_timestamp,
        outcome_timestamp=outcome_timestamp,
        outcome_available_timestamp=outcome_available_timestamp,
        contains_future_outcome=contains_future_outcome,
    )


def _hist_obs(
    source_id: str,
    t: float,
    prob: float,
    outcome: float,
    match_id: str,
    *,
    upstream_id: str | None = None,
) -> SourceObservation:
    """Helper creating a valid historical observation satisfying strict pre-match chronology."""
    return _obs(
        source_id,
        t,
        prob,
        match_id=match_id,
        upstream_id=upstream_id,
        outcome=outcome,
        decision_timestamp=t + 0.1,
        event_timestamp=t + 0.2,
        outcome_timestamp=t + 0.3,
        outcome_available_timestamp=t + 0.4,
    )


def _trusted_verifier(observations: list[SourceObservation]) -> ProvenanceVerifier:
    return ProvenanceVerifier(
        trusted_hashes={o.provenance_hash for o in observations},
        require_trusted_registry=True,
    )


class TestSourceIndependenceV51Original(unittest.TestCase):
    """Preserved 6 original tests from V5.1 (updated to valid V5.3 probabilities/chronology)."""

    def test_three_cloned_sources_neff_1_and_abstain(self) -> None:
        base_series = [0.1, 0.4, 0.6, 0.8, 0.3]
        outcomes = [0.0, 1.0, 0.0, 1.0, 0.0]
        obs = []
        for clone_id in ("clone_a", "clone_b", "clone_c"):
            for t, (val, y) in enumerate(zip(base_series, outcomes), start=1):
                obs.append(_hist_obs(clone_id, float(t), val, y, f"m{t}"))

        evaluator = SourceIndependenceEvaluator(
            cutoff_timestamp=10.0,
            min_history_per_source=3,
            provenance_verifier=_trusted_verifier(obs),
        )
        report = evaluator.evaluate(obs)
        self.assertEqual(report.decision, "ABSTAIN")
        self.assertAlmostEqual(report.n_eff, 1.0, places=5)

    def test_no_history_neff_1_and_abstain(self) -> None:
        obs = [
            _obs("src_1", 1.0, 0.4, match_id="m1"),
            _obs("src_2", 1.0, 0.5, match_id="m1"),
            _obs("src_3", 1.0, 0.6, match_id="m1"),
        ]
        evaluator = SourceIndependenceEvaluator(
            cutoff_timestamp=10.0,
            min_history_per_source=3,
            provenance_verifier=_trusted_verifier(obs),
        )
        report = evaluator.evaluate(obs)
        self.assertEqual(report.decision, "ABSTAIN")
        self.assertAlmostEqual(report.n_eff, 1.0, places=5)
        self.assertIn("insufficient_history", report.reasons)

    def test_provenance_and_trusted_hash_verification(self) -> None:
        valid_obs = [
            _obs("s1", 1.0, 0.2, match_id="m1"),
            _obs("s1", 2.0, 0.5, match_id="m2"),
            _obs("s1", 3.0, 0.7, match_id="m3"),
        ]
        verifier = _trusted_verifier(valid_obs)
        evaluator = SourceIndependenceEvaluator(
            cutoff_timestamp=10.0,
            min_history_per_source=3,
            provenance_verifier=verifier,
        )
        tampered_obs = [
            _obs("s1", 1.0, 0.2, match_id="m1", tamper_hash=True),
            _obs("s1", 2.0, 0.5, match_id="m2"),
            _obs("s1", 3.0, 0.7, match_id="m3"),
        ]
        r_valid = evaluator.evaluate(valid_obs)
        self.assertEqual(r_valid.accepted_source_ids, ("s1",))
        self.assertEqual(len(r_valid.rejected_sources), 0)

        r_tampered = evaluator.evaluate(tampered_obs)
        self.assertTrue(any(r.reason == "provenance_hash_mismatch" for r in r_tampered.rejected_sources))

    def test_future_outcome_leakage_protection(self) -> None:
        obs = [
            _obs("s1", 1.0, 0.1, match_id="m1"),
            _obs("s1", 2.0, 0.2, match_id="m2"),
            _obs("s1", 3.0, 0.3, match_id="m3"),
            _obs("s1", 11.0, 0.9, match_id="m4"),
            _obs("s1", 4.0, 0.4, match_id="m5", contains_future_outcome=True),
            _obs("s1", 5.0, 0.5, match_id="m6", outcome_timestamp=10.0),
        ]
        evaluator = SourceIndependenceEvaluator(
            cutoff_timestamp=10.0,
            min_history_per_source=3,
            provenance_verifier=_trusted_verifier(obs),
        )
        report = evaluator.evaluate(obs)
        rejected_reasons = {r.reason for r in report.rejected_sources}
        self.assertIn("observation_after_cutoff", rejected_reasons)
        self.assertIn("future_outcome_flag", rejected_reasons)
        self.assertIn("outcome_visible_at_or_before_cutoff", rejected_reasons)

    def test_correlation_matrix_validity_and_psd(self) -> None:
        raw = [
            [1.0, 0.99, -0.99],
            [0.99, 1.0, 0.99],
            [-0.99, 0.99, 1.0],
        ]
        proj = project_to_valid_correlation_matrix(raw)
        n = len(proj)
        for i in range(n):
            self.assertAlmostEqual(proj[i][i], 1.0, places=6)
            for j in range(n):
                self.assertAlmostEqual(proj[i][j], proj[j][i], places=6)
                self.assertGreaterEqual(proj[i][j], -1.0)
                self.assertLessEqual(proj[i][j], 1.0)
        self.assertTrue(is_psd(proj))
        n_eff = compute_effective_n(proj)
        self.assertGreaterEqual(n_eff, 1.0)
        self.assertLessEqual(n_eff, float(n))

    def test_order_invariance(self) -> None:
        obs = [
            _hist_obs("src_a", 1.0, 0.1, 0.0, "m1"),
            _hist_obs("src_a", 2.0, 0.2, 1.0, "m2"),
            _hist_obs("src_a", 3.0, 0.4, 0.0, "m3"),
            _hist_obs("src_a", 4.0, 0.7, 1.0, "m4"),
            _hist_obs("src_b", 1.0, 0.5, 0.0, "m1"),
            _hist_obs("src_b", 2.0, 0.3, 1.0, "m2"),
            _hist_obs("src_b", 3.0, 0.8, 0.0, "m3"),
            _hist_obs("src_b", 4.0, 0.2, 1.0, "m4"),
            _hist_obs("src_c", 1.0, 0.2, 0.0, "m1"),
            _hist_obs("src_c", 2.0, 0.6, 1.0, "m2"),
            _hist_obs("src_c", 3.0, 0.1, 0.0, "m3"),
            _hist_obs("src_c", 4.0, 0.9, 1.0, "m4"),
        ]
        evaluator = SourceIndependenceEvaluator(
            cutoff_timestamp=10.0,
            min_history_per_source=3,
            provenance_verifier=_trusted_verifier(obs),
        )
        baseline = evaluator.evaluate(obs)
        rng = random.Random(42)
        for _ in range(10):
            shuffled = list(obs)
            rng.shuffle(shuffled)
            report = evaluator.evaluate(shuffled)
            self.assertEqual(report.decision, baseline.decision)
            self.assertAlmostEqual(report.n_eff, baseline.n_eff, places=9)
            self.assertEqual(report.input_digest, baseline.input_digest)
            self.assertEqual(report.correlation_matrix, baseline.correlation_matrix)


class TestSourceIndependenceV52Regressions(unittest.TestCase):
    """Preserved 30 regression tests from V5.2 (updated to valid V5.3 contract)."""

    def test_01_neff_formula_three_equal_corr_06(self) -> None:
        r = [[1.0, 0.6, 0.6], [0.6, 1.0, 0.6], [0.6, 0.6, 1.0]]
        self.assertAlmostEqual(compute_effective_n(r), 9.0 / 6.6, places=6)

    def test_02_neff_identity_3(self) -> None:
        r = [[1.0, 0.0, 0.0], [0.0, 1.0, 0.0], [0.0, 0.0, 1.0]]
        self.assertAlmostEqual(compute_effective_n(r), 3.0, places=9)

    def test_03_neff_all_ones_3(self) -> None:
        r = [[1.0, 1.0, 1.0], [1.0, 1.0, 1.0], [1.0, 1.0, 1.0]]
        self.assertAlmostEqual(compute_effective_n(r), 1.0, places=9)

    def test_04_neff_custom_weights(self) -> None:
        r = [[1.0, 0.0], [0.0, 1.0]]
        self.assertAlmostEqual(compute_effective_n(r, weights=[0.8, 0.2]), 1.0 / 0.68, places=6)

    def test_05_neff_unnormalized_weights(self) -> None:
        r = [[1.0, 0.0], [0.0, 1.0]]
        self.assertAlmostEqual(compute_effective_n(r, weights=[8.0, 2.0]), 1.0 / 0.68, places=6)

    def test_06_neff_rejects_negative_weights(self) -> None:
        with self.assertRaises(ValueError):
            compute_effective_n([[1.0, 0.0], [0.0, 1.0]], weights=[1.0, -0.5])

    def test_07_neff_rejects_bool_weights(self) -> None:
        with self.assertRaises(ValueError):
            compute_effective_n([[1.0, 0.0], [0.0, 1.0]], weights=[True, False])

    def test_08_disjoint_history_abstain_neff_1(self) -> None:
        obs = [
            _hist_obs("s1", 1.0, 0.1, 0.0, "a1"),
            _hist_obs("s1", 2.0, 0.2, 1.0, "a2"),
            _hist_obs("s1", 3.0, 0.3, 0.0, "a3"),
            _hist_obs("s2", 4.0, 0.1, 0.0, "b1"),
            _hist_obs("s2", 5.0, 0.2, 1.0, "b2"),
            _hist_obs("s2", 6.0, 0.3, 0.0, "b3"),
            _hist_obs("s3", 7.0, 0.1, 0.0, "c1"),
            _hist_obs("s3", 8.0, 0.2, 1.0, "c2"),
            _hist_obs("s3", 9.0, 0.3, 0.0, "c3"),
        ]
        ev = SourceIndependenceEvaluator(10.0, min_history_per_source=3, provenance_verifier=_trusted_verifier(obs))
        rep = ev.evaluate(obs)
        self.assertEqual(rep.decision, "ABSTAIN")
        self.assertAlmostEqual(rep.n_eff, 1.0, places=9)
        self.assertIn("insufficient_confirmed_shared_history", rep.reasons)

    def test_09_partial_overlap_below_threshold(self) -> None:
        obs = [
            _hist_obs("s1", 1.0, 0.1, 0.0, "m1"),
            _hist_obs("s1", 2.0, 0.2, 1.0, "m2"),
            _hist_obs("s1", 3.0, 0.3, 0.0, "m3"),
            _hist_obs("s2", 1.0, 0.2, 0.0, "m1"),
            _hist_obs("s2", 4.0, 0.5, 1.0, "x2"),
            _hist_obs("s2", 5.0, 0.6, 0.0, "x3"),
        ]
        ev = SourceIndependenceEvaluator(10.0, min_history_per_source=3, min_shared_history=3, provenance_verifier=_trusted_verifier(obs))
        rep = ev.evaluate(obs)
        self.assertEqual(rep.decision, "ABSTAIN")
        self.assertAlmostEqual(rep.n_eff, 1.0, places=9)

    def test_10_deduplicate_repeated_match_observations(self) -> None:
        obs = [
            _obs("s1", 1.0, 0.2, match_id="m1"),
            _obs("s1", 1.0, 0.2, match_id="m1"),
            _obs("s1", 1.0, 0.2, match_id="m1"),
            _obs("s2", 1.0, 0.3, match_id="m1"),
            _obs("s2", 1.0, 0.3, match_id="m1"),
            _obs("s2", 1.0, 0.3, match_id="m1"),
        ]
        ev = SourceIndependenceEvaluator(10.0, min_history_per_source=3, provenance_verifier=_trusted_verifier(obs))
        rep = ev.evaluate(obs)
        self.assertEqual(rep.decision, "ABSTAIN")
        self.assertAlmostEqual(rep.n_eff, 1.0, places=9)
        self.assertTrue(any(r.reason == "duplicate_match_observation" for r in rep.rejected_sources))

    def test_11_constant_shifted_series_abstain(self) -> None:
        obs = []
        for sid, val in (("s1", 0.2), ("s2", 0.5), ("s3", 0.8)):
            for t in (1, 2, 3, 4):
                obs.append(_hist_obs(sid, float(t), val, 0.0, f"m{t}"))
        ev = SourceIndependenceEvaluator(10.0, min_history_per_source=3, provenance_verifier=_trusted_verifier(obs))
        rep = ev.evaluate(obs)
        self.assertEqual(rep.decision, "ABSTAIN")
        self.assertAlmostEqual(rep.n_eff, 1.0, places=6)

    def test_12_unknown_source_self_hash_rejected_default(self) -> None:
        obs = [
            _obs("evil", 1.0, 0.1, match_id="m1"),
            _obs("evil", 2.0, 0.2, match_id="m2"),
            _obs("evil", 3.0, 0.3, match_id="m3"),
        ]
        ev = SourceIndependenceEvaluator(10.0, min_history_per_source=3)
        rep = ev.evaluate(obs)
        self.assertEqual(rep.decision, "ABSTAIN")
        self.assertEqual(rep.accepted_source_ids, ())
        self.assertTrue(all(r.reason == "missing_trusted_registry" for r in rep.rejected_sources))

    def test_13_untrusted_source_in_map_rejected(self) -> None:
        o1 = _obs("s1", 1.0, 0.2, match_id="m1")
        o2 = _obs("s2", 1.0, 0.3, match_id="m1")
        verifier = ProvenanceVerifier(trusted_hashes={"s1": o1.provenance_hash})
        ok, reason = verifier.check(o2)
        self.assertFalse(ok)
        self.assertEqual(reason, "untrusted_source_hash")

    def test_14_outcome_timestamp_after_cutoff_rejected(self) -> None:
        o = _obs("s1", 1.0, 0.2, match_id="m1", outcome_timestamp=15.0)
        ok, reason = LeakageGuard(10.0).check(o)
        self.assertFalse(ok)
        self.assertEqual(reason, "outcome_after_cutoff")

    def test_15_outcome_available_after_cutoff_rejected(self) -> None:
        o = _obs(
            "s1", 1.0, 0.2, match_id="m1", outcome=1.0,
            decision_timestamp=2.0, event_timestamp=3.0,
            outcome_timestamp=5.0, outcome_available_timestamp=12.0,
        )
        ok, reason = LeakageGuard(10.0).check(o)
        self.assertFalse(ok)
        self.assertEqual(reason, "outcome_available_after_cutoff")

    def test_16_historical_outcome_available_before_cutoff_accepted(self) -> None:
        o = _hist_obs("s1", 1.0, 0.7, 1.0, "m1")
        ok, reason = LeakageGuard(10.0).check(o)
        self.assertTrue(ok)
        self.assertEqual(reason, "ok")

    def test_17_outcome_before_availability_inconsistency(self) -> None:
        o = _obs(
            "s1", 1.0, 0.2, match_id="m1", outcome=1.0,
            decision_timestamp=1.5, event_timestamp=2.0,
            outcome_timestamp=5.0, outcome_available_timestamp=4.0,
        )
        ok, reason = LeakageGuard(10.0).check(o)
        self.assertFalse(ok)
        self.assertEqual(reason, "outcome_before_availability_inconsistency")

    def test_18_event_timestamp_after_cutoff_rejected(self) -> None:
        o = _obs("s1", 1.0, 0.2, match_id="m1", event_timestamp=11.0)
        ok, reason = LeakageGuard(10.0).check(o)
        self.assertFalse(ok)
        self.assertEqual(reason, "event_timestamp_after_cutoff")

    def test_19_nan_timestamp_rejected_in_hash(self) -> None:
        with self.assertRaises(ValueError):
            compute_provenance_hash("s1", float("nan"), 0.5)

    def test_20_nan_timestamp_rejected_in_guard(self) -> None:
        o = SourceObservation("s1", float("nan"), 0.5, "abc", match_id="m1")
        ok, reason = LeakageGuard(10.0).check(o)
        self.assertFalse(ok)
        self.assertEqual(reason, "invalid_timestamp")

    def test_21_inf_value_rejected_in_guard(self) -> None:
        o = SourceObservation("s1", 1.0, float("inf"), "abc", match_id="m1")
        ok, reason = LeakageGuard(10.0).check(o)
        self.assertFalse(ok)
        self.assertEqual(reason, "invalid_value")

    def test_22_bool_timestamp_rejected(self) -> None:
        with self.assertRaises(ValueError):
            compute_provenance_hash("s1", True, 0.5)  # type: ignore[arg-type]

    def test_23_bool_cutoff_rejected(self) -> None:
        with self.assertRaises(ValueError):
            SourceIndependenceEvaluator(cutoff_timestamp=True)  # type: ignore[arg-type]

    def test_24_invalid_min_history_rejected(self) -> None:
        with self.assertRaises(ValueError):
            SourceIndependenceEvaluator(cutoff_timestamp=10.0, min_history_per_source=0)

    def test_25_invalid_min_effective_n_rejected(self) -> None:
        with self.assertRaises(ValueError):
            SourceIndependenceEvaluator(cutoff_timestamp=10.0, min_effective_n=0.5)

    def test_26_invalid_unknown_corr_default_rejected(self) -> None:
        with self.assertRaises(ValueError):
            SourceIndependenceEvaluator(cutoff_timestamp=10.0, unknown_correlation_default=1.5)

    def test_27_hash_binds_timing_fields(self) -> None:
        o = _obs("s1", 1.0, 0.5, match_id="m1", event_timestamp=2.0)
        tampered = SourceObservation(
            source_id=o.source_id,
            timestamp=o.timestamp,
            value=o.value,
            provenance_hash=o.provenance_hash,
            match_id=o.match_id,
            event_timestamp=3.0,
        )
        verifier = ProvenanceVerifier(trusted_hashes={o.provenance_hash})
        ok, reason = verifier.check(tampered)
        self.assertFalse(ok)
        self.assertEqual(reason, "provenance_hash_mismatch")

    def test_28_error_correlation_used_with_outcomes(self) -> None:
        outcomes = [0.0, 1.0, 0.0, 1.0, 0.0]
        obs = []
        for idx, y in enumerate(outcomes, start=1):
            for sid in ("s1", "s2"):
                prob = 0.2 if y == 0.0 else 0.8
                obs.append(_hist_obs(sid, float(idx), prob, y, f"m{idx}"))
        ev = SourceIndependenceEvaluator(10.0, min_history_per_source=3, provenance_verifier=_trusted_verifier(obs))
        rep = ev.evaluate(obs)
        self.assertEqual(rep.decision, "ABSTAIN")
        self.assertAlmostEqual(rep.n_eff, 1.0, places=5)

    def test_29_is_psd_check(self) -> None:
        non_psd = [[1.0, 0.99, -0.99], [0.99, 1.0, 0.99], [-0.99, 0.99, 1.0]]
        self.assertFalse(is_psd(non_psd))
        psd = project_to_valid_correlation_matrix(non_psd)
        self.assertTrue(is_psd(psd))

    def test_30_evaluator_handles_nan_observation_gracefully(self) -> None:
        good = [_obs("s1", float(t), 0.1 * t, match_id=f"m{t}") for t in (1, 2, 3)]
        bad = SourceObservation("s1", float("nan"), 0.5, "deadbeef", match_id="m4")
        verifier = _trusted_verifier(good)
        ev = SourceIndependenceEvaluator(10.0, min_history_per_source=3, provenance_verifier=verifier)
        rep = ev.evaluate(good + [bad])
        self.assertEqual(rep.accepted_source_ids, ("s1",))
        self.assertTrue(len(rep.rejected_sources) >= 1)


class TestSourceIndependenceV53Hardening(unittest.TestCase):
    """22 new regression tests covering all V5.3 audit findings."""

    # 1. LeakageGuard rejects outcome without timing fields
    def test_31_outcome_without_timing_fields_rejected(self) -> None:
        o = _obs("s1", 1.0, 0.5, match_id="m1", outcome=1.0)
        ok, reason = LeakageGuard(10.0).check(o)
        self.assertFalse(ok)
        self.assertEqual(reason, "outcome_missing_timing_fields")

    # 2. Forecast after event_timestamp rejected
    def test_32_forecast_after_event_rejected(self) -> None:
        o = _obs(
            "s1", 5.0, 0.5, match_id="m1", outcome=1.0,
            decision_timestamp=5.5, event_timestamp=4.0,
            outcome_timestamp=6.0, outcome_available_timestamp=7.0,
        )
        ok, reason = LeakageGuard(10.0).check(o)
        self.assertFalse(ok)
        self.assertEqual(reason, "forecast_after_event")

    # 3. Forecast after outcome_available_timestamp rejected
    def test_33_forecast_after_outcome_available_rejected(self) -> None:
        o = _obs(
            "s1", 8.0, 0.5, match_id="m1", outcome=1.0,
            decision_timestamp=8.5, event_timestamp=4.0,
            outcome_timestamp=5.0, outcome_available_timestamp=6.0,
        )
        ok, reason = LeakageGuard(10.0).check(o)
        self.assertFalse(ok)
        self.assertEqual(reason, "forecast_after_event")

    # 4. value=2 rejected as invalid probability
    def test_34_value_gt_1_rejected(self) -> None:
        with self.assertRaises(ValueError):
            compute_provenance_hash("s1", 1.0, 2.0, match_id="m1")
        o = SourceObservation("s1", 1.0, 2.0, "abc", match_id="m1")
        ok, reason = LeakageGuard(10.0).check(o)
        self.assertFalse(ok)
        self.assertEqual(reason, "invalid_value")

    # 5. negative value rejected
    def test_35_value_lt_0_rejected(self) -> None:
        o = SourceObservation("s1", 1.0, -0.1, "abc", match_id="m1")
        ok, reason = LeakageGuard(10.0).check(o)
        self.assertFalse(ok)
        self.assertEqual(reason, "invalid_value")

    # 6. outcome=7 rejected as non-binary
    def test_36_outcome_7_rejected(self) -> None:
        with self.assertRaises(ValueError):
            compute_provenance_hash("s1", 1.0, 0.5, match_id="m1", outcome=7.0)
        o = SourceObservation("s1", 1.0, 0.5, "abc", match_id="m1", outcome=7.0)
        ok, reason = LeakageGuard(10.0).check(o)
        self.assertFalse(ok)
        self.assertEqual(reason, "invalid_outcome")

    # 7. outcome=0.5 rejected as non-binary
    def test_37_outcome_05_rejected(self) -> None:
        o = SourceObservation("s1", 1.0, 0.5, "abc", match_id="m1", outcome=0.5)
        ok, reason = LeakageGuard(10.0).check(o)
        self.assertFalse(ok)
        self.assertEqual(reason, "invalid_outcome")

    # 8. timestamp=10**400 handled safely without OverflowError
    def test_38_huge_int_timestamp_no_overflow(self) -> None:
        with self.assertRaises(ValueError):
            compute_provenance_hash("s1", 10**400, 0.5, match_id="m1")
        o = SourceObservation("s1", 10**400, 0.5, "abc", match_id="m1")
        ok, reason = LeakageGuard(10.0).check(o)
        self.assertFalse(ok)
        self.assertEqual(reason, "invalid_timestamp")

    # 9. cutoff_timestamp=10**400 raises ValueError instead of OverflowError
    def test_39_huge_cutoff_no_overflow(self) -> None:
        with self.assertRaises(ValueError):
            LeakageGuard(10**400)

    # 10. Negative correlation -1 does not inflate N_eff
    def test_40_negative_corr_clamped_to_zero(self) -> None:
        r = [[1.0, -1.0], [-1.0, 1.0]]
        # With negative off-diagonal clamped to 0, R_+ = I -> N_eff = 2.0 (not > 2 or div by zero)
        self.assertAlmostEqual(compute_effective_n(r), 2.0, places=9)

    # 11. Weights [1e308, 1e308] for all-ones matrix give N_eff=1 (not 2)
    def test_41_huge_weights_all_ones_neff_1(self) -> None:
        r = [[1.0, 1.0], [1.0, 1.0]]
        self.assertAlmostEqual(compute_effective_n(r, weights=[1e308, 1e308]), 1.0, places=9)

    # 12. Weights [1e308, 1e308] for identity give N_eff=2
    def test_42_huge_weights_identity_neff_2(self) -> None:
        r = [[1.0, 0.0], [0.0, 1.0]]
        self.assertAlmostEqual(compute_effective_n(r, weights=[1e308, 1e308]), 2.0, places=9)

    # 13. Opposite forecasts without historical outcomes -> ABSTAIN, N_eff=1
    def test_43_opposite_forecasts_no_outcomes_abstain(self) -> None:
        obs = [
            _obs("s1", 1.0, 0.1, match_id="m1"),
            _obs("s1", 2.0, 0.2, match_id="m2"),
            _obs("s1", 3.0, 0.3, match_id="m3"),
            _obs("s2", 1.0, 0.9, match_id="m1"),
            _obs("s2", 2.0, 0.8, match_id="m2"),
            _obs("s2", 3.0, 0.7, match_id="m3"),
        ]
        ev = SourceIndependenceEvaluator(10.0, min_history_per_source=3, provenance_verifier=_trusted_verifier(obs))
        rep = ev.evaluate(obs)
        self.assertEqual(rep.decision, "ABSTAIN")
        self.assertAlmostEqual(rep.n_eff, 1.0, places=9)
        self.assertIn("insufficient_confirmed_shared_history", rep.reasons)

    # 14. Missing match_id rejected by ProvenanceVerifier and LeakageGuard
    def test_44_missing_match_id_rejected(self) -> None:
        o = _obs("s1", 1.0, 0.5, match_id=None)
        ok_p, r_p = ProvenanceVerifier(trusted_hashes={o.provenance_hash}).check(o)
        self.assertFalse(ok_p)
        self.assertEqual(r_p, "missing_match_id")
        ok_l, r_l = LeakageGuard(10.0).check(o)
        self.assertFalse(ok_l)
        self.assertEqual(r_l, "missing_match_id")

    # 15. Disabling require_trusted_registry forbidden in admission mode
    def test_45_forbid_disable_trusted_registry(self) -> None:
        v = ProvenanceVerifier(require_trusted_registry=False)
        with self.assertRaises(ValueError):
            SourceIndependenceEvaluator(10.0, provenance_verifier=v)

    # 16. Disabling verify_content_hash forbidden in admission mode
    def test_46_forbid_disable_content_hash(self) -> None:
        v = ProvenanceVerifier(trusted_hashes={"abc"}, verify_content_hash=False)
        with self.assertRaises(ValueError):
            SourceIndependenceEvaluator(10.0, provenance_verifier=v)

    # 17. Inconsistent outcomes for same match_id across sources -> ABSTAIN
    def test_47_inconsistent_match_outcomes_abstain(self) -> None:
        obs = [
            _hist_obs("s1", 1.0, 0.2, 0.0, "m1"),
            _hist_obs("s1", 2.0, 0.7, 1.0, "m2"),
            _hist_obs("s1", 3.0, 0.3, 0.0, "m3"),
            _hist_obs("s2", 1.0, 0.4, 1.0, "m1"),  # disagrees on m1!
            _hist_obs("s2", 2.0, 0.6, 1.0, "m2"),
            _hist_obs("s2", 3.0, 0.5, 0.0, "m3"),
        ]
        ev = SourceIndependenceEvaluator(10.0, min_history_per_source=3, provenance_verifier=_trusted_verifier(obs))
        rep = ev.evaluate(obs)
        self.assertEqual(rep.decision, "ABSTAIN")
        self.assertAlmostEqual(rep.n_eff, 1.0, places=9)
        self.assertIn("inconsistent_match_outcome", rep.reasons)

    # 18. Two sources sharing same upstream_id collapse to N_eff=1, ABSTAIN
    def test_48_shared_upstream_collapses_to_neff_1(self) -> None:
        obs = [
            _hist_obs("s1", 1.0, 0.2, 0.0, "m1", upstream_id="feed_x"),
            _hist_obs("s1", 2.0, 0.8, 1.0, "m2", upstream_id="feed_x"),
            _hist_obs("s1", 3.0, 0.1, 0.0, "m3", upstream_id="feed_x"),
            _hist_obs("s2", 1.0, 0.9, 0.0, "m1", upstream_id="feed_x"),
            _hist_obs("s2", 2.0, 0.3, 1.0, "m2", upstream_id="feed_x"),
            _hist_obs("s2", 3.0, 0.7, 0.0, "m3", upstream_id="feed_x"),
        ]
        ev = SourceIndependenceEvaluator(10.0, min_history_per_source=3, provenance_verifier=_trusted_verifier(obs))
        rep = ev.evaluate(obs)
        self.assertEqual(rep.decision, "ABSTAIN")
        self.assertAlmostEqual(rep.n_eff, 1.0, places=6)

    # 19. Tampering upstream_id fails provenance hash verification
    def test_49_hash_binds_upstream_id(self) -> None:
        o = _hist_obs("s1", 1.0, 0.5, 1.0, "m1", upstream_id="feed_a")
        tampered = SourceObservation(
            source_id=o.source_id,
            timestamp=o.timestamp,
            value=o.value,
            provenance_hash=o.provenance_hash,
            match_id=o.match_id,
            upstream_id="feed_b",
            outcome=o.outcome,
            decision_timestamp=o.decision_timestamp,
            event_timestamp=o.event_timestamp,
            outcome_timestamp=o.outcome_timestamp,
            outcome_available_timestamp=o.outcome_available_timestamp,
        )
        ok, reason = ProvenanceVerifier(trusted_hashes={o.provenance_hash}).check(tampered)
        self.assertFalse(ok)
        self.assertEqual(reason, "provenance_hash_mismatch")

    # 20. Small-sample shrinkage pulls correlation conservatively toward +1.0
    def test_50_small_sample_shrinkage_reduces_neff(self) -> None:
        obs = [
            _hist_obs("s1", 1.0, 0.2, 0.0, "m1"),
            _hist_obs("s1", 2.0, 0.8, 1.0, "m2"),
            _hist_obs("s1", 3.0, 0.1, 0.0, "m3"),
            _hist_obs("s1", 4.0, 0.9, 1.0, "m4"),
            _hist_obs("s2", 1.0, 0.7, 0.0, "m1"),
            _hist_obs("s2", 2.0, 0.4, 1.0, "m2"),
            _hist_obs("s2", 3.0, 0.3, 0.0, "m3"),
            _hist_obs("s2", 4.0, 0.6, 1.0, "m4"),
        ]
        ev_no_shrink = SourceIndependenceEvaluator(
            10.0, min_history_per_source=3, correlation_shrinkage_k=0.0,
            provenance_verifier=_trusted_verifier(obs),
        )
        ev_shrink = SourceIndependenceEvaluator(
            10.0, min_history_per_source=3, correlation_shrinkage_k=4.0,
            provenance_verifier=_trusted_verifier(obs),
        )
        r_raw = ev_no_shrink.evaluate(obs)
        r_shrunk = ev_shrink.evaluate(obs)
        self.assertLessEqual(r_shrunk.n_eff, r_raw.n_eff + 1e-9)

    # 21. Negative correlation_shrinkage_k rejected
    def test_51_negative_shrinkage_k_rejected(self) -> None:
        with self.assertRaises(ValueError):
            SourceIndependenceEvaluator(10.0, correlation_shrinkage_k=-1.0)

    # 22. Huge int in weights_map handled safely without OverflowError
    def test_52_huge_int_weight_no_overflow(self) -> None:
        with self.assertRaises(ValueError):
            compute_effective_n([[1.0, 0.0], [0.0, 1.0]], weights=[10**400, 1.0])


if __name__ == "__main__":
    unittest.main()
