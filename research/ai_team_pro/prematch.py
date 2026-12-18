"""Fail-closed, read-only check of three synthetic feeds against one panel.v4."""
import argparse
from decimal import Decimal
import json
import math
from pathlib import Path

from benchmark import TOLERANCE, parse
from offline import isolated
import panel
from quality import (MAX_DEVIATION, Reject, check_draw, check_halves, check_markets,
                     check_pools, current_times, exact, require, shape, timestamp, within)
from tasks import Snapshot, export_projection, poisson_tail, shadow

MAX_FEEDS = 4096
PRODUCTS = (("football", "rates", "goals"), ("tactic", "corners", "cards"),
            ("gol", "rates", "goals"))
# Market names are pinned. In particular pick 0 for corners means over 8.5.
KEYS = {"goals_over25": "o25", "both_score": "btts", "first_over05": "first_o05",
        "second_over05": "second_o05", "corners_over85": "corners_o85",
        "corners_over95": "corners_o95", "cards_over35": "cards_o35"}


def _project(feeds, row):
    shape(feeds, "schema", "synthetic", "football", "tactic", "gol")
    require(feeds["schema"] == "feeds.v4" and feeds["synthetic"] is True, "synthetic_only")
    observed = row["snapshot"]["observed_ts"]
    for name, *fields in PRODUCTS:
        source = feeds[name]
        shape(source, "case", "league", "kickoff_ts", "observed_ts", "available_ts", *fields)
        require(timestamp(source["kickoff_ts"]) == row["kickoff_ts"] and
                source["case"] == row["case"] and source["league"] == row["league"],
                "feed_scope")
        _, known = current_times(source["observed_ts"], source["available_ts"], row["decision_ts"])
        # Even a correction known before the decision may be too late for this snapshot.
        require(known < observed, "late_feed")
    f, t, g = feeds["football"], feeds["tactic"], feeds["gol"]
    shape(f["rates"], "home", "away")
    shape(g["rates"], "first", "second")
    for source, indices in ((f, ("2", "3")), (g, ("0",))):
        shape(source["goals"], "p")
        shape(source["goals"]["p"], *indices)
    return dict(schema="exports.v1", synthetic=True, rates={**f["rates"], **g["rates"]},
                goals={"p": {**f["goals"]["p"], **g["goals"]["p"]}},
                corners=t["corners"], cards=t["cards"])


def _references(x, outputs):
    ref = {KEYS[key]: outputs[product][key]
           for product, keys in panel.TARGETS.items() for key in keys}
    # Same low-score Dixon-Coles scenario as panel.v4. At rho=-.05,
    # P00 and P11 gain delta each, P01 and P10 lose delta each.
    total = x.home + x.away
    delta = .05 * x.home * x.away * math.exp(-total)
    ref.update(o05=-math.expm1(-total) - delta, o15=poisson_tail(total, 2) + delta,
               o35=poisson_tail(total, 4), cards_o45=poisson_tail(x.cards, 5),
               btts=outputs["football"]["both_score_dc_rho_minus_005"])
    return ref


def _compare(export, snapshot, result, wire_export, wire_snapshot):
    # The ordinary parser enforces finite double precision and rejects underflow.
    # Preserve wire tokens separately so 0.66000000000000001 cannot become 0.66.
    raw_rates, raw_base = export_projection(wire_export)
    rates, baselines = export_projection(export)
    Snapshot.from_row(rates)
    require(all(within(TOLERANCE, raw_rates[k], wire_snapshot[k]) for k in ("home", "away")),
            "feed_rate")
    totals = (exact(raw_rates["home"]) + exact(raw_rates["away"]),
              exact(raw_rates["first"]) + exact(raw_rates["second"]),
              exact(wire_snapshot["home"]) + exact(wire_snapshot["away"]))
    require(within(TOLERANCE, *totals), "half_rates")
    # Use the panel's exact rates after the tolerance check, including at the DC boundary.
    goals = dict(export["rates"], home=snapshot["home"], away=snapshot["away"])
    x = Snapshot.from_row(dict(rates, **goals))
    estimates = shadow(json.dumps(dict(export, rates=goals), allow_nan=False))
    reference = _references(x, estimates)
    # Poisson half marginals and DC match probabilities are separate estimates.
    # Suppress the entire result if they cannot describe the same match.
    check_halves(reference, "half_reference_conflict", 0)
    markets = snapshot["markets"]
    supplied = {KEYS[name]: p for name, p in baselines.items()}
    wire = {KEYS[name]: p for name, p in raw_base.items()}
    for key, value in reference.items():
        require(within(MAX_DEVIATION, value, wire_snapshot["markets"][key], wire.get(key, value)),
                "feed_deviation")
    # Cross-check the five supplied probabilities as a single replacement set.
    merged = dict(markets, **supplied)
    merged.update(u25=1 - merged["o25"], no_btts=1 - merged["btts"])
    check_markets(merged)
    check_draw(reference, result["reference"]["X"], "reference_market_conflict")
    check_pools(reference, result["linear"], result["logarithmic"])
    check_pools(merged, result["linear"], result["logarithmic"])
    return dict(reference=reference, input=supplied,
                difference={k: reference[k] - p for k, p in supplied.items()})


@isolated()
def audit(raw_panel, raw_feeds):
    """A single all-or-nothing diagnostic. Never expose a partial prediction."""
    try:
        require(type(raw_panel) is bytes and len(raw_panel) <= panel.MAX_INPUT and
                type(raw_feeds) is bytes and len(raw_feeds) <= MAX_FEEDS, "size")
        row = parse(raw_panel)
        require(type(row) is dict and row.get("schema") == "panel.v4", "panel_version")
        result = panel.decide(raw_panel)
        if result["status"] != "SHADOW_ONLY":
            return result
        export = _project(parse(raw_feeds), row)
        wire_export = _project(parse(raw_feeds, parse_float=Decimal), row)
        wire_snapshot = parse(raw_panel, parse_float=Decimal)["snapshot"]
        checks = _compare(export, row["snapshot"], result, wire_export, wire_snapshot)
        return dict(result, products=checks)
    except Reject as exc:
        return dict(status="ABSTAIN", reason=exc.args[0])
    except (ValueError, TypeError, RecursionError, OverflowError):
        return dict(status="ABSTAIN", reason="invalid_input")


def _read(path, limit):
    if str(path).startswith(("//", "\\\\")) or path.is_symlink() or not path.is_file():
        raise OSError
    with path.open("rb") as stream:
        return stream.read(limit + 1)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("panel", type=Path)
    parser.add_argument("feeds", type=Path)
    args = parser.parse_args()
    try:
        decision = audit(_read(args.panel, panel.MAX_INPUT), _read(args.feeds, MAX_FEEDS))
    except OSError:
        decision = dict(status="ABSTAIN", reason="input_file")
    print(json.dumps(decision, allow_nan=False, sort_keys=True))
