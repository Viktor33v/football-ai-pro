"""Offline chronological BTTS comparison on the frozen football-data.org archive."""
import argparse
import json
from collections import Counter, defaultdict, deque
from datetime import date, timedelta
from math import comb, exp, factorial, log
from pathlib import Path
from random import Random
from statistics import mean

from audit_btts_prospective import DOMESTIC
from btts import FORM_WINDOWS, dixon_coles_factor, fit_rho
from btts_v31 import MIN_GAIN, MIN_HOLDOUT, MatchHistory, _fit_logistic, _raw, metrics
from schedule import kickoff_utc
from smart import completed_score

TUNE = date(2026, 9, 1)
FINAL = date(2026, 10, 1)
END = date(2026, 12, 6)
CAP = 24
FORM_FIELDS = ("relative_scored", "relative_conceded", "failed_to_score", "clean_sheet",
               "opponent_strength", "points_per_match", "n")
FORM_SCOPES = ("home_overall", "home_venue", "away_overall", "away_venue")
FAMILIES = ("poisson", "dixon_coles", "bivariate", "logistic_joint")
PROFILES = (*FORM_WINDOWS, "ensemble")


def profile(history, team, venue, window, league_rates):
    """Distinct recent overall and venue histories. Shrink short samples."""
    games = history.teams[team]
    output = []
    for rows in (games[-window:], [game for game in games if game[2] == venue][-window:]):
        attack = defence = 6.
        for gf, ga, at_home, opponent in rows:
            adjustment = exp(max(-.35, min(.35, .12 * opponent)))
            attack += gf * adjustment / league_rates[at_home]
            defence += ga / adjustment / league_rates[1 - at_home]
        n = len(rows)
        expected_gf = mean(league_rates[side] for _, _, side, _ in rows) if n else league_rates[venue]
        expected_ga = mean(league_rates[1 - side] for _, _, side, _ in rows) if n else league_rates[1 - venue]
        output.append((attack / (n + 6), defence / (n + 6),
                       (sum(gf == 0 for gf, _, _, _ in rows) + 6 * exp(-expected_gf)) / (n + 6),
                       (sum(ga == 0 for _, ga, _, _ in rows) + 6 * exp(-expected_ga)) / (n + 6),
                       sum(opponent for _, _, _, opponent in rows) / (n + 6),
                       (sum(3 * (gf > ga) + (gf == ga) for gf, ga, _, _ in rows) + 6) / (n + 6),
                       n))
    return output


def walk(archive, end=END, *, history=None, extra_features=None, future=()):
    """Use the same daily score embargo, eligibility and league prior as production."""
    history = MatchHistory() if history is None else history
    days = defaultdict(list)
    seen = set()
    skipped = Counter()
    for match in archive.values():
        kickoff = kickoff_utc(match.get("utcDate"))
        if not kickoff or not end - timedelta(days=365) <= kickoff.date() < end:
            skipped["outside_window_or_invalid_date"] += 1
            continue
        score = completed_score(match)
        if score is None:
            skipped["invalid_or_incomplete_score"] += 1
            continue
        fixture = match["id"]
        if fixture in seen:
            raise ValueError(f"Duplicate archive fixture ID {fixture}")
        seen.add(fixture)
        days[kickoff.date()].append((kickoff, fixture, match, score))
    for match in future:
        kickoff = kickoff_utc(match.get("utcDate"))
        fixture = match["id"]
        if (not kickoff or kickoff.date() < end or fixture in seen
                or match.get("status") not in {"TIMED", "SCHEDULED"}):
            raise ValueError("Expected a distinct future scheduled fixture")
        seen.add(fixture)
        days[kickoff.date()].append((kickoff, fixture, match, None))
    pending = deque()
    records = []
    for day, games in sorted(days.items()):
        while pending and pending[0][0] < day - timedelta(days=1):
            history.add_day(pending.popleft()[1])
        staged = []
        for _, fixture, match, score in sorted(games):
            home, away = (match[f"{side}Team"]["id"] for side in ("home", "away"))
            league = match["competition"]["id"]
            code = match["competition"]["code"]
            if score is not None:
                h, a = score[:2]
                staged.append(history.stage(home, away, league, h, a))
            if code not in DOMESTIC:
                skipped["history_only_other_league"] += 1
                continue
            if not history.eligible(home, away, league):
                skipped["insufficient_history"] += 1
                continue
            reference, baseline = history.features(home, away, league)
            home_rate, away_rate = reference["inputs"][1:3]
            rates = {}
            inputs = {}
            for window in FORM_WINDOWS:
                hp = profile(history, home, 1, window, (away_rate, home_rate))
                ap = profile(history, away, 0, window, (away_rate, home_rate))

                def venue_weighted(parts, index):
                    return (parts[0][index] + 2 * parts[1][index]) / 3

                rates[window] = (min(6, home_rate * venue_weighted(hp, 0) * venue_weighted(ap, 1)),
                                 min(6, away_rate * venue_weighted(ap, 0) * venue_weighted(hp, 1)))
                inputs[window] = [baseline, *rates[window], *(value for part in (*hp, *ap) for value in part)]
            rates["ensemble"] = tuple(mean(pair[i] for pair in rates.values()) for i in (0, 1))
            inputs["ensemble"] = [value for window in FORM_WINDOWS for value in inputs[window]]
            record = dict(day=day, id=fixture, league=code, baseline=baseline, score=score[:2] if score is not None else None,
                          rates=rates, inputs=inputs)
            if extra_features is not None:
                record.update(extra_features(history, home, away, league))
            records.append(record)
        pending.append((day, staged))
    return records, skipped


def poisson_vector(rate, length):
    p = [exp(-rate)]
    for k in range(1, length):
        p.append(p[-1] * rate / k)
    return p


def score_grid(rates, family, parameter=0., size=CAP + 1):
    """Return a normalized score grid and the unconditioned mass outside it."""
    home, away = rates
    common = parameter * min(rates) if family == "bivariate" else 0.
    ph, pa = poisson_vector(home - common, size), poisson_vector(away - common, size)
    pc = poisson_vector(common, size)
    grid = []
    for h in range(size):
        row = []
        for a in range(size):
            if common:
                p = sum(ph[h-k] * pa[a-k] * pc[k] for k in range(min(h, a) + 1))
            else:
                p = ph[h] * pa[a]
            if family == "dixon_coles":
                p *= dixon_coles_factor(h, a, home, away, parameter)
            row.append(p)
        grid.append(row)
    mass = sum(map(sum, grid))
    return [[p / mass for p in row] for row in grid], 1 - mass


def btts_mass(rates, family, parameter=0.):
    home, away = rates
    p = (1 - exp(-home)) * (1 - exp(-away))
    if family == "dixon_coles":
        p -= parameter * home * away * exp(-home - away)
    if family == "bivariate":
        p += exp(-home - away) * (exp(parameter * min(rates)) - 1)
    return p


def tilt_btts(grid, target):
    """Preserve the score frequencies within BTTS=yes and BTTS=no."""
    yes = sum(sum(row[1:]) for row in grid[1:])
    no = 1 - yes
    return [[p * (target / yes if h and a else (1 - target) / no)
             for a, p in enumerate(row)] for h, row in enumerate(grid)]


def marginals(grid):
    total = [0.] * (2 * len(grid) - 1)
    for h, row in enumerate(grid):
        for a, p in enumerate(row):
            total[h + a] += p
    return sum(sum(row[1:]) for row in grid[1:]), sum(total[3:]), total


def bivariate_log_score(rates, score, fraction):
    home, away = rates
    h, a = score
    common = fraction * min(rates)
    left, right = home - common, away - common
    scaled = sum(comb(h, k) * comb(a, k) * left ** (h-k) * right ** (a-k)
                 * common ** k * factorial(k) for k in range(min(h, a) + 1))
    return log(scaled) - home - away + common - log(factorial(h) * factorial(a))


def logit(p):
    return log(p / (1 - p))


def outcome(row):
    return int(min(row["score"]) > 0)


def probability(row, family, model):
    window, parameter, fit = model
    rates = row["rates"][window]
    base = btts_mass(rates, family, parameter)
    if family != "logistic_joint":
        return base
    prediction = _raw({"inputs": row["inputs"][window]}, fit, intercept_offset=logit(base))
    return base + parameter * (prediction - base)


def select(train, tune):
    dc_rows = [(str(r["day"]), r["rates"], r["baseline"], *r["score"]) for r in train]
    selected = {}
    windows = {}
    for family in FAMILIES:
        candidates = []
        for window in PROFILES:
            fit = None
            if family == "dixon_coles":
                parameters = [fit_rho(dc_rows, window)]
            elif family == "bivariate":
                parameters = [max((i * .05 for i in range(11)), key=lambda c: sum(
                    bivariate_log_score(r["rates"][window], r["score"], c) for r in train))]
            elif family == "logistic_joint":
                fit = _fit_logistic([r["inputs"][window] for r in train], [outcome(r) for r in train],
                                    offsets=[logit(btts_mass(r["rates"][window], "poisson")) for r in train],
                                    regularization=.5)
                parameters = [0., .25, .5, .75, 1.]
            else:
                parameters = [0.]
            options = [(window, parameter, fit) for parameter in parameters]
            def loss(model):
                return mean((probability(r, family, model) - outcome(r)) ** 2 for r in tune)
            best = min(options, key=loss)
            candidates.append((loss(best), best))
        windows[family] = {model[0]: loss for loss, model in candidates}
        selected[family] = min(candidates, key=lambda option: option[0])[1]
    return selected, windows


def split(records):
    return ([r for r in records if r["day"] < TUNE - timedelta(days=1)],
            [r for r in records if TUNE <= r["day"] < FINAL - timedelta(days=1)],
            [r for r in records if FINAL <= r["day"] < END])


def confidence(rows, differences, comparisons, width=7, draws=12000):
    """All leagues and games in the same UTC block move together."""
    grouped = defaultdict(list)
    for row, delta in zip(rows, differences):
        grouped[(row["day"] - FINAL).days // width].append(delta)
    blocks = [(sum(values), len(values)) for values in grouped.values()]
    if len(blocks) < 2:
        return None, len(blocks)
    rng = Random(34)
    distribution = []
    for _ in range(draws):
        sample = rng.choices(blocks, k=len(blocks))
        distribution.append(sum(score for score, _ in sample) / sum(n for _, n in sample))
    distribution.sort()
    tail = int(draws * .025 / comparisons)
    return (distribution[tail], distribution[-tail-1]), len(blocks)


def report(archive):
    records, skipped = walk(archive)
    train, tune, final = split(records)
    selected, windows = select(train, tune)
    evaluated = []
    for row in final:
        estimates = {}
        for family, model in selected.items():
            window, parameter, _ = model
            h, a = row["score"]
            if max(h, a) > CAP:
                raise ValueError(f"Observed score outside fixed grid for match {row['id']}")
            grid, tail = score_grid(row["rates"][window], family, parameter)
            target = probability(row, family, model)
            if family == "logistic_joint":
                grid = tilt_btts(grid, target)
            both, over, total = marginals(grid)
            marginal_error = max(abs(both - target), abs(sum(total) - 1),
                                 max(0., both - grid[1][1] - over))
            if marginal_error > 1e-9:
                raise ValueError(f"Invalid score marginals for match {row['id']} and {family}")
            estimates[family] = dict(btts=both, over=over, total=total[:2], score=grid[h][a],
                                     tail=tail, marginal_error=marginal_error)
        evaluated.append(estimates)

    def evaluate(indices):
        rows = [final[i] for i in indices]
        observed = [outcome(r) for r in rows]
        baseline = [r["baseline"] for r in rows]
        base = metrics(baseline, observed)
        result = {"v33_1": base}
        for family in FAMILIES:
            estimates = [evaluated[i][family] for i in indices]
            prediction = [e["btts"] for e in estimates]
            stats = metrics(prediction, observed)
            deltas = [(p-y)**2 - (q-y)**2 for p, q, y in zip(baseline, prediction, observed)]
            ci, blocks = confidence(rows, deltas, len(FAMILIES) * (len(DOMESTIC) + 1))
            stats.update(gain=mean(deltas), ci95=ci, blocks=blocks,
                         passes=bool(len(rows) >= MIN_HOLDOUT and ci and ci[0] >= MIN_GAIN
                                     and stats["log_loss"] <= base["log_loss"] and stats["ece"] <= base["ece"]))
            stats["over25"] = metrics([e["over"] for e in estimates], [int(sum(r["score"]) >= 3) for r in rows])
            stats["score_log_loss"] = -mean(log(e["score"]) for e in estimates)
            total_bands = [(e["total"][0], e["total"][1], 1 - sum(e["total"])) for e in estimates]
            observed_totals = [min(2, sum(r["score"])) for r in rows]
            stats["total_0_1_2plus_log_loss"] = -mean(log(p[g]) for p, g in zip(total_bands, observed_totals))
            stats["total_0_1_2plus_predicted"] = list(map(mean, zip(*total_bands)))
            stats["total_0_1_2plus_observed"] = [observed_totals.count(g) / len(rows) for g in range(3)]
            stats["tail_max"] = max(e["tail"] for e in estimates)
            stats["marginal_error_max"] = max(e["marginal_error"] for e in estimates)
            if len(indices) == len(final):
                stats["ci95_14_days"], stats["blocks_14_days"] = confidence(
                    rows, deltas, len(FAMILIES) * (len(DOMESTIC) + 1), width=14)
            result[family] = stats
        return result

    form = {}
    for window in FORM_WINDOWS:
        columns = list(map(mean, zip(*(r["inputs"][window][3:] for r in final))))
        size = len(FORM_FIELDS)
        form[window] = {scope: dict(zip(FORM_FIELDS, columns[i*size:(i+1)*size]))
                        for i, scope in enumerate(FORM_SCOPES)}
    return dict(train=len(train), tune=len(tune), final=len(final), skipped=skipped, form=form,
                picked={name: model[:2] for name, model in selected.items()}, tune_brier=windows,
                pooled=evaluate(list(range(len(final)))),
                leagues={code: evaluate(indices) for code in DOMESTIC
                         if (indices := [i for i, r in enumerate(final) if r["league"] == code])})


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path)
    args = parser.parse_args()
    print(json.dumps(report(json.loads(args.archive.read_text())), indent=2))
