"""Research-only walk-forward tests for BTTS and first-half goals."""
import argparse
from collections import defaultdict, deque
from datetime import date, timedelta
import json
from math import expm1, log
from pathlib import Path
from statistics import mean

from audit_btts_leagues import interval
from btts_v31 import MatchHistory, _fit_logistic, _raw, metrics, MIN_GAIN
from btts import FORM_WINDOWS, btts_probability, fit_rho

SEASONS = ("2014-15", "2015-16", "2016-17", "2017-18")
CONFIRMATION = "2018-19"
LEAGUES = ("en.1", "de.1", "es.1", "it.1", "fr.1")


def matches(root, final_season=SEASONS[-1]):
    games = []
    if final_season < SEASONS[-1]:
        raise ValueError("Holdout must follow training and tuning")
    seasons = (f"{year}-{(year+1)%100:02d}" for year in range(2014, int(final_season[:4])+1))
    for season in seasons:
        for league in LEAGUES:
            rows = json.loads((root/season/f"{league}.json").read_text(encoding="utf-8"))["matches"]
            seen = set()
            for r in rows:
                score = r.get("score")
                if not score or isinstance(score, dict) and not score.get("ft"):
                    continue
                full = score.get("ft") if isinstance(score, dict) else score
                half = score.get("ht") if isinstance(score, dict) else None
                if full == [0, 0] and half is None:
                    half = [0, 0]
                if (not isinstance(full, list) or len(full) != 2
                        or any(type(x) is not int or x < 0 for x in full)):
                    raise ValueError(f"Invalid full-time result in {season} {league}")
                if half is not None and (len(half) != 2 or any(
                        type(x) is not int or not 0 <= x <= total for x, total in zip(half, full))):
                    raise ValueError(f"Invalid half-time result in {season} {league}")
                identity = (r["team1"], r["team2"])
                if identity in seen or identity[0] == identity[1]:
                    raise ValueError(f"Invalid or repeated team pair in {season} {league}")
                seen.add(identity)
                games.append((date.fromisoformat(r["date"]), season, league, *identity, full, half))
    return sorted(games)


def form(history, team, venue, league_prior):
    output = []
    for window in FORM_WINDOWS:
        recent = history[team][-window:]
        weighted = [(.92 ** (len(recent)-1-i) * (2 if own_venue == venue else 1), gf, ga, strength)
                    for i, (gf, ga, own_venue, strength) in enumerate(recent)]
        total = sum(w for w, *_ in weighted) + 6
        output.extend((sum(w * gf for w, gf, _, _ in weighted)/total,
                       sum(w * ga for w, _, ga, _ in weighted)/total,
                       (sum(w * (gf > 0) for w, gf, _, _ in weighted)+6*league_prior)/total,
                       (sum(w * (ga > 0) for w, _, ga, _ in weighted)+6*league_prior)/total,
                       sum(w * strength for w, _, _, strength in weighted)/total))
    return output


def build_rows(games, cohorts=None, *, half_strengths=None):
    bt = MatchHistory()
    ht = defaultdict(lambda: [0, 0, 0, 0])
    half_history = defaultdict(list)
    pending = deque()
    by_day = defaultdict(list)
    ht_n = ht_any = 0
    for game in games:
        by_day[game[0]].append(game)

    def release(day_games):
        nonlocal ht_n, ht_any
        staged = []
        if half_strengths is not None:
            by_league = defaultdict(list)
            for _, _, league, home, away, _, half in day_games:
                if half is not None:
                    by_league[league].append(((league, home), (league, away), *half))
            for league, matches in by_league.items():
                n, hg, ag, _ = ht[league]
                half_strengths[league].observe(matches, ((hg+6)/(n+10), (ag+5)/(n+10)))
        for _, _, league, home, away, full, half in day_games:
            home, away = (league, home), (league, away)
            game = bt.stage(home, away, league, *full)
            staged.append(game)
            if half is not None:
                h, a = half
                half_history[home].append((h, a, 1, game[-1]))
                half_history[away].append((a, h, 0, game[-2]))
                n, hg, ag, yes = ht[league]
                ht[league] = [n+1, hg+h, ag+a, yes+int(h+a > 0)]
                ht_n += 1
                ht_any += int(h+a > 0)
        bt.add_day(staged)

    for day, group in sorted(by_day.items()):
        while pending and pending[0][0] < day-timedelta(days=1):
            release(pending.popleft()[1])
        for _, season, league, home, away, full, half in group:
            home, away = (league, home), (league, away)
            if not bt.eligible(home, away, league):
                continue
            rates, prior = bt.features(home, away, league)
            inputs = form(bt.teams, home, 1, prior) + form(bt.teams, away, 0, prior)
            if cohorts is not None:
                cohorts.append((league, str(day)))
            yield season, "BTTS", prior, (rates[20], full), inputs, int(min(full) > 0)
            n, hg, ag, yes = ht[league]
            if half is None or n < 20 or min(len(half_history[team]) for team in (home, away)) < 12:
                continue
            global_prior = (ht_any+2)/(ht_n+4)
            prior = (yes+30*global_prior)/(n+30)
            h_rate, a_rate = (hg+6)/(n+10), (ag+5)/(n+10)

            def average(team, venue, field):
                history = half_history[team]
                recent = history[-20:]
                same_venue = [r[field] for r in history if r[2] == venue][-10:]
                ws = [.92**(len(recent)-1-i) for i in range(len(recent))]
                pooled = sum(w*r[field] for w, r in zip(ws, recent))/sum(ws)
                return (sum(same_venue)+4*pooled)/(len(same_venue)+4)

            # Reuse the current raw V33 first-half formula on the same rows.
            total = (average(home, 1, 0)+average(away, 0, 1)
                     +average(home, 1, 1)+average(away, 0, 0))/2
            old = (-expm1(-total)+(global_prior+prior)/2)/2
            inputs = [h_rate, a_rate, total] + form(half_history, home, 1, prior) + form(half_history, away, 0, prior)
            if cohorts is not None:
                cohorts.append((league, str(day)))
            if half_strengths is not None:
                inputs.extend(half_strengths[league].predict(home, away, (h_rate, a_rate)))
            yield season, "ТБ 0.5 1Т", prior, old, inputs, int(sum(half) > 0)
        pending.append((day, group))


def evaluate(rows, final_season=SEASONS[-1], cohorts=None):
    report = {}
    for market in ("BTTS", "ТБ 0.5 1Т"):
        train, tune, final = ([r for r in rows if r[1] == market and r[0] in seasons]
                              for seasons in (SEASONS[:2], SEASONS[2:3], (final_season,)))
        inputs = [r[4] for r in train]
        target = [r[-1] for r in train]

        def fit_correction(index):
            def logit(row):
                p = row[index]
                return log(p/(1-p))

            candidates = []
            for penalty in (.1, .5, 2.):
                model = _fit_logistic(inputs, target, offsets=[logit(r) for r in train], regularization=penalty)
                for weight in (.25, .5, .75, 1.):
                    def predict(row, model=model, weight=weight):
                        base = row[index]
                        value = _raw({"inputs":row[4]}, model, intercept_offset=logit(row))
                        return base + weight*(value-base)
                    candidates.append((mean((predict(r)-r[-1])**2 for r in tune), penalty, weight, predict))
            return min(candidates, key=lambda candidate: candidate[0])

        _, penalty, weight, chosen = fit_correction(2)
        reference = lambda r: r[3]
        if market == "BTTS":
            rho = fit_rho([(None, {20:r[3][0]}, r[2], *r[3][1]) for r in train], 20)

            def dc(row, weight):
                base = row[2]
                return base + weight*(btts_probability(row[3][0], rho)-base)

            reference_weight = min((.25, .5, .75, 1.),
                                   key=lambda w: mean((dc(r, w)-r[-1])**2 for r in tune))
            reference = lambda r: dc(r, reference_weight)
        observed = [r[-1] for r in final]
        options = {"league":lambda r:r[2], "reference":reference, "ridge":chosen}
        report[market] = dict(train=len(train), tune=len(tune), final=len(final), penalty=penalty,
                              weight=weight, threshold=MIN_GAIN)
        if market != "BTTS" and final_season > SEASONS[-1]:
            _, offset_penalty, offset_weight, options["ridge_on_v33"] = fit_correction(3)
            report[market]["ridge_on_v33"] = {"penalty":offset_penalty, "weight":offset_weight}
        scores = {name: metrics([predict(r) for r in final], observed) for name, predict in options.items()}
        gain = scores["league"]["brier"]-scores["ridge"]["brier"]
        report[market].update(gain=gain, scores=scores)
        if cohorts is not None and market == "BTTS":
            paired = defaultdict(list)
            for row, (league, day) in zip(rows, cohorts, strict=True):
                if row[0] == final_season and row[1] == market:
                    y = row[-1]
                    paired[league].append((day, (row[2]-y)**2-(reference(row)-y)**2))
            report[market]["dixon_by_league"] = {
                league: dict(n=len(values), gain=mean(gaps),
                             ci95=interval(days, gaps),
                             simultaneous_ci95=interval(days, gaps, comparisons=len(paired)))
                for league, values in sorted(paired.items())
                for days, gaps in [tuple(zip(*values))]
            }

    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("data", type=Path)
    parser.add_argument("--confirm", action="store_true", help="score the separate 2018/19 season")
    parser.add_argument("--holdout", choices=("2023-24", "2024-25"), help="score the later historical holdout")
    args = parser.parse_args()
    final_season = args.holdout or (CONFIRMATION if args.confirm else SEASONS[-1])
    games = matches(args.data, final_season)
    cohorts = []
    rows = list(build_rows(games, cohorts))
    print(json.dumps({"games":len(games), "missing_half":sum(r[-1] is None for r in games),
                      "final_season":final_season, "markets":evaluate(rows, final_season, cohorts)}, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
