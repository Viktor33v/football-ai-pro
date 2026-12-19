"""V5 selective prediction. Synthetic offline experiment, no bot or live route."""
from dataclasses import dataclass
from functools import lru_cache
import json
import math
from pathlib import Path

from offline import isolated
from quality import Reject, require, within, MAX_SPREAD, MAX_DEVIATION
import selective_data as data
from selective_data import MARKETS, SOURCES, WINDOWS, digest, project
from selective_stats import Point, THRESHOLDS, evidence, gate_reason

HERE = Path(__file__).resolve().parent
METHODS = ("ensemble", *SOURCES)
SIDES = (("1", "X", "2"),) + (("NO", "YES"),)*(len(MARKETS)-1)


def calendar(phase):
    return range(*WINDOWS[phase])


def inputs(phase):
    batch = tuple(data.forecast(i) for i in data.indices(phase))
    data.verify_forecasts(phase, batch)
    return batch


def outcomes(phase, batch):
    observations = tuple(data.result(i) for i in data.indices(phase))
    settled = data.verified_results(phase, batch, observations)
    return settled, digest(observations)


def joint(row):
    # Equal weights fixed before training. All projections use this same mixture.
    pooled = tuple(math.fsum(v)/len(SOURCES) for v in zip(*row.laws, strict=True))
    return (pooled, *row.laws)


def climate(targets):
    return tuple(tuple(sum(y[j] == k for y in targets)/len(targets)
                       for k in range(len(sides))) for j, sides in enumerate(SIDES))


def best_single(batch, targets):
    losses = [[[] for _ in SOURCES] for _ in MARKETS]
    for row, target in zip(batch, targets, strict=True):
        for m, law in enumerate(row.laws):
            for j, p in enumerate(project(law)):
                losses[j][m].append(Point(row.week, p, target[j], row.case).brier)
    return tuple(min(range(len(SOURCES)), key=lambda m: math.fsum(values[m]))
                 for values in losses)


def shrink(projections, base, weight):
    return tuple(tuple(weight*x + (1-weight)*y for x, y in zip(p, b, strict=True))
                 for p, b in zip(projections, base, strict=True))


def fit_weights(batch, targets, base):
    """One convex shrinkage per method, by least squares on cal_fit only.

    Use one representative of each complementary bet. 1X2 already includes the
    three one-vs-rest columns. A common weight preserves all market identities.
    """
    indices = (0, *range(4, 11), 12)
    nums, dens = ([[] for _ in METHODS] for _ in range(2))
    for row, target in zip(batch, targets, strict=True):
        for m, law in enumerate(joint(row)):
            market = project(law)
            for j in indices:
                for k in (range(3) if not j else (1,)):
                    ref = base[j][k]
                    d = market[j][k] - ref
                    nums[m].append(d*((target[j] == k)-ref))
                    dens[m].append(d*d)
    return tuple(max(0., min(1., math.fsum(n)/math.fsum(d))) if math.fsum(d) else 0.
                 for n, d in zip(nums, dens))


@dataclass(frozen=True)
class Policy:
    base: tuple
    best: tuple
    weights: tuple
    # Fixed order market, threshold, side. Each element is a reason code.
    gates: tuple

    def probabilities(self, row):
        predictions = tuple(shrink(project(law), self.base, w)
                            for law, w in zip(joint(row), self.weights, strict=True))
        champion = tuple(predictions[1+m][j] for j, m in enumerate(self.best))
        return predictions[0], champion, self.base

    def gate(self, j, threshold, side):
        return self.gates[j][THRESHOLDS.index(threshold)][side]


def agreement(policy, row, pooled):
    """Check all outcomes before allowing 1X2 or any of its binary views."""
    raw = tuple(project(law)[0] for law in row.laws)
    calibrated = tuple(shrink((p,), (policy.base[0],), w)[0]
                       for p, w in zip(raw, policy.weights[1:], strict=True))
    for models in (raw, calibrated):
        for values in zip(*models, strict=True):
            if not within(MAX_SPREAD, *values):
                return "disagreement"
    if any(not within(MAX_DEVIATION, x, y)
           for model in raw + calibrated for x, y in zip(model, pooled, strict=True)):
        return "pool_conflict"
    return None


def decide(policy, j, threshold, p, conflict=None):
    """Internal action on a verified row. ABSTAIN never contains a partial tip."""
    if max(p) < threshold/100:
        return dict(status="ABSTAIN", reason="below_threshold")
    if j <= 3 and conflict:
        return dict(status="ABSTAIN", reason=conflict)
    side = p.index(max(p))
    reason = policy.gate(j, threshold, side)
    if reason != "eligible":
        return dict(status="ABSTAIN", reason=reason)
    return dict(status="SHADOW_ONLY", selection=SIDES[j][side], probability=max(p))


def training():
    train = inputs("train")
    targets, labels = outcomes("train", train)
    base = climate(targets)
    best = best_single(train, targets)
    seals = {"train": [digest(train), labels]}

    fit = inputs("cal_fit")
    targets, labels = outcomes("cal_fit", fit)
    weights = fit_weights(fit, targets, base)
    seals["cal_fit"] = [digest(fit), labels]

    gate = inputs("cal_gate")
    fixed = [shrink(project(joint(row)[0]), base, weights[0]) for row in gate]
    targets, labels = outcomes("cal_gate", gate)
    seals["cal_gate"] = [digest(gate), labels]
    rows, gates = [], []
    weeks = calendar("cal_gate")
    for j, market in enumerate(MARKETS):
        column = [Point(r.week, p[j], y[j], r.case)
                  for r, p, y in zip(gate, fixed, targets, strict=True)]
        decisions = []
        for t in THRESHOLDS:
            qualified = [r for r in column if r.confidence >= t/100]
            reasons = []
            for k, side in enumerate(SIDES[j]):
                stats = evidence([r for r in qualified if r.choice == k], weeks)
                reason = gate_reason(stats, t)
                reasons.append(reason)
                rows.append(dict(market=market, threshold=t, side=side, **stats, reason=reason))
            decisions.append(tuple(reasons))
        gates.append(tuple(decisions))
    policy = Policy(base, best, weights, tuple(gates))
    return policy, rows, seals


@isolated()
def prepare():
    """No calls to result() for holdout. Commit this exact plan before evaluation."""
    policy, gates, seals = training()
    batch = inputs("holdout")
    seals["holdout_inputs"] = digest(batch)
    return policy, gates, dict(version="V5-synthetic-1", windows=dict(WINDOWS),
                               thresholds=THRESHOLDS, methods=METHODS, seeds=[data.SEED],
                               cohorts=seals, champion=dict(zip(MARKETS, (SOURCES[i] for i in policy.best))),
                               shrinkage=dict(zip(METHODS, policy.weights)), base=policy.base,
                               gates=policy.gates, gate_evidence=digest(gates))


def encode(plan):
    return json.dumps(plan, indent=2, sort_keys=True, allow_nan=False) + "\n"


@lru_cache(maxsize=1)
def _prepared():
    policy, gates, plan = prepare()
    return policy, tuple(tuple(r.items()) for r in gates), encode(plan)


def _locked():
    policy, gates, expected = _prepared()
    path = HERE/"selective_plan.json"
    require(not path.is_symlink() and expected == path.read_text(encoding="utf-8"), "plan_changed")
    return policy, gates


@isolated()
def predict(row, market, threshold):
    """Public prediction surface. No outcomes, custom policies or arbitrary models."""
    try:
        require(type(threshold) is int and threshold in THRESHOLDS and market in MARKETS,
                "unknown_rule")
        require(type(row) is data.Forecast, "forecast")
        identifier = row.case
        require(type(identifier) is str and len(identifier) < 40, "forecast")
        i = int(identifier.rsplit("-", 1)[-1])
        require(i in data.indices("holdout") and repr(row) == repr(data.forecast(i)), "unsealed_forecast")
        policy, _ = _locked()
        j = MARKETS.index(market)
        predictions = policy.probabilities(row)[0]
        conflict = agreement(policy, row, predictions[0]) if j <= 3 else None
        return decide(policy, j, threshold, predictions[j], conflict)
    except Reject as exc:
        return dict(status="ABSTAIN", reason=exc.args[0])
    except (ValueError, TypeError, ArithmeticError, OSError, RecursionError):
        return dict(status="ABSTAIN", reason="invalid_input")
