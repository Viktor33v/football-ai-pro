"""Local synthetic challenges. No dependency on any external V5 implementation."""
from copy import deepcopy
import json
from pathlib import Path

import prematch
from shadow_integration import ShadowRun

HERE = Path(__file__).resolve().parent
NAMES = ("football", "tactic", "gol")
PANEL = (HERE / "outcomes.example.json").read_bytes()
FEEDS = (HERE / "feeds.example.json").read_bytes()
PRODUCTS = tuple((HERE / (name + ".snapshot.example.json")).read_bytes() for name in NAMES)
OK = "synthetic_checks_passed"


def encode(row):
    return json.dumps(row, allow_nan=False).encode()


def _rename_history(rows, prefix, copy):
    for item in rows["holdout"][:]:
        key = item["id"]
        new = prefix + key
        if copy:
            rows["holdout"].append(dict(item, id=new))
        else:
            item["id"] = new
        for member in rows["responses"]:
            history = member["history"]
            history[new] = deepcopy(history[key]) if copy else history.pop(key)


def _low_distance(rows):
    # Different bits produce weakly correlated loss series despite very
    # close predictions. This is a counterexample, not a fitted detector.
    for bit, member in enumerate(rows["responses"][:2]):
        for i, item in enumerate(member["history"].values()):
            winner = max(item["probabilities"], key=item["probabilities"].get)
            residual = .13 + .0005*((i >> bit) % 2)
            item["probabilities"] = {k:1-2*residual if k == winner else residual for k in ("1","X","2")}


def _independent_tie(rows):
    for i, member in enumerate(rows["responses"]):
        member.update(request_id=f"sim-equal-request-{i}", origin_trace=f"sim-equal-trace-{i}",
                      probabilities={"1":.48, "X":.26, "2":.26})


def panel_for(name):
    rows = json.loads(PANEL)
    a, b, c = rows["responses"]
    if name == "control":
        return rows
    if name == "different_sources_same_current":
        _independent_tie(rows)
    elif name == "reordered":
        rows["holdout"].reverse()
        rows["responses"].reverse()
    elif name == "alias":
        rows["responses"].append(dict(a, model_name="same record again"))
    elif name == "padded_holdout":
        _rename_history(rows, "sim-extra-", True)
    elif name == "relabeled_holdout":
        _rename_history(rows, "sim-label-", False)
    elif name == "duplicated_id":
        rows["holdout"].append(rows["holdout"][0])
    elif name == "old_history":
        for event in rows["holdout"]:
            for k in ("kickoff_ts","finish_ts","result_available_ts"):
                event[k] -= 365*86400
        for member in rows["responses"]:
            for item in member["history"].values():
                for k in ("predicted_ts","available_ts"):
                    item[k] -= 365*86400
    elif name == "near_clone":
        _low_distance(rows)
    elif name == "exact_clone":
        b["history"] = a["history"]
    elif name == "shared_trace":
        b["origin_trace"] = a["origin_trace"]
    elif name == "shared_request":
        c["request_id"] = b["request_id"]
    elif name == "new_delivery_id":
        a["request_id"] = "sim-unlisted-request"
    elif name == "copied_current":
        b["probabilities"] = a["probabilities"]
    elif name == "trial_splice":
        b.update(panel_for("different_sources_same_current")["responses"][1])
    elif name == "conflicting_replay":
        rows["responses"].append(dict(a, probabilities=c["probabilities"]))
    elif name == "future_result":
        rows["holdout"][0]["result_available_ts"] = a["predicted_ts"]
    elif name == "at_kickoff":
        first = rows["holdout"][0]
        c["history"][first["id"]]["available_ts"] = first["kickoff_ts"]
    elif name == "late_prediction":
        b["available_ts"] = rows["decision_ts"]
    elif name == "simultaneous":
        rows["snapshot"]["available_ts"] = a["predicted_ts"]
    elif name == "unlisted_snapshot":
        rows["snapshot"]["markets"]["cards_o45"] = .22
    elif name == "weak_confidence":
        c["confidence"] = .79
    else:
        raise ValueError("unknown probe")
    return rows


# Fixed expectations for this independent experiment, never a Claude V5 verdict.
CASES = {
    "control":(OK, OK),
    "different_sources_same_current":(OK, OK),
    "reordered":(OK, OK),
    "alias":(OK, OK),
    "padded_holdout":(OK, "unregistered_cohort"),
    "relabeled_holdout":(OK, "unregistered_cohort"),
    "duplicated_id":("holdout_overlap", "holdout_overlap"),
    "old_history":(OK, "unregistered_cohort"),
    "near_clone":(OK, "unregistered_history"),
    "exact_clone":("dependent_errors", "dependent_errors"),
    "shared_trace":("provenance_conflict", "provenance_conflict"),
    "shared_request":("provenance_conflict", "provenance_conflict"),
    "new_delivery_id":(OK, "unregistered_delivery"),
    "copied_current":(OK, "unregistered_delivery"),
    "trial_splice":(OK, "unregistered_delivery"),
    "conflicting_replay":("conflicting_replay", "conflicting_replay"),
    "future_result":("future_result", "future_result"),
    "at_kickoff":("future_data", "future_data"),
    "late_prediction":("future_data", "future_data"),
    "simultaneous":(OK, "ambiguous_snapshot_time"),
    "unlisted_snapshot":(OK, "unregistered_snapshot"),
    "weak_confidence":("low_confidence", "low_confidence"),
}


def compare(name):
    raw = encode(panel_for(name))
    return prematch.audit(raw, FEEDS), ShadowRun().evaluate(raw, *PRODUCTS)


if __name__ == "__main__":
    for name, expected in CASES.items():
        results = compare(name)
        actual = tuple(v["reason"] for v in results)
        if actual != expected:
            raise SystemExit("unexpected result in " + name)
        print(name, *actual)
