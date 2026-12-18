"""Read-only synthetic model diagnostics. No prediction publication or voting."""
from itertools import combinations
from decimal import Decimal
import json
from math import fsum

from benchmark import parse
from quality import (Reject, require, shape, identifier, probability, ordered_rows, normalize, within,
                     LABELS, exact,
                     MIN_SAMPLE, MIN_CONFIDENCE, MAX_SPREAD, MAX_DEVIATION, MAX_CORRELATION)
from offline import isolated
from registry import MODELS, ORIGINS, exact_model
from tasks import shadow

LEGACY_MAX_INPUT = 32768
MAX_INPUT = 262144
TARGETS = {"football":("goals_over25","both_score"),
           "tactic":("corners_over85","corners_over95","cards_over35"),
           "gol":("first_over05","second_over05")}


def evaluate(row):
    shape(row,"schema","synthetic","case","product","market","snapshot","holdout","responses")
    require(row["schema"] == "panel.v3" and row["synthetic"] is True,"synthetic_only")
    case = identifier(row["case"])
    product, market = row["product"], row["market"]
    require(type(product) is str and product in TARGETS and market in TARGETS[product],"market")
    snapshot = row["snapshot"]
    require(type(snapshot) is dict and snapshot.get("schema") in ("shadow.v1","exports.v1"),"snapshot")
    estimates = shadow(json.dumps(snapshot,allow_nan=False))[product]
    require(market in estimates,"market_unavailable")
    reference = estimates[market]

    holdout = row["holdout"]
    require(type(holdout) is list and MIN_SAMPLE <= len(holdout) <= 256,"small_holdout")
    ids, labels = set(), []
    for observation in holdout:
        shape(observation,"id","outcome")
        sample = identifier(observation["id"])
        require(sample != case and sample not in ids,"holdout_overlap")
        ids.add(sample)
        y = observation["outcome"]
        require(type(y) is int and y in (0,1),"outcome")
        labels.append(y)
    require(len(set(labels)) == 2,"single_class")
    prevalence = sum(labels) / len(labels)
    baseline = prevalence * (1 - prevalence)

    members = row["responses"]
    require(type(members) is list and len(members) == len(MODELS),"incomplete_panel")
    # Prioritize schema and identity for the entire panel before scoring anyone.
    members = ordered_rows(members)
    for member in members:
        shape(member,"requested","model","publisher","family","response_id","case",
              "product","market","probability","confidence","history")
    require(all(exact_model(m["requested"], m["model"]) for m in members), "identity")
    models, responses, publishers, families = set(), set(), set(), set()
    vectors, predictions, errors = [], [], []
    for member in members:
        requested = member["requested"]
        require(requested not in models,"duplicate_model")
        models.add(requested)
        publisher, family = ORIGINS[requested]
        require((member["publisher"],member["family"]) == (publisher,family),"origin")
        require(publisher not in publishers and family not in families,"shared_origin")
        publishers.add(publisher)
        families.add(family)
        response = identifier(member["response_id"])
        require(response not in responses,"duplicate_response")
        responses.add(response)
        require((member["case"],member["product"],member["market"]) ==
                (case,product,market),"scope")
        require(probability(member["confidence"]) >= MIN_CONFIDENCE,"low_confidence")
        predictions.append(probability(member["probability"]))
        # All models must refer to the exact same set of earlier observations.
        history = member["history"]
        require(type(history) is dict and history.keys() == ids,"holdout_mismatch")
        absolute = [abs(probability(history[o["id"]])-o["outcome"]) for o in holdout]
        brier = fsum(x*x for x in absolute)/len(absolute)
        require(brier < baseline, "low_skill")
        errors.append(brier)
        vectors.append(normalize(absolute))

    # A negative diagnostic is not proof of statistical independence.
    correlation = max(abs(fsum(a*b for a,b in zip(x,y))) for x,y in combinations(vectors,2))
    require(correlation < MAX_CORRELATION, "dependent_errors")
    require(within(MAX_SPREAD, *predictions), "disagreement")
    require(all(within(MAX_DEVIATION, p, reference) for p in predictions), "reference_conflict")
    return dict(status="SHADOW_ONLY", reason="synthetic_checks_passed", synthetic=True,
                product=product, market=market, reference=reference, sample=len(ids),
                max_abs_error_correlation=correlation, worst_brier=max(errors))


def _check_wire_limits(raw, result):
    """Do not let conversion to float hide a just-over-limit JSON number.

    Only called on a validated panel. Repeated deliveries are checked for
    safety, never used to compute another weight or vote.
    """
    wire = parse(raw, parse_float=Decimal)
    reference = result["reference"]
    if wire["schema"] == "panel.v3":
        values = [r["probability"] for r in wire["responses"]]
        require(within(MAX_SPREAD, *values), "disagreement")
        require(all(within(MAX_DEVIATION, v, reference) for v in values), "reference_conflict")
        return

    def normalized(distribution):
        p = {k: exact(distribution[k]) for k in LABELS}
        require(all(0 <= v <= 1 for v in p.values()), "probability")
        total = sum(p.values())
        require(total > 0, "probability_mass")
        return {k:v/total for k,v in p.items()}

    market = normalized(wire["snapshot"]["markets"]["1X2"])
    members = [normalized(r["probabilities"]) for r in wire["responses"]]
    for k in LABELS:
        require(within(MAX_DEVIATION, reference[k], market[k]), "market_reference")
        require(within(MAX_SPREAD, *(p[k] for p in members)), "disagreement")
        require(all(within(MAX_DEVIATION, p[k], ref[k])
                    for p in members for ref in (market, reference)), "reference_conflict")
        require(all(within(MAX_DEVIATION, result[name][k], market[k])
                    for name in ("linear", "logarithmic")), "pool_conflict")


@isolated()
def decide(raw):
    """Untrusted data produces only safe labels on abstention. No fallback score."""
    try:
        if type(raw) is str:
            raw = raw.encode("utf-8")
        require(type(raw) is bytes and len(raw) <= MAX_INPUT,"size")
        row = parse(raw)
        if type(row) is dict and row.get("schema") == "panel.v4":
            from ensemble import evaluate_1x2
            result = evaluate_1x2(row)
        else:
            require(len(raw) <= LEGACY_MAX_INPUT, "size")
            result = evaluate(row)
        _check_wire_limits(raw, result)
        return result
    except Reject as exc:
        return dict(status="ABSTAIN",reason=exc.args[0])
    except (ValueError, TypeError, RecursionError, OverflowError):
        return dict(status="ABSTAIN",reason="invalid_input")
