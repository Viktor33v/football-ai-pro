"""Risk, proper scores and week-cluster inference for paired research predictions."""
from dataclasses import dataclass
from functools import lru_cache
from itertools import groupby
import math
from operator import itemgetter
import random

from quality import probability, require
from selective_data import BINARY, MARKETS

THRESHOLDS = (70, 75, 80, 85, 90, 95)
ALPHA = .05
GATE_FAMILY = len(THRESHOLDS) * (2*len(BINARY) + 3)
PAIRS = 2*len(MARKETS)
RADIUS = .12
MIN_EFFECTIVE = math.ceil(math.log(GATE_FAMILY/ALPHA)/(2*RADIUS**2))
N_BOOT = 2000


@dataclass(frozen=True)
class Point:
    week: int
    p: tuple
    y: int
    case: str

    def __post_init__(self):
        require(type(self.week) is int and self.week >= 0, "week")
        require(type(self.p) is tuple and len(self.p) in (2, 3) and
                abs(math.fsum(map(probability, self.p)) - 1) <= 1e-12, "probabilities")
        require(type(self.y) is int and 0 <= self.y < len(self.p), "label")

    @property
    def choice(self):
        return self.p.index(max(self.p))

    @property
    def confidence(self):
        return max(self.p)

    @property
    def hit(self):
        return int(self.choice == self.y)

    @property
    def brier(self):
        if len(self.p) == 2:
            return (self.p[1] - self.y)**2
        return math.fsum((v - (i == self.y))**2 for i, v in enumerate(self.p))


def scores(rows):
    """Binary Brier uses yes. ECE is top-label, ten fixed equal-width bins."""
    n = len(rows)
    if not n:
        return dict(brier=None, log_loss=None, ece=None, clipped=0)
    bins = [[] for _ in range(10)]
    loss = []
    clipped = 0
    for r in rows:
        bins[min(9, int(10*r.confidence))].append(r.hit - r.confidence)
        clipped += r.p[r.y] < 1e-15
        loss.append(-math.log(max(r.p[r.y], 1e-15)))
    return dict(brier=math.fsum(r.brier for r in rows)/n, log_loss=math.fsum(loss)/n,
                ece=math.fsum(abs(math.fsum(b)) for b in bins)/n, clipped=clipped)


def risk_curve(rows):
    """Right endpoint per tie group, including upward AND downward risk steps."""
    n = len(rows)
    count = errors = 0
    curve = []
    ranked = sorted(rows, key=lambda r: -r.confidence)
    for c, group in groupby(ranked, key=lambda r: r.confidence):
        hits = [r.hit for r in group]
        count += len(hits)
        errors += len(hits) - sum(hits)
        curve.append(dict(confidence=c, n=count, errors=errors, coverage=count/n,
                          risk=errors/count, weight=len(hits)/n))
    area = math.fsum(r["risk"]*r["weight"] for r in curve) if n else None
    return curve, area


def blocks(rows, weeks, values=None):
    """Keep the original calendar, including weeks with no selections."""
    counts = dict.fromkeys(weeks, 0)
    sums = dict.fromkeys(weeks, 0)
    if values is None:
        values = (r.hit for r in rows)
    for r, value in zip(rows, values, strict=True):
        require(r.week in counts, "calendar")
        counts[r.week] += 1
        sums[r.week] += value
    return tuple(counts.values()), tuple(sums.values())


def effective(counts):
    return sum(counts)**2 / sum(c*c for c in counts) if any(counts) else 0.


def radius(eff, hypotheses, span=1., tails=2):
    return span*math.sqrt(math.log(tails*hypotheses/ALPHA)/(2*eff))


def evidence(rows, weeks):
    counts, hits = blocks(rows, weeks)
    eff = effective(counts)
    n = sum(counts)
    mean = sum(hits)/n if n else None
    lower = max(0., mean - radius(eff, GATE_FAMILY, tails=1)) if n else None
    return dict(cal_n=n, cal_correct=sum(hits), cal_weeks=sum(c > 0 for c in counts),
                cal_effective=eff, cal_accuracy=mean, cal_lower=lower)


def gate_reason(stats, threshold):
    if stats["cal_effective"] < MIN_EFFECTIVE:
        return "insufficient_blocks"
    if stats["cal_lower"] < threshold/100:
        return "lower_bound"
    return "eligible"


@lru_cache(maxsize=3)
def draws(size):
    # Identical week selections for every market, side, threshold and paired model.
    rng = random.Random(519022)
    return tuple(tuple(rng.randrange(size) for _ in range(size)) for _ in range(N_BOOT))


@lru_cache(maxsize=1024)
def bootstrap(counts, sums):
    """Resample whole weeks. Return ratio of totals, not an average of ratios."""
    if not sum(counts):
        return None, None, 0
    estimates = []
    for ix in draws(len(counts)):
        select = itemgetter(*ix)
        den = sum(select(counts)) if len(ix) > 1 else counts[0]
        if den:
            num = sum(select(sums)) if len(ix) > 1 else sums[0]
            estimates.append(num/den)
    estimates.sort()
    n = len(estimates)
    if n < .975*N_BOOT:
        return None, None, n
    return estimates[math.ceil(.025*n)-1], estimates[math.ceil(.975*n)-1], n


def accuracy(rows, weeks, population):
    counts, hits = blocks(rows, weeks)
    n = sum(counts)
    correct = sum(hits)
    eff = effective(counts)
    acc = correct/n if n else None
    lo, hi, reps = bootstrap(counts, hits)
    # Pure percentile intervals can collapse to [1,1] on one successful match.
    # The reported pointwise interval includes the distribution-free week bound.
    margin = radius(eff, 1) if n else None
    low = min(lo if lo is not None else 1., max(0., acc-margin)) if n else None
    high = max(hi if hi is not None else 0., min(1., acc+margin)) if n else None
    return dict(total=population, n=n, correct=correct, incorrect=n-correct, accuracy=acc,
                coverage=n/population, ci95_low=low, ci95_high=high, active_weeks=sum(c>0 for c in counts),
                effective_weeks=eff, boot_low=lo, boot_high=hi, valid_draws=reps)


def paired(rows, other, weeks):
    """Negative Brier delta favors the ensemble. Inputs already joined by fixture."""
    diff = []
    for a, b in zip(rows, other, strict=True):
        require((a.case, a.week, a.y, len(a.p)) == (b.case, b.week, b.y, len(b.p)), "misaligned")
        diff.append(a.brier - b.brier)
    require(diff, "empty")
    counts, sums = blocks(rows, weeks, diff)
    lo, hi, reps = bootstrap(counts, sums)
    delta = math.fsum(diff)/len(diff)
    limit = 2 if len(rows[0].p) == 3 else 1
    margin = radius(effective(counts), PAIRS, span=2*limit)
    return dict(n=len(rows), delta_brier=delta, boot_low=lo, boot_high=hi, valid_draws=reps,
                simultaneous_low=max(-limit, delta-margin), simultaneous_high=min(limit, delta+margin),
                superiority=delta+margin < 0)
