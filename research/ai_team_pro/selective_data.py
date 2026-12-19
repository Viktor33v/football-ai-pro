"""Fixed synthetic V5 cohort. Forecasts have no access to the outcome stream."""
from dataclasses import dataclass
import hashlib
import math
import random
from types import MappingProxyType

from quality import current_times, identifier, probability, require, timestamp

# Home, away, first half followed by second half. Each column of the projection
# below is one possible regulation score path, never a set of independent bets.
SCORES = (
    (0, 0, 0, 0), (1, 0, 0, 0), (0, 0, 1, 0), (0, 1, 0, 0), (0, 0, 0, 1),
    (1, 0, 1, 0), (0, 0, 2, 0), (0, 1, 0, 1), (0, 2, 0, 0), (1, 1, 0, 0),
    (0, 0, 1, 1), (1, 0, 0, 1), (0, 1, 1, 0), (2, 0, 0, 1), (1, 0, 1, 1),
    (0, 1, 1, 1), (1, 1, 0, 1), (1, 1, 1, 1), (0, 0, 2, 2), (1, 0, 2, 0),
    (0, 2, 0, 1), (2, 0, 1, 1), (1, 1, 0, 2), (2, 1, 1, 1), (0, 2, 2, 0),
)
BINARY = ("P1", "X", "P2", "first_o05", "first_o15", "second_o15", "both_halves",
          "btts", "o25", "home_minus15", "home_plus15", "away_minus15", "away_plus15")
MARKETS = ("1X2",) + BINARY
SOURCES = ("sim-alpha", "sim-beta", "sim-gamma")
WEEK = 604800
START = 1546300800
PER_WEEK = 10
# Consecutive, disjoint weekly blocks. Boundaries cannot be supplied by the caller.
WINDOWS = MappingProxyType({"train": (0, 80), "cal_fit": (80, 132),
                            "cal_gate": (132, 652), "holdout": (652, 808)})
SEED = 5031701


def settle(score):
    require(type(score) is tuple and len(score) == 4 and
            all(type(x) is int and 0 <= x <= 99 for x in score), "score")
    h, a, h2, a2 = score
    diff = h + h2 - a - a2
    first, second = h + a, h2 + a2
    flags = (diff > 0, diff == 0, diff < 0, first > 0, first > 1, second > 1,
             first > 0 and second > 0, h+h2 > 0 and a+a2 > 0, first+second > 2,
             diff >= 2, diff >= -1, diff <= -2, diff <= 1)
    return (flags.index(True), *map(int, flags))


COLUMNS = tuple(tuple(i for i, s in enumerate(SCORES) if settle(s)[j])
                for j in range(1, len(MARKETS)))


def check_law(law):
    require(type(law) is tuple and len(law) == len(SCORES) and
            abs(math.fsum(map(probability, law)) - 1) <= 1e-12, "joint_law")


def project(law):
    check_law(law)
    yes = tuple(math.fsum(law[i] for i in ids) for ids in COLUMNS)
    require(all(0 <= p <= 1 for p in yes), "projection")
    return (yes[:3], *((1-p, p) for p in yes))


@dataclass(frozen=True)
class Forecast:
    case: str
    league: str
    home: str
    away: str
    kickoff: int
    cutoff: int
    created: int
    available: int
    decision: int
    sources: tuple
    requests: tuple
    laws: tuple

    @property
    def week(self):
        return (self.kickoff - START) // WEEK


@dataclass(frozen=True)
class Result:
    case: str
    finish: int
    available: int
    score: tuple


def indices(phase):
    start, stop = WINDOWS[phase]
    return range(start * PER_WEEK, stop * PER_WEEK)


def _rng(i, lane):
    return random.Random((SEED + i) * 100 + lane)


def _context(i):
    rng = _rng(i, 0)
    first, second = rng.sample(range(len(SCORES)), 2)
    return first, second, rng.uniform(.12, .98), rng.uniform(.04, .60)


def _law(context, noise=0., extra=0.):
    a, b, strength, secondary = context
    s = min(.995, max(.01, strength + noise))
    t = min(.9, max(.01, secondary + extra)) * (1-s)
    rest = (1-s-t) / len(SCORES)
    return tuple(rest + s*(j == a) + t*(j == b) for j in range(len(SCORES)))


def forecast(i):
    """Three mock forecasts with a common signal. No independent-source claim."""
    w, k = divmod(i, PER_WEEK)
    start = START + w*WEEK + k*7200
    context = _context(i)
    laws = []
    for lane, magnitude in enumerate((.15, .20, .24), 1):
        rng = _rng(i, lane)
        laws.append(_law(context, rng.uniform(-magnitude, magnitude), rng.uniform(-.2, .2)))
    return Forecast(f"sim-game-{i}", "sim-league", f"sim-team-{k}",
                    f"sim-team-{10+(k+w)%10}", start, start-1800, start-900,
                    start-600, start-300, SOURCES, tuple(f"sim-{i}-{j}" for j in range(3)),
                    tuple(laws))


def result(i):
    """One common shock per week and a separate categorical draw per match."""
    start = START + (i//PER_WEEK)*WEEK + (i%PER_WEEK)*7200
    shock = _rng(i//PER_WEEK, 20).uniform(-.09, .09)
    law = _law(_context(i), shock)
    score = _rng(i, 21).choices(SCORES, weights=law)[0]
    return Result(f"sim-game-{i}", start+6900, start+7500, score)


def digest(rows):
    h = hashlib.sha256()
    for r in rows:
        h.update(repr(r).encode("ascii") + b"\n")
    return h.hexdigest()


def verify_forecasts(phase, rows):
    """Reject drops, relabelled repeats and changes under new delivery IDs."""
    ids = indices(phase)
    require(type(rows) is tuple and len(rows) == len(ids), "cohort_size")
    fixtures, claims, games = set(), set(), set()
    for i, row in zip(ids, rows):
        require(type(row) is Forecast, "forecast")
        identifier(row.case)
        key = (row.league, timestamp(row.kickoff), row.home, row.away)
        require(key not in fixtures and row.case not in games, "duplicate_fixture")
        games.add(row.case)
        fixtures.add(key)
        current_times(row.created, row.available, row.decision)
        require(timestamp(row.cutoff) < row.created and row.decision < row.kickoff, "late")
        require(row.sources == SOURCES and len(row.laws) == len(SOURCES), "provenance")
        for rid in row.requests:
            require(identifier(rid) not in claims, "replay")
            claims.add(rid)
        for law in row.laws:
            check_law(law)
        require(repr(row) == repr(forecast(i)), "unsealed_forecast")


def verified_results(phase, rows, labels):
    """Only join outcomes after freezing this phase's predictions."""
    require(type(labels) is tuple and len(rows) == len(labels) == len(indices(phase)), "cohort_size")
    verify_forecasts(phase, rows)
    boundary = START + WINDOWS[phase][1]*WEEK - 1800
    settled = []
    for i, row, label in zip(indices(phase), rows, labels):
        require(type(label) is Result and label.case == row.case, "join")
        require(row.kickoff < timestamp(label.finish) <= timestamp(label.available) < boundary,
                "future_result")
        target = settle(label.score)
        require(label == result(i), "unsealed_outcome")
        settled.append(target)
    return tuple(settled)
