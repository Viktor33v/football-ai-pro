"""Pure validation of synthetic pre-match snapshots. Integer UTC seconds only."""
import json
import math
import re
from fractions import Fraction

from benchmark import TOLERANCE, poisson
from numeric import finite

LABELS = ("1", "X", "2")
MAX_AGE = 3600
MIN_SAMPLE = 32
MIN_CONFIDENCE = .80
MAX_SPREAD = .08
MAX_DEVIATION = .08
MAX_CORRELATION = .90


class Reject(ValueError):
    pass


def require(condition, code):
    if not condition:
        raise Reject(code)


def shape(row, *keys):
    require(type(row) is dict and row.keys() == set(keys), "schema")


def ordered_rows(rows):
    """Canonical order even for malformed replies with the same model ID."""
    return sorted(rows, key=lambda r: json.dumps(r, sort_keys=True, separators=(",", ":"),
                                                  allow_nan=False))


def identifier(value):
    require(type(value) is str and re.fullmatch(r"sim-[a-z0-9-]{1,48}", value), "identifier")
    return value


def probability(value):
    value = finite(value, "probability")
    require(0 <= value <= 1, "probability")
    return value


def exact(value):
    """Exact JSON decimal or the shortest round-trip representation of a float."""
    return Fraction(str(value)) if type(value) is float else Fraction(value)


def within(limit, *values):
    """Inclusive span, without binary subtraction or a threshold-widening epsilon."""
    numbers = tuple(map(exact, values))
    return max(numbers) - min(numbers) <= exact(limit)


def distribution(values):
    shape(values, *LABELS)
    clean = {key: probability(values[key]) for key in LABELS}
    mass = math.fsum(clean.values())
    require(within(TOLERANCE, sum(map(exact, clean.values())), 1), "probability_mass")
    return {key: value / mass for key, value in clean.items()}


def timestamp(value):
    # Booleans, floats, milliseconds, and unrepresentable UTC dates are invalid.
    require(type(value) is int and 0 < value <= 253402300799, "timestamp")
    return value


def current_times(created, available, cutoff):
    created, available, cutoff = map(timestamp, (created, available, cutoff))
    require(created <= available, "time_order")
    require(available < cutoff, "future_data")
    require(cutoff - created <= MAX_AGE, "stale")
    return created, available


def normalize(errors):
    require(len(errors) >= MIN_SAMPLE, "small_holdout")
    mean = math.fsum(errors) / len(errors)
    centered = [x - mean for x in errors]
    norm = math.sqrt(math.fsum(x*x for x in centered))
    require(norm > 1e-12, "independence_unknown")
    return [v / norm for v in centered]


def score_reference(home, away):
    """Independent Poisson marginals and the four low-score DC adjustments."""
    for rate in (home, away):
        require(type(rate) in (int, float) and 0 <= rate <= 20, "goal_rate")
    h = [poisson(home, i) for i in range(96)]
    a = [poisson(away, i) for i in range(96)]
    # At rates <= 20 the omitted mass is below double precision.
    wins = math.fsum(mass * math.fsum(a[:i]) for i, mass in enumerate(h))
    losses = math.fsum(mass * math.fsum(h[:i]) for i, mass in enumerate(a))
    draw = math.fsum(x*y for x, y in zip(h, a))
    shift = -.05 * home * away * h[0] * a[0]
    return distribution({"1":wins + shift, "X":draw - 2*shift, "2":losses + shift})


def check_markets(row):
    """Required probabilities all describe one pre-match snapshot and regulation time."""
    shape(row, "1X2", "1X", "X2", "12", "dnb_push", "o05", "o15", "o25", "u25", "o35",
          "btts", "no_btts", "first_o05", "second_o05", "corners_o85", "corners_o95",
          "cards_o35", "cards_o45")
    normalized = distribution(row["1X2"])
    result = {k: exact(v) for k, v in normalized.items()}
    m = {k: exact(probability(v)) for k, v in row.items() if k != "1X2"}

    def same(x, y):
        require(within(TOLERANCE, x, y), "market_identity")

    def le(x, y):
        require(x <= y + exact(TOLERANCE), "market_bound")

    for pair, excluded in (("1X","2"), ("X2","1"), ("12","X")):
        same(m[pair] + result[excluded], 1)
    same(m["dnb_push"], result["X"])
    same(m["o25"] + m["u25"], 1)
    same(m["btts"] + m["no_btts"], 1)
    for low, high in (("o05","o15"), ("o15","o25"), ("o25","o35"),
                      ("corners_o85","corners_o95"), ("cards_o35","cards_o45")):
        le(m[high], m[low])
    check_draw(m, result["X"], "market_bound")
    check_halves(m, "market_bound", TOLERANCE)
    return normalized


def check_draw(markets, draw, reason):
    """The supplied totals/BTTS and a replacement draw must admit one score law."""
    m = {k: exact(markets[k]) for k in ("o05", "o15", "o25", "o35", "btts")}
    draw = exact(draw)
    tolerance = exact(TOLERANCE)

    def le(x, y):
        require(x <= y + tolerance, reason)

    # A scoreless game is a draw. A non-zero draw implies BTTS.
    le(1 - m["o05"], draw)
    le(draw - (1 - m["o05"]), m["btts"])
    le(m["btts"], m["o15"])
    # BTTS with a winner needs at least three goals. A scoring draw
    # needs exactly two or at least four (three goals cannot be tied).
    scoring_draw = draw - (1 - m["o05"])
    le(m["btts"], scoring_draw + m["o25"])
    le(scoring_draw, m["o15"] - m["o25"] + m["o35"])


def check_halves(markets, reason, tolerance):
    """The match event is the union. Scoring in both halves needs >=2 goals."""
    m = {k: exact(markets[k]) for k in ("o05", "o15", "first_o05", "second_o05")}

    def le(x, y):
        require(x <= y + exact(tolerance), reason)

    first, second = m["first_o05"], m["second_o05"]
    le(max(first, second), m["o05"])
    le(m["o05"], first + second)
    le(first + second - m["o05"], m["o15"])


def check_pools(markets, linear, logarithmic):
    # Only the draw depends on the totals and BTTS. Either side may win
    # any non-draw score class. Old double chances belong to the old 1X2.
    check_draw(markets, linear["X"], "linear_market_conflict")
    check_draw(markets, logarithmic["X"], "log_market_conflict")


def snapshot(row, case, decision):
    shape(row, "case", "observed_ts", "available_ts", "home", "away", "markets")
    require(row["case"] == case, "scope")
    _, known = current_times(row["observed_ts"], row["available_ts"], decision)
    market = check_markets(row["markets"])
    reference = score_reference(row["home"], row["away"])
    require(all(within(MAX_DEVIATION, reference[k], market[k]) for k in LABELS),
            "market_reference")
    return known, reference, market
