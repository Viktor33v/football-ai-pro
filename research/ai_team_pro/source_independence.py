"""AI TEAM PRO V5.3 — Source Independence Module (Python 3.13, Offline/Stdlib)."""

from __future__ import annotations

import hashlib
from types import MappingProxyType
from quality import MIN_SAMPLE, MAX_CORRELATION
import json
import math
from dataclasses import dataclass, field
from typing import Any, Iterable, Mapping, Sequence


def _is_valid_number(x: Any) -> bool:
    """Return True iff x is a finite int/float, NOT a bool, and does not overflow float."""
    if isinstance(x, bool):
        return False
    if not isinstance(x, (int, float)):
        return False
    try:
        val = float(x)
    except OverflowError:
        return False
    return math.isfinite(val)


def _is_valid_probability(x: Any) -> bool:
    """Return True iff x is a finite non-bool number in [0.0, 1.0]."""
    if not _is_valid_number(x):
        return False
    val = float(x)
    return 0.0 <= val <= 1.0


def _is_valid_outcome(x: Any) -> bool:
    """Return True iff x is a binary outcome (0 or 1, finite non-bool)."""
    if not _is_valid_number(x):
        return False
    val = float(x)
    return val in (0.0, 1.0)


def _canonical_json(obj: Any) -> bytes:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("utf-8")


@dataclass(frozen=True)
class SourceObservation:
    """Single observation from a data source with provenance, match ID, upstream, and timing metadata."""

    source_id: str
    timestamp: float
    value: float
    provenance_hash: str
    match_id: str | None = None
    upstream_id: str | None = None
    outcome: float | None = None
    decision_timestamp: float | None = None
    event_timestamp: float | None = None
    outcome_timestamp: float | None = None
    outcome_available_timestamp: float | None = None
    contains_future_outcome: bool = False
    metadata: Mapping[str, Any] = field(default_factory=dict)

    def effective_match_id(self) -> str:
        if self.match_id is not None and str(self.match_id).strip() != "":
            return str(self.match_id).strip()
        raise ValueError("match_id is required and must be non-empty")

    def canonical_payload(self) -> bytes:
        payload = {
            "source_id": self.source_id,
            "timestamp": float(self.timestamp),
            "value": float(self.value),
            "match_id": self.match_id,
            "upstream_id": self.upstream_id,
            "outcome": None if self.outcome is None else float(self.outcome),
            "decision_timestamp": None if self.decision_timestamp is None else float(self.decision_timestamp),
            "event_timestamp": None if self.event_timestamp is None else float(self.event_timestamp),
            "outcome_timestamp": None if self.outcome_timestamp is None else float(self.outcome_timestamp),
            "outcome_available_timestamp": (
                None if self.outcome_available_timestamp is None else float(self.outcome_available_timestamp)
            ),
            "contains_future_outcome": bool(self.contains_future_outcome),
            "metadata": dict(self.metadata),
        }
        return _canonical_json(payload)


@dataclass(frozen=True)
class RejectedSource:
    source_id: str
    reason: str


@dataclass(frozen=True)
class IndependenceReport:
    decision: str  # "ACCEPT" | "ABSTAIN"
    n_eff: float
    raw_source_count: int
    accepted_source_ids: tuple[str, ...]
    rejected_sources: tuple[RejectedSource, ...]
    correlation_matrix: tuple[tuple[float, ...], ...]
    reasons: tuple[str, ...]
    input_digest: str
    shared_history_count: int = 0
    weights: tuple[float, ...] = ()


def compute_provenance_hash(
    source_id: str,
    timestamp: float,
    value: float,
    metadata: Mapping[str, Any] | None = None,
    *,
    match_id: str | None = None,
    upstream_id: str | None = None,
    outcome: float | None = None,
    decision_timestamp: float | None = None,
    event_timestamp: float | None = None,
    outcome_timestamp: float | None = None,
    outcome_available_timestamp: float | None = None,
    contains_future_outcome: bool = False,
) -> str:
    """Compute SHA-256 provenance hash binding value, timing, match_id, upstream_id, and metadata."""
    if not _is_valid_number(timestamp):
        raise ValueError("timestamp must be a finite non-bool number")
    if not _is_valid_probability(value):
        raise ValueError("value must be a finite probability in [0.0, 1.0]")
    if outcome is not None and not _is_valid_outcome(outcome):
        raise ValueError("outcome must be binary 0.0 or 1.0")
    for field_name, ts_val in (
        ("decision_timestamp", decision_timestamp),
        ("event_timestamp", event_timestamp),
        ("outcome_timestamp", outcome_timestamp),
        ("outcome_available_timestamp", outcome_available_timestamp),
    ):
        if ts_val is not None and not _is_valid_number(ts_val):
            raise ValueError(f"{field_name} must be a finite non-bool number")
    if not isinstance(contains_future_outcome, bool):
        raise ValueError("contains_future_outcome must be a bool")

    payload = {
        "source_id": source_id,
        "timestamp": float(timestamp),
        "value": float(value),
        "match_id": match_id,
        "upstream_id": upstream_id,
        "outcome": None if outcome is None else float(outcome),
        "decision_timestamp": None if decision_timestamp is None else float(decision_timestamp),
        "event_timestamp": None if event_timestamp is None else float(event_timestamp),
        "outcome_timestamp": None if outcome_timestamp is None else float(outcome_timestamp),
        "outcome_available_timestamp": (
            None if outcome_available_timestamp is None else float(outcome_available_timestamp)
        ),
        "contains_future_outcome": contains_future_outcome,
        "metadata": dict(metadata or {}),
    }
    return hashlib.sha256(_canonical_json(payload)).hexdigest()


class _Fixed:
    """Write each slot once. All nested configuration is immutable."""
    __slots__ = ()

    def __setattr__(self, key, value):
        if hasattr(self, key):
            raise AttributeError("sealed configuration")
        object.__setattr__(self, key, value)

    def __delattr__(self, key):
        raise AttributeError("sealed configuration")


class ProvenanceVerifier(_Fixed):
    __slots__ = ("verify_content_hash", "require_trusted_registry", "_trusted_set", "_trusted_map")

    """Verifies observation integrity and requires a trusted provenance registry by default."""

    def __init__(
        self,
        trusted_hashes: Iterable[str] | Mapping[str, str] | None = None,
        verify_content_hash: bool = True,
        require_trusted_registry: bool = True,
    ) -> None:
        if not isinstance(verify_content_hash, bool):
            raise ValueError("verify_content_hash must be a bool")
        if not isinstance(require_trusted_registry, bool):
            raise ValueError("require_trusted_registry must be a bool")
        self.verify_content_hash = verify_content_hash
        self.require_trusted_registry = require_trusted_registry

        if trusted_hashes is None:
            self._trusted_set: set[str] | None = None
            self._trusted_map: dict[str, str] | None = None
        elif isinstance(trusted_hashes, Mapping):
            self._trusted_set = None
            self._trusted_map = MappingProxyType({str(k): str(v) for k, v in trusted_hashes.items()})
        else:
            self._trusted_set = frozenset(str(h) for h in trusted_hashes)
            self._trusted_map = None

    def check(self, obs: SourceObservation) -> tuple[bool, str]:
        if not obs.source_id or not isinstance(obs.source_id, str):
            return False, "invalid_source_id"
        if not obs.provenance_hash or not isinstance(obs.provenance_hash, str):
            return False, "missing_provenance_hash"
        if obs.match_id is None or not isinstance(obs.match_id, str) or obs.match_id.strip() == "":
            return False, "missing_match_id"

        if self.require_trusted_registry and self._trusted_set is None and self._trusted_map is None:
            return False, "missing_trusted_registry"

        if self.verify_content_hash:
            try:
                expected = compute_provenance_hash(
                    obs.source_id,
                    obs.timestamp,
                    obs.value,
                    obs.metadata,
                    match_id=obs.match_id,
                    upstream_id=obs.upstream_id,
                    outcome=obs.outcome,
                    decision_timestamp=obs.decision_timestamp,
                    event_timestamp=obs.event_timestamp,
                    outcome_timestamp=obs.outcome_timestamp,
                    outcome_available_timestamp=obs.outcome_available_timestamp,
                    contains_future_outcome=obs.contains_future_outcome,
                )
            except (TypeError, ValueError, OverflowError):
                return False, "invalid_numeric_or_timing_field"
            if obs.provenance_hash != expected:
                return False, "provenance_hash_mismatch"

        if self._trusted_map is not None:
            trusted = self._trusted_map.get(obs.source_id)
            if trusted is None or obs.provenance_hash != trusted:
                return False, "untrusted_source_hash"
        elif self._trusted_set is not None:
            if obs.provenance_hash not in self._trusted_set:
                return False, "hash_not_in_trusted_set"

        return True, "ok"


class LeakageGuard(_Fixed):
    __slots__ = ("cutoff_timestamp",)

    """Prevents future outcome leakage and enforces strict pre-match chronology."""

    def __init__(self, cutoff_timestamp: float) -> None:
        if not _is_valid_number(cutoff_timestamp):
            raise ValueError("cutoff_timestamp must be a finite non-bool number")
        self.cutoff_timestamp = float(cutoff_timestamp)

    def check(self, obs: SourceObservation) -> tuple[bool, str]:
        if not isinstance(obs.contains_future_outcome, bool):
            return False, "invalid_future_outcome_flag"
        if obs.contains_future_outcome:
            return False, "future_outcome_flag"

        if not _is_valid_number(obs.timestamp):
            return False, "invalid_timestamp"
        if not _is_valid_probability(obs.value):
            return False, "invalid_value"
        if obs.outcome is not None and not _is_valid_outcome(obs.outcome):
            return False, "invalid_outcome"
        if obs.match_id is None or not isinstance(obs.match_id, str) or obs.match_id.strip() == "":
            return False, "missing_match_id"

        for field_name, ts_val in (
            ("decision_timestamp", obs.decision_timestamp),
            ("event_timestamp", obs.event_timestamp),
            ("outcome_timestamp", obs.outcome_timestamp),
            ("outcome_available_timestamp", obs.outcome_available_timestamp),
        ):
            if ts_val is not None and not _is_valid_number(ts_val):
                return False, f"invalid_{field_name}"

        ts = float(obs.timestamp)
        if ts > self.cutoff_timestamp:
            return False, "observation_after_cutoff"

        # If outcome is present, ALL timing fields are mandatory and must satisfy strict pre-match chronology.
        if obs.outcome is not None:
            if (
                obs.decision_timestamp is None
                or obs.event_timestamp is None
                or obs.outcome_timestamp is None
                or obs.outcome_available_timestamp is None
            ):
                return False, "outcome_missing_timing_fields"

            dt = float(obs.decision_timestamp)
            et = float(obs.event_timestamp)
            ot = float(obs.outcome_timestamp)
            oat = float(obs.outcome_available_timestamp)

            if dt > self.cutoff_timestamp:
                return False, "decision_timestamp_after_cutoff"
            if et > self.cutoff_timestamp:
                return False, "event_timestamp_after_cutoff"
            if ot > self.cutoff_timestamp:
                return False, "outcome_after_cutoff"
            if oat > self.cutoff_timestamp:
                return False, "outcome_available_after_cutoff"

            if not (ts <= dt < et <= ot <= oat <= self.cutoff_timestamp):
                if dt >= et or ts >= et:
                    return False, "forecast_after_event"
                if ot > oat:
                    return False, "outcome_before_availability_inconsistency"
                return False, "chronology_violation"
            return True, "ok"

        # Without outcome, check optional timing fields against cutoff and pre-match order.
        if obs.decision_timestamp is not None:
            dt = float(obs.decision_timestamp)
            if dt > self.cutoff_timestamp:
                return False, "decision_timestamp_after_cutoff"
            if ts > dt:
                return False, "chronology_violation"
            if obs.event_timestamp is not None and dt >= float(obs.event_timestamp):
                return False, "forecast_after_event"
        if obs.event_timestamp is not None:
            et = float(obs.event_timestamp)
            if et > self.cutoff_timestamp:
                return False, "event_timestamp_after_cutoff"
            if ts >= et:
                return False, "forecast_after_event"
        if obs.outcome_available_timestamp is not None:
            if float(obs.outcome_available_timestamp) > self.cutoff_timestamp:
                return False, "outcome_available_after_cutoff"
        if obs.outcome_timestamp is not None:
            if float(obs.outcome_timestamp) > self.cutoff_timestamp:
                return False, "outcome_after_cutoff"
            return False, "outcome_visible_at_or_before_cutoff"

        return True, "ok"


def _pearson(xs: Sequence[float], ys: Sequence[float]) -> float:
    n = len(xs)
    if n < 2:
        return 1.0
    mean_x = sum(xs) / n
    mean_y = sum(ys) / n
    num = sum((a - mean_x) * (b - mean_y) for a, b in zip(xs, ys))
    den_x = math.sqrt(sum((a - mean_x) ** 2 for a in xs))
    den_y = math.sqrt(sum((b - mean_y) ** 2 for b in ys))
    if den_x <= 1e-15 or den_y <= 1e-15:
        # Constant or shifted-constant series carry no independent variance -> conservative 1.0.
        return 1.0
    corr = num / (den_x * den_y)
    return max(-1.0, min(1.0, corr))


def _shrink_correlation(corr: float, n_samples: int, shrinkage_k: float) -> float:
    """Conservative shrinkage toward +1.0 for small shared sample sizes."""
    if shrinkage_k <= 0.0:
        return corr
    alpha = float(n_samples) / (float(n_samples) + float(shrinkage_k))
    return alpha * corr + (1.0 - alpha) * 1.0


def _jacobi_eigen(
    matrix: list[list[float]], max_iter: int = 200, tol: float = 1e-12
) -> tuple[list[float], list[list[float]]]:
    """Symmetric Jacobi eigendecomposition (deterministic, pure Python)."""
    n = len(matrix)
    a = [row[:] for row in matrix]
    v = [[1.0 if i == j else 0.0 for j in range(n)] for i in range(n)]

    for _ in range(max_iter):
        p, q = 0, 1
        max_val = 0.0
        for i in range(n):
            for j in range(i + 1, n):
                val = abs(a[i][j])
                if val > max_val:
                    max_val = val
                    p, q = i, j
        if max_val < tol:
            break

        if abs(a[p][p] - a[q][q]) < tol:
            theta = math.pi / 4.0
        else:
            theta = 0.5 * math.atan2(2.0 * a[p][q], a[p][p] - a[q][q])

        c = math.cos(theta)
        s = math.sin(theta)

        for k in range(n):
            if k != p and k != q:
                akp = a[k][p]
                akq = a[k][q]
                a[k][p] = c * akp + s * akq
                a[p][k] = a[k][p]
                a[k][q] = -s * akp + c * akq
                a[q][k] = a[k][q]

        app = a[p][p]
        aqq = a[q][q]
        apq = a[p][q]
        a[p][p] = c * c * app + 2.0 * s * c * apq + s * s * aqq
        a[q][q] = s * s * app - 2.0 * s * c * apq + c * c * aqq
        a[p][q] = 0.0
        a[q][p] = 0.0

        for k in range(n):
            vkp = v[k][p]
            vkq = v[k][q]
            v[k][p] = c * vkp + s * vkq
            v[k][q] = -s * vkp + c * vkq

    eigenvalues = [a[i][i] for i in range(n)]
    return eigenvalues, v


def is_psd(matrix: Sequence[Sequence[float]], tol: float = 1e-10) -> bool:
    """Verify matrix is symmetric and positive semidefinite within tolerance."""
    n = len(matrix)
    if n == 0:
        return True
    for i in range(n):
        if len(matrix[i]) != n:
            return False
        for j in range(n):
            val = matrix[i][j]
            if not _is_valid_number(val):
                return False
            if abs(float(val) - float(matrix[j][i])) > tol:
                return False
    eigvals, _ = _jacobi_eigen([[float(x) for x in row] for row in matrix])
    return min(eigvals) >= -tol


def project_to_valid_correlation_matrix(matrix: Sequence[Sequence[float]]) -> list[list[float]]:
    """Project a symmetric matrix onto valid PSD correlation matrices with unit diagonal."""
    n = len(matrix)
    if n == 0:
        return []
    if n == 1:
        return [[1.0]]

    sym = [
        [
            1.0 if i == j else max(-1.0, min(1.0, 0.5 * (float(matrix[i][j]) + float(matrix[j][i]))))
            for j in range(n)
        ]
        for i in range(n)
    ]

    eigvals, eigvecs = _jacobi_eigen(sym)
    clipped = [max(0.0, lam) for lam in eigvals]

    psd = [[0.0] * n for _ in range(n)]
    for i in range(n):
        for j in range(i, n):
            s = sum(eigvecs[i][k] * clipped[k] * eigvecs[j][k] for k in range(n))
            psd[i][j] = s
            psd[j][i] = s

    diag_inv_sqrt = [1.0 / math.sqrt(psd[i][i]) if psd[i][i] > 1e-15 else 0.0 for i in range(n)]
    corr = [[0.0] * n for _ in range(n)]
    for i in range(n):
        corr[i][i] = 1.0
        for j in range(i + 1, n):
            val = psd[i][j] * diag_inv_sqrt[i] * diag_inv_sqrt[j]
            val = max(-1.0, min(1.0, val))
            corr[i][j] = val
            corr[j][i] = val

    return corr


def _normalize_weights_stable(weights: Sequence[float]) -> list[float]:
    """Overflow-safe weight normalization (handles e.g. [1e308, 1e308])."""
    if any(not _is_valid_number(x) or float(x) < 0.0 for x in weights):
        raise ValueError("weights must be finite non-negative non-bool numbers")
    vals = [float(x) for x in weights]
    max_w = max(vals)
    if max_w <= 0.0:
        raise ValueError("weights sum must be positive")
    scaled = [x / max_w for x in vals]
    total = sum(scaled)
    if total <= 0.0 or not math.isfinite(total):
        raise ValueError("weights sum must be positive and finite")
    return [s / total for s in scaled]


def compute_effective_n(
    corr_matrix: Sequence[Sequence[float]],
    weights: Sequence[float] | None = None,
) -> float:
    """Compute conservative N_eff = 1 / (w^T R_+ w), clamping negative off-diagonal correlations to 0."""
    n = len(corr_matrix)
    if n == 0:
        return 0.0
    if n == 1:
        return 1.0

    if weights is None:
        w = [1.0 / n] * n
    else:
        if len(weights) != n:
            raise ValueError("weights length must match correlation matrix dimension")
        w = _normalize_weights_stable(weights)

    quad = 0.0
    for i in range(n):
        row_sum = 0.0
        for j in range(n):
            c = 1.0 if i == j else max(0.0, float(corr_matrix[i][j]))
            row_sum += c * w[j]
        quad += w[i] * row_sum

    if quad <= 1e-15:
        return 1.0
    n_eff = 1.0 / quad
    return max(1.0, min(float(n), n_eff))


class SourceIndependenceEvaluator(_Fixed):
    __slots__ = ("cutoff_timestamp", "min_history_per_source", "min_shared_history",
                 "min_effective_n", "provenance_verifier", "weights_map",
                 "unknown_correlation_default", "correlation_shrinkage_k", "leakage_guard")

    """Order-invariant, leak-free, strict evaluator for source independence and ABSTAIN gating."""

    def __init__(
        self,
        cutoff_timestamp: float,
        min_history_per_source: int = 3,
        min_shared_history: int | None = None,
        min_effective_n: float = 1.5,
        provenance_verifier: ProvenanceVerifier | None = None,
        weights: Mapping[str, float] | None = None,
        unknown_correlation_default: float = 1.0,
        correlation_shrinkage_k: float = 0.0,
    ) -> None:
        if not _is_valid_number(cutoff_timestamp):
            raise ValueError("cutoff_timestamp must be a finite non-bool number")
        if isinstance(min_history_per_source, bool) or not isinstance(min_history_per_source, int) or min_history_per_source < 1:
            raise ValueError("min_history_per_source must be a positive int")
        if min_shared_history is not None:
            if isinstance(min_shared_history, bool) or not isinstance(min_shared_history, int) or min_shared_history < 1:
                raise ValueError("min_shared_history must be a positive int")
        if not _is_valid_number(min_effective_n) or float(min_effective_n) < 1.0:
            raise ValueError("min_effective_n must be a finite number >= 1.0")
        if not _is_valid_number(unknown_correlation_default) or not (-1.0 <= float(unknown_correlation_default) <= 1.0):
            raise ValueError("unknown_correlation_default must be in [-1.0, 1.0]")
        if not _is_valid_number(correlation_shrinkage_k) or float(correlation_shrinkage_k) < 0.0:
            raise ValueError("correlation_shrinkage_k must be a finite number >= 0.0")

        verifier = provenance_verifier or ProvenanceVerifier(require_trusted_registry=True)
        # Disallow disabling mandatory security guards in admission mode.
        if type(verifier) is not ProvenanceVerifier or not verifier.require_trusted_registry or not verifier.verify_content_hash:
            raise ValueError("mandatory provenance guards cannot be disabled in admission mode")

        self.cutoff_timestamp = float(cutoff_timestamp)
        self.min_history_per_source = min_history_per_source
        self.min_shared_history = min_shared_history if min_shared_history is not None else min_history_per_source
        self.min_effective_n = float(min_effective_n)
        self.provenance_verifier = verifier
        self.weights_map = MappingProxyType(dict(weights)) if weights is not None else None
        self.unknown_correlation_default = float(unknown_correlation_default)
        self.correlation_shrinkage_k = float(correlation_shrinkage_k)
        self.leakage_guard = LeakageGuard(cutoff_timestamp=self.cutoff_timestamp)

    def _build_digest(self, sorted_obs: Sequence[SourceObservation]) -> str:
        payload = []
        for o in sorted_obs:
            payload.append(
                (
                    str(o.source_id),
                    repr(o.timestamp),
                    repr(o.value),
                    str(o.provenance_hash),
                    o.match_id,
                    o.upstream_id,
                    repr(o.outcome),
                    repr(o.contains_future_outcome),
                )
            )
        return hashlib.sha256(
            json.dumps(payload, separators=(",", ":")).encode("utf-8")
        ).hexdigest()

    def evaluate(self, observations: Iterable[SourceObservation]) -> IndependenceReport:
        # Canonical sort ensures complete independence from input ordering.
        sorted_obs = sorted(
            observations,
            key=lambda o: (
                str(o.source_id),
                repr(o.timestamp),
                str(o.match_id or ""),
                repr(o.upstream_id),
                str(o.provenance_hash),
                repr(o.value),
                repr(o.contains_future_outcome),
            ),
        )

        raw_sources = sorted({str(o.source_id) for o in sorted_obs})
        input_digest = self._build_digest(sorted_obs)

        rejected: list[RejectedSource] = []
        by_source_match: dict[str, dict[str, SourceObservation]] = {}
        outcome_by_match: dict[str, float] = {}
        inconsistent_matches: set[str] = set()

        reasons_early = set()
        events = {}
        roots = {}
        for obs in sorted_obs:
            ok_prov, reason_prov = self.provenance_verifier.check(obs)
            if not ok_prov:
                rejected.append(RejectedSource(str(obs.source_id), reason_prov))
                continue
            ok_leak, reason_leak = self.leakage_guard.check(obs)
            if not ok_leak:
                rejected.append(RejectedSource(str(obs.source_id), reason_leak))
                continue

            mid = obs.effective_match_id()
            if type(obs.upstream_id) is not str or not obs.upstream_id.strip():
                reasons_early.add("missing_upstream")
            else:
                root = obs.upstream_id.strip().casefold()
                if roots.setdefault(obs.source_id, root) != root:
                    reasons_early.add("conflicting_upstream")
            if obs.outcome is not None:
                if obs.outcome_available_timestamp >= self.cutoff_timestamp:
                    reasons_early.add("cutoff_overlap")
                if events.setdefault(mid, obs.event_timestamp) != obs.event_timestamp:
                    reasons_early.add("kickoff_conflict")
            src_map = by_source_match.setdefault(obs.source_id, {})
            if mid in src_map:
                rejected.append(RejectedSource(obs.source_id, "duplicate_match_observation"))
                continue

            if obs.outcome is not None:
                o_val = float(obs.outcome)
                if mid in outcome_by_match and outcome_by_match[mid] != o_val:
                    inconsistent_matches.add(mid)
                    rejected.append(RejectedSource(obs.source_id, "inconsistent_match_outcome"))
                    continue
                outcome_by_match[mid] = o_val

            src_map[mid] = obs

        if inconsistent_matches:
            accepted_ids = sorted(by_source_match.keys())
            k = len(accepted_ids)
            return IndependenceReport(
                decision="ABSTAIN",
                n_eff=1.0,
                raw_source_count=len(raw_sources),
                accepted_source_ids=tuple(accepted_ids),
                rejected_sources=tuple(rejected),
                correlation_matrix=tuple(tuple(1.0 for _ in range(k)) for _ in range(k)),
                reasons=("inconsistent_match_outcome",),
                input_digest=input_digest,
                shared_history_count=0,
                weights=tuple(1.0 / k for _ in range(k)) if k else (),
            )

        accepted_ids = sorted(by_source_match.keys())
        reasons: list[str] = []

        if not accepted_ids:
            return IndependenceReport(
                decision="ABSTAIN",
                n_eff=1.0,
                raw_source_count=len(raw_sources),
                accepted_source_ids=(),
                rejected_sources=tuple(rejected),
                correlation_matrix=(),
                reasons=("no_valid_sources",),
                input_digest=input_digest,
                shared_history_count=0,
                weights=(),
            )

        # Require sufficient unique match history per source.
        insufficient = [
            sid for sid in accepted_ids if len(by_source_match[sid]) < self.min_history_per_source
        ]
        if insufficient:
            reasons.append("insufficient_history")
            k = len(accepted_ids)
            corr_cons = tuple(tuple(1.0 for _ in range(k)) for _ in range(k))
            w_eq = tuple(1.0 / k for _ in range(k))
            return IndependenceReport(
                decision="ABSTAIN",
                n_eff=1.0,
                raw_source_count=len(raw_sources),
                accepted_source_ids=tuple(accepted_ids),
                rejected_sources=tuple(rejected),
                correlation_matrix=corr_cons,
                reasons=tuple(reasons),
                input_digest=input_digest,
                shared_history_count=0,
                weights=w_eq,
            )

        k = len(accepted_ids)
        if self.weights_map is not None:
            raw_w = [self.weights_map.get(sid, 0.0) for sid in accepted_ids]
            weights = _normalize_weights_stable(raw_w)
        else:
            weights = [1.0 / k] * k

        # Require shared history of CONFIRMED OUTCOMES across all accepted sources.
        confirmed_match_sets = [
            {mid for mid, obs in by_source_match[sid].items() if obs.outcome is not None}
            for sid in accepted_ids
        ]
        shared_confirmed = sorted(set.intersection(*confirmed_match_sets)) if confirmed_match_sets else []
        shared_count = len(shared_confirmed)

        if k > 1 and shared_count < self.min_shared_history:
            reasons.append("insufficient_confirmed_shared_history")
            corr_cons = tuple(tuple(1.0 for _ in range(k)) for _ in range(k))
            return IndependenceReport(
                decision="ABSTAIN",
                n_eff=1.0,
                raw_source_count=len(raw_sources),
                accepted_source_ids=tuple(accepted_ids),
                rejected_sources=tuple(rejected),
                correlation_matrix=corr_cons,
                reasons=tuple(reasons),
                input_digest=input_digest,
                shared_history_count=shared_count,
                weights=tuple(weights),
            )

        if rejected:
            reasons_early.add("rejected_observations")
        if len(set(roots.values())) != len(roots):
            reasons_early.add("shared_upstream")
        if len(set(events.values())) != len(events):
            reasons_early.add("ambiguous_match_alias")
        if shared_count < MIN_SAMPLE:
            reasons_early.add("small_shared_sample")
        if k < 2:
            reasons_early.add("single_source")
        if len({sid.strip().casefold() for sid in accepted_ids}) != k:
            reasons_early.add("source_alias")

        # Build residual/error series from confirmed outcomes (value - outcome).
        series_by_match: dict[str, dict[str, float]] = {}
        for sid in accepted_ids:
            m_map: dict[str, float] = {}
            for mid, obs in by_source_match[sid].items():
                if obs.outcome is not None:
                    m_map[mid] = float(obs.value) - float(obs.outcome)
            series_by_match[sid] = m_map

        raw_corr = [[1.0 if i == j else 0.0 for j in range(k)] for i in range(k)]
        for i in range(k):
            sid_i = accepted_ids[i]
            up_i = roots.get(sid_i)
            for j in range(i + 1, k):
                sid_j = accepted_ids[j]
                up_j = roots.get(sid_j)
                if up_i is not None and up_i == up_j:
                    corr_ij = 1.0
                else:
                    s_i = series_by_match[sid_i]
                    s_j = series_by_match[sid_j]
                    common_mids = shared_confirmed
                    if len(common_mids) < self.min_shared_history:
                        corr_ij = self.unknown_correlation_default
                    else:
                        xs = [s_i[m] for m in common_mids]
                        ys = [s_j[m] for m in common_mids]
                        corr = abs(_pearson(xs, ys))
                        brier_corr = abs(_pearson([x*x for x in xs], [y*y for y in ys]))
                        if max(corr, brier_corr) >= MAX_CORRELATION:
                            reasons_early.add("dependent_errors")
                        corr_ij = _shrink_correlation(
                            max(corr, brier_corr), len(common_mids), self.correlation_shrinkage_k
                        )
                raw_corr[i][j] = corr_ij
                raw_corr[j][i] = corr_ij

        corr_matrix = project_to_valid_correlation_matrix(raw_corr)
        n_eff = compute_effective_n(corr_matrix, weights=weights)

        if not is_psd(raw_corr):
            reasons_early.add("inconsistent_correlation")
        if reasons_early:
            reasons.extend(sorted(reasons_early))
            decision = "ABSTAIN"
            n_eff = 1.0
            corr_matrix = [[1.0]*k for _ in range(k)]
        elif n_eff < max(1.5, self.min_effective_n):
            reasons.append("insufficient_effective_n")
            decision = "ABSTAIN"
        else:
            decision = "ACCEPT"

        return IndependenceReport(
            decision=decision,
            n_eff=n_eff,
            raw_source_count=len(raw_sources),
            accepted_source_ids=tuple(accepted_ids),
            rejected_sources=tuple(rejected),
            correlation_matrix=tuple(tuple(row) for row in corr_matrix),
            reasons=tuple(reasons),
            input_digest=input_digest,
            shared_history_count=shared_count,
            weights=tuple(weights),
        )
