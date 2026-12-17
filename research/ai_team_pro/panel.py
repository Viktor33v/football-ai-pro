"""Read-only synthetic model diagnostics. No prediction publication or voting."""
from itertools import combinations
import json
from math import fsum, sqrt
import re

from benchmark import parse
from numeric import finite
from offline import isolated
from registry import MODELS, ORIGINS, exact_model
from tasks import shadow

MAX_INPUT = 32768
MIN_SAMPLE = 32
MIN_CONFIDENCE = .80
MAX_SPREAD = .08
MAX_DEVIATION = .08
MAX_CORRELATION = .90
TARGETS = {"football":("goals_over25","both_score"),
           "tactic":("corners_over85","corners_over95","cards_over35"),
           "gol":("first_over05","second_over05")}


class Reject(ValueError):
    pass


def require(condition, code):
    if not condition:
        raise Reject(code)


def shape(row, *keys):
    require(type(row) is dict and row.keys() == set(keys), "schema")


def identifier(value):
    require(type(value) is str and re.fullmatch(r"sim-[a-z0-9-]{1,48}",value), "identifier")
    return value


def probability(value):
    value = finite(value,"probability")
    require(0 <= value <= 1, "probability")
    return value


def normalize(errors):
    require(len(errors) >= MIN_SAMPLE, "small_holdout")
    mean = fsum(errors)/len(errors)
    centered = [x-mean for x in errors]
    norm = sqrt(fsum(x*x for x in centered))
    require(norm > 1e-12, "independence_unknown")
    return [v/norm for v in centered]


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
    models, responses, publishers, families = set(), set(), set(), set()
    vectors, predictions, errors = [], [], []
    for member in members:
        shape(member,"requested","model","publisher","family","response_id","case",
              "product","market","probability","confidence","history")
        requested = member["requested"]
        require(exact_model(requested,member["model"]),"identity")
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
    require(max(predictions)-min(predictions) <= MAX_SPREAD, "disagreement")
    require(all(abs(p-reference) <= MAX_DEVIATION for p in predictions), "reference_conflict")
    return dict(status="SHADOW_ONLY", reason="synthetic_checks_passed", synthetic=True,
                product=product, market=market, reference=reference, sample=len(ids),
                max_abs_error_correlation=correlation, worst_brier=max(errors))


@isolated()
def decide(raw):
    """Untrusted data produces only safe labels on abstention. No fallback score."""
    try:
        if type(raw) is str:
            raw = raw.encode("utf-8")
        require(type(raw) is bytes and len(raw) <= MAX_INPUT,"size")
        return evaluate(parse(raw))
    except Reject as exc:
        return dict(status="ABSTAIN",reason=exc.args[0])
    except (ValueError, TypeError, RecursionError, OverflowError):
        return dict(status="ABSTAIN",reason="invalid_input")
