"""Offline 1X2 pooling and strict panel.v4 evaluation. No provider or bot clients."""
from itertools import combinations
import math
import json

from numeric import finite
from quality import (LABELS, MIN_SAMPLE, MIN_CONFIDENCE, MAX_SPREAD, MAX_DEVIATION,
                     MAX_CORRELATION, current_times, distribution, identifier, normalize,
                     ordered_rows, probability, require, shape, snapshot, timestamp,
                     check_pools, within)
from registry import MODELS, ORIGINS, SYNTHETIC_SOURCES, exact_model

HALF_LIFE = 30 * 86400
MAX_ROWS = 12


def _inputs(distributions, weights):
    require(type(distributions) in (list, tuple) and 1 <= len(distributions) <= MAX_ROWS,
            "distribution_count")
    require(type(weights) in (list, tuple) and len(weights) == len(distributions), "weights")
    clean = [probability(w) for w in weights]
    total = math.fsum(clean)
    require(abs(total - 1) <= 1e-12, "weights")
    return [(distribution(p), w / total) for p, w in zip(distributions, clean)]


def linear_pool_multiclass(distributions, weights):
    items = _inputs(distributions, weights)
    return distribution({k: math.fsum(w*p[k] for p,w in items) for k in LABELS})


def log_opinion_pool_multiclass(distributions, weights):
    """Preserve structural zeroes. A zero-weight member has no veto."""
    items = [(p, w) for p, w in _inputs(distributions, weights) if w]
    log_scores = {k:math.fsum(w*math.log(p[k]) for p,w in items)
                  for k in LABELS if all(p[k] > 0 for p,w in items)}
    require(log_scores, "disjoint_support")
    peak = max(log_scores.values())
    scaled = {k:math.exp(v - peak) for k,v in log_scores.items()}
    total = math.fsum(scaled.values())
    return distribution({k:scaled.get(k, 0.) / total for k in LABELS})


def canonical(value):
    require(type(value) is str and value.isascii(), "identity")
    return value.strip().lower()


def deduplicate_verified_predictions(rows, case, decision, known):
    """One batch, one fixture. Multiple deliveries never multiply a vote."""
    require(type(rows) is list and 1 <= len(rows) <= MAX_ROWS, "incomplete_panel")
    rows = ordered_rows(rows)
    for r in rows:
        shape(r, "case", "market", "model_name", "requested", "model", "source_id",
              "origin_trace", "request_id", "verified_model_id", "predicted_ts",
              "available_ts", "confidence", "probabilities", "history")
    groups = {}
    claims = {}
    for r in rows:
        require(r["case"] == case and r["market"] == "1X2", "scope")
        require(type(r["model_name"]) is str and 0 < len(r["model_name"].strip()) <= 96, "alias")
        mid = canonical(r["verified_model_id"])
        require(exact_model(r["requested"], r["model"]) and mid == r["model"], "identity")
        source = canonical(r["source_id"])
        require(SYNTHETIC_SOURCES.get(mid) == source, "untrusted_source")
        trace, request = (identifier(canonical(r[k])) for k in ("origin_trace","request_id"))
        # Simulation traces and request IDs are globally unique within their own
        # namespaces. An ID crossing a pinned source boundary invalidates the batch.
        owner = (source, mid)
        for kind, value in (("trace", trace), ("request", request)):
            require(claims.setdefault((kind, value), owner) == owner, "provenance_conflict")
        groups.setdefault(owner, []).append(r)

    require({m for _,m in groups} == set(MODELS), "incomplete_panel")
    for column in zip(*(ORIGINS[m] for _,m in groups)):
        require(len(set(column)) == len(groups), "shared_origin")

    members = {}
    for (_, mid), copies in sorted(groups.items()):
        # Compare canonical payloads, not names, delivery IDs or ordering.
        # History comparison must distinguish booleans from integers.
        original = None
        earliest = None
        for row in copies:
            created, _ = current_times(row["predicted_ts"], row["available_ts"], decision)
            require(known <= created, "prediction_before_snapshot")
            p = distribution(row["probabilities"])
            confidence = probability(row["confidence"])
            history = row["history"]
            require(type(history) is dict, "holdout_mismatch")
            payload = (p, confidence, json.dumps(history, sort_keys=True, separators=(",",":")))
            require(original is None or payload == original, "conflicting_replay")
            original = payload
            if earliest is None or created < earliest["time"]:
                earliest = dict(time=created, p=p, confidence=confidence, history=history)
        members[mid] = earliest
    return members


def decay_weights(times, cutoff, rate=math.log(2)/HALF_LIFE):
    """Relative to the newest eligible result. Never exponentiate a positive value."""
    rate = finite(rate, "decay")
    timestamp(cutoff)
    require(rate >= 0 and type(times) in (list,tuple) and times, "decay")
    require(all(timestamp(t) < cutoff for t in times), "future_result")
    newest = max(times)
    return [math.exp(-rate * (newest - t)) for t in times]


def history_cases(rows, case, league, cutoff):
    require(type(rows) is list and MIN_SAMPLE <= len(rows) <= 256, "small_holdout")
    cases = {}
    for o in ordered_rows(rows):
        shape(o, "id", "league", "market", "kickoff_ts", "finish_ts", "result_available_ts",
              "home_goals", "away_goals")
        key = identifier(o["id"])
        require(key != case and key not in cases, "holdout_overlap")
        require(o["league"] == league and o["market"] == "1X2", "holdout_scope")
        start, end, available = (timestamp(o[k]) for k in
                                 ("kickoff_ts","finish_ts","result_available_ts"))
        require(start < end <= available, "result_order")
        require(available < cutoff, "future_result")
        home, away = o["home_goals"], o["away_goals"]
        require(all(type(g) is int and 0 <= g <= 99 for g in (home, away)), "result_score")
        y = "1" if home > away else "2" if away > home else "X"
        cases[key] = (start, available, y)
    require({y for _,_,y in cases.values()} == set(LABELS), "missing_class")
    return cases


def brier(p, y):
    return math.fsum((p[k] - (k == y))**2 for k in LABELS)


def evidence(members, cases, cutoff):
    """Paired 1X2 Brier scores on the same known outcomes, no fallback for small samples."""
    dates = [date for _,date,_ in cases.values()]
    labels = [y for _,_,y in cases.values()]
    decay = decay_weights(dates, cutoff)
    mass = math.fsum(decay)
    ess = mass**2 / math.fsum(x*x for x in decay)
    require(ess >= MIN_SAMPLE, "insufficient_effective_history")

    def mean(values):
        return math.fsum(values) / len(values)

    def weighted(values):
        return math.fsum(w*v for w,v in zip(decay,values)) / mass

    def climate(average):
        freq = {k:average([int(y == k) for y in labels]) for k in LABELS}
        return average([brier(freq, y) for y in labels])

    baseline, recent = climate(mean), climate(weighted)
    require(min(baseline, recent) > 1e-12, "undefined_skill")
    profiles, scores = [], {}
    for mid, member in members.items():
        history = member["history"]
        require(history.keys() == cases.keys(), "holdout_mismatch")
        losses = []
        for key, (start, _, y) in cases.items():
            item = history[key]
            shape(item, "predicted_ts","available_ts","probabilities")
            current_times(item["predicted_ts"], item["available_ts"], start)
            losses.append(brier(distribution(item["probabilities"]), y))
        score, decayed = mean(losses), weighted(losses)
        require(score < baseline and decayed < recent, "low_skill")
        scores[mid] = 1 - decayed / recent
        profiles.append(normalize(losses))
    dependence = max(abs(math.fsum(a*b for a,b in zip(x,y))) for x,y in combinations(profiles,2))
    require(dependence < MAX_CORRELATION, "dependent_errors")
    # Fixed beta=1, positive skills <=1. The three weights are in [0.155,0.577].
    best = max(scores.values())
    raw = {m:math.exp(skill - best) for m,skill in scores.items()}
    denom = math.fsum(raw.values())
    return {m:v/denom for m,v in raw.items()}, ess, dependence


def evaluate_1x2(row):
    shape(row, "schema","synthetic","case","market","product","league","decision_ts",
          "kickoff_ts","snapshot","holdout","responses")
    require(row["schema"] == "panel.v4" and row["synthetic"] is True, "synthetic_only")
    require(row["product"] == "football" and row["market"] == "1X2", "market")
    case, league = identifier(row["case"]), identifier(row["league"])
    decision = timestamp(row["decision_ts"])
    require(decision < timestamp(row["kickoff_ts"]), "not_prematch")
    known, reference, market = snapshot(row["snapshot"], case, decision)
    members = deduplicate_verified_predictions(row["responses"], case, decision, known)
    require(all(m["confidence"] >= MIN_CONFIDENCE for m in members.values()), "low_confidence")
    # No historical outcome may have become available after any current prediction.
    cutoff = min(m["time"] for m in members.values())
    cases = history_cases(row["holdout"], case, league, cutoff)
    weights, sample, corr = evidence(members, cases, cutoff)
    predictions = [v["p"] for v in members.values()]
    for k in LABELS:
        vals = [p[k] for p in predictions]
        require(within(MAX_SPREAD, *vals), "disagreement")
        require(all(within(MAX_DEVIATION, p, ref[k]) for p in vals for ref in (reference, market)),
                "reference_conflict")
    w = [weights[m] for m in members]
    linear = linear_pool_multiclass(predictions, w)
    log = log_opinion_pool_multiclass(predictions, w)
    require(all(within(MAX_DEVIATION, pool[k], ref[k])
                for pool in (linear, log) for ref in (reference, market) for k in LABELS),
            "pool_conflict")
    check_pools(row["snapshot"]["markets"], linear, log)
    return dict(status="SHADOW_ONLY", reason="synthetic_checks_passed", synthetic=True,
                product="football", market="1X2", linear=linear, logarithmic=log,
                reference=reference, weights=weights, unique_count=len(members),
                duplicates_count=len(row["responses"]) - len(members), sample=len(cases),
                effective_sample=sample, max_abs_brier_correlation=corr)
