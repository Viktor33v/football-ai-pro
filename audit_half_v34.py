"""Offline first-half research and frozen, unapproved candidates for V34."""
from argparse import ArgumentParser
from collections import Counter, defaultdict, deque
from datetime import date, datetime, timedelta, timezone
from hashlib import sha256
from math import exp, log1p
from pathlib import Path
from statistics import mean
import json

from audit_btts_prospective import DOMESTIC
from audit_btts_v34 import END, FORM_WINDOWS, FINAL, PROFILES, TUNE, confidence, logit, split
from audit_totals_v34 import SHAPES, nb_ll, poisson_ll
from btts_v31 import MIN_GAIN, MIN_HOLDOUT, _fit_logistic, _raw, metrics
from calibration import validate_walk_forward
from schedule import kickoff_utc
from smart import completed_score

FAMILIES = ("league", "poisson", "gamma_poisson", "logistic", "combined")
WEIGHTS = (.25, .5, .75)
THRESHOLDS = (.70, .75, .80, .85)
PROSPECTIVE_START = date(2026, 12, 7)


class HalfHistory:
    def __init__(self):
        self.teams = defaultdict(list)
        self.leagues = defaultdict(Counter)
        self.all = Counter()

    def strength(self, team, league):
        mean_home, mean_away = self.rates(league)
        recent = self.teams[team][-20:]
        attack = sum(gf / (mean_home if home else mean_away)
                     for gf, _, home, _, _ in recent)
        defence = sum(ga / (mean_away if home else mean_home)
                      for _, ga, home, _, _ in recent)
        return (attack + 8)/(len(recent)+8), (defence+8)/(len(recent)+8)

    def stage(self, home, away, league, h, a):
        ha, hd = self.strength(home, league)
        aa, ad = self.strength(away, league)
        return home, away, league, h, a, ha, hd, aa, ad

    def release(self, rows):
        for home, away, league, h, a, ha, hd, aa, ad in rows:
            self.teams[home].append((h, a, True, aa, ad))
            self.teams[away].append((a, h, False, ha, hd))
            for counts in (self.all, self.leagues[league]):
                counts["home_goals"] += h
                counts["away_goals"] += a
                counts["n"] += 1
                counts[min(2, h+a)] += 1

    def rates(self, league):
        local = self.leagues[league]
        return tuple((local[key]+20*(self.all[key]+1)/(self.all["n"]+2))/(local["n"]+20)
                     for key in ("home_goals", "away_goals"))

    def distribution(self, league):
        local = self.leagues[league]
        global_prior = tuple((self.all[i]+1)/(self.all["n"]+3) for i in range(3))
        return tuple((local[i]+30*global_prior[i])/(local["n"]+30) for i in range(3))

    def features(self, home, away, league):
        if min(len(self.teams[home]), len(self.teams[away])) < 12 or self.leagues[league]["n"] < 20:
            return None
        home_rate, away_rate = self.rates(league)
        base = self.distribution(league)
        season_zero = base[0]
        rates, inputs, summaries = {}, {}, {}
        for window in FORM_WINDOWS:
            parts = []
            for team, venue in ((home, True), (away, False)):
                history = self.teams[team]
                for games in (history[-window:], [r for r in history if r[2] == venue][-window:]):
                    n = len(games)
                    a = d = 6.
                    for h, g, at_home, opp_attack, opp_defence in games:
                        general_h, general_a = (home_rate, away_rate) if at_home else (away_rate, home_rate)
                        a += h/(general_h*max(.5, min(2., opp_defence)))
                        d += g/(general_a*max(.5, min(2., opp_attack)))
                    parts.append(((a/(n+6)), d/(n+6),
                                  (sum(h+g == 0 for h,g,*_ in games)+6*season_zero)/(n+6),
                                  mean(r[3] for r in games) if n else 1.,
                                  mean(r[4] for r in games) if n else 1.,
                                  n, mean(r[0] for r in games) if n else 0.,
                                  mean(r[1] for r in games) if n else 0.))
            def form(side, feature):
                return (parts[side*2][feature]+2*parts[side*2+1][feature])/3
            rates[window] = min(8., max(.05, home_rate*form(0,0)*form(1,1)
                                       + away_rate*form(1,0)*form(0,1)))
            inputs[window] = [rates[window], *(x for part in parts for x in part[:6])]
            summaries[window] = parts
        rates["ensemble"] = mean(rates.values())
        inputs["ensemble"] = [v for w in FORM_WINDOWS for v in inputs[w]]

        def av(team, venue, field):
            history = self.teams[team]
            recent = history[-20:]
            weights = [.92**(len(recent)-i-1) for i in range(len(recent))]
            average = sum(row[field]*w for row,w in zip(recent, weights))/sum(weights)
            specific = [row[field] for row in history if row[2] == venue][-10:]
            return (sum(specific)+4*average)/(len(specific)+4)

        half = sum(av(team, venue, field) for team, venue in ((home, True),(away, False))
                   for field in (0,1))/2
        global_over = (self.all[1]+self.all[2]+2)/(self.all["n"]+4)
        local = self.leagues[league]
        local_over = (local[1]+local[2]+30*global_over)/(local["n"]+30)
        return {"base": base, "rates": rates, "inputs": inputs, "summaries": summaries,
                "reference": ((1-exp(-half))+(global_over+local_over)/2)/2,
                "reference_base": local_over}


def walk(archive, end, future=()):
    days = defaultdict(list)
    seen = set()
    for match in archive.values():
        kickoff = kickoff_utc(match.get("utcDate"))
        score = completed_score(match)
        if kickoff and score is not None and end-timedelta(days=365) <= kickoff.date() < end:
            if match["id"] in seen:
                raise ValueError("Duplicate result ID")
            seen.add(match["id"])
            days[kickoff.date()].append((kickoff, match, score[2:]))
    for match in future:
        kickoff = kickoff_utc(match.get("utcDate"))
        if (not kickoff or kickoff.date() < end or match["id"] in seen
                or match.get("status") not in {"TIMED", "SCHEDULED"}):
            raise ValueError("Expected a distinct future scheduled fixture")
        seen.add(match["id"])
        days[kickoff.date()].append((kickoff, match, None))
    history, pending = HalfHistory(), deque()
    for day, games in sorted(days.items()):
        while pending and pending[0][0] < day-timedelta(days=1):
            history.release(pending.popleft()[1])
        staged = []
        for kickoff, match, score in sorted(games, key=lambda item: (item[0], item[1]["id"])):
            home, away = (match[f"{side}Team"]["id"] for side in ("home", "away"))
            league, code = (match["competition"][key] for key in ("id","code"))
            if score is not None:
                staged.append(history.stage(home, away, league, *score))
            if code in DOMESTIC and (entry := history.features(home, away, league)):
                yield dict(entry, day=day, id=match["id"], kickoff=kickoff, league=code,
                           goals=sum(score) if score is not None else None)
        pending.append((day, staged))


def law(rate, shape=None):
    if shape is None:
        p0 = exp(-rate)
        p1 = p0*rate
    else:
        p0 = exp(-shape*log1p(rate/shape))
        p1 = p0*rate/(1+rate/shape)
    return p0, p1, 1-p0-p1


def distribution(row, family, parameters):
    if family == "league":
        return row["base"]
    config = parameters[family]
    if family == "combined":
        weight = config["weight"]
        p = distribution(row, config["component"], parameters)
        return tuple(b+weight*(x-b) for b,x in zip(row["base"],p))
    window = config["window"]
    raw = law(row["rates"][window], config.get("shape"))
    if family == "logistic":
        p0 = raw[0]
        over = _raw({"inputs": row["inputs"][window]}, config["fit"], intercept_offset=logit(1-p0))
        return 1-over, raw[1]*over/(1-p0), raw[2]*over/(1-p0)
    return raw


def select(train, tune):
    parameters = {}
    def loss(family, candidates):
        return mean((1-distribution(r, family, candidates)[0]-(r["goals"]>0))**2 for r in tune)

    for family in ("poisson","gamma_poisson","logistic"):
        options = []
        for window in PROFILES:
            config = {"window": window}
            if family == "gamma_poisson":
                config["shape"] = max(SHAPES, key=lambda k: sum(
                    nb_ll(r["rates"][window], r["goals"], k) if k is not None
                    else poisson_ll(r["rates"][window], r["goals"]) for r in train))
            if family == "logistic":
                config["fit"] = _fit_logistic([r["inputs"][window] for r in train],
                    [r["goals"]>0 for r in train], regularization=.5,
                    offsets=[logit(1-law(r["rates"][window])[0]) for r in train])
            options.append(config)
        parameters[family] = min(options, key=lambda cfg: loss(family, {family: cfg}))
    parameters["combined"] = min(
        ({"component": family, "weight": weight} for family in ("poisson","gamma_poisson","logistic")
         for weight in WEIGHTS),
        key=lambda cfg: loss("combined", dict(parameters, combined=cfg)))
    return parameters


def threshold_errors(probabilities, actual):
    output = {}
    for t in THRESHOLDS:
        picked = [(p,y) for p,y in zip(probabilities, actual) if p+1e-12 >= t]
        output[str(t)] = {"n":len(picked), "misses":sum(1-y for _,y in picked)}
        if picked:
            p,y = zip(*picked)
            output[str(t)].update(predicted=mean(p), observed=mean(y), **{
                k:v for k,v in metrics(p,y).items() if k in {"brier","log_loss"}})
    return output


def compare(rows, params, reference, comparisons):
    from math import log
    actual = [int(r["goals"]>0) for r in rows]
    results = {}
    baseline = [reference(r["reference"]) for r in rows]
    for family in ("reference", *FAMILIES):
        dist = None if family == "reference" else [distribution(r,family,params) for r in rows]
        p = baseline if dist is None else [1-v[0] for v in dist]
        gain = [(b-y)**2-(v-y)**2 for b,v,y in zip(baseline,p,actual)]
        ci, blocks = confidence(rows, gain, comparisons)
        info = dict(**metrics(p,actual), threshold=threshold_errors(p,actual),
                    gain=mean(gain), ci95=ci, blocks=blocks)
        if dist is not None:
            info.update(categories=[mean(v[i] for v in dist) for i in range(3)],
                        count_log_loss=mean(-log(max(1e-12,v[min(r["goals"],2)]))
                                            for r,v in zip(rows,dist)))
        results[family] = info
    return results


def run(archive, archive_hash):
    train, tune, replay = split(list(walk(archive, END)))
    parameters = select(train,tune)
    reference, _, calibration = validate_walk_forward([
        (str(r["day"]), r["reference"], r["reference_base"], int(r["goals"]>0)) for r in train+tune])
    samples = {"pooled": replay}
    samples.update({league:[r for r in replay if r["league"] == league]
                    for league in sorted({r["league"] for r in replay})})
    lock = dict(schema="v34-first-half-v1", archive_sha256=archive_hash, study_end_exclusive=str(END),
                prospective_start_utc=str(PROSPECTIVE_START), parameters=parameters,
                minimum_per_league=MIN_HOLDOUT, minimum_ci_brier_gain=MIN_GAIN,
                reference_calibration_enabled=calibration["calibration_enabled"], active=False)
    report = dict(n=[len(train),len(tune),len(replay)],
                  observed_categories=Counter(min(r["goals"],2) for r in replay),
                  reference_calibrated=calibration["calibration_enabled"],
                  form={w:[[mean(r["summaries"][w][i][j] for r in replay) for j in (5,6,7,2)]
                           for i in range(4)] for w in FORM_WINDOWS},
                  results={league:compare(rs,parameters,reference,len(samples)*len(FAMILIES))
                           for league,rs in samples.items()})
    return report, lock


def forecast(archive, fixtures, lock, as_of):
    if (as_of.tzinfo is None or as_of.astimezone(timezone.utc).date() < PROSPECTIVE_START
            or as_of > datetime.now(timezone.utc) or lock.get("schema") != "v34-first-half-v1"
            or lock.get("active") is not False
            or lock.get("reference_calibration_enabled") is not False):
        raise ValueError("Invalid prospective boundary or model lock")
    if any(not (kickoff_utc(m.get("utcDate")) and kickoff_utc(m["utcDate"]) > as_of) for m in fixtures):
        raise ValueError("All fixtures must be in the future at collection")
    digest = sha256(json.dumps(lock, sort_keys=True).encode()).hexdigest()
    for row in walk(archive, as_of.astimezone(timezone.utc).date(), fixtures):
        if row["goals"] is None:
            yield dict(fixture_id=row["id"], league=row["league"], kickoff=row["kickoff"].isoformat(),
                       as_of=as_of.isoformat(), model_lock=digest, demo=True,
                       reference_over_05=row["reference"],
                       distributions={f:distribution(row,f,lock["parameters"]) for f in FAMILIES})


if __name__ == "__main__":
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path)
    parser.add_argument("--lock", type=Path)
    parser.add_argument("--fixtures", type=Path)
    args = parser.parse_args()
    original = args.archive.read_bytes()
    archive = json.loads(original)
    if args.fixtures:
        if not args.lock:
            parser.error("--fixtures requires --lock")
        print(json.dumps(list(forecast(archive,json.loads(args.fixtures.read_text()),
                                       json.loads(args.lock.read_text()),datetime.now(timezone.utc)))))
    else:
        result, lock = run(archive,sha256(original).hexdigest())
        if args.lock:
            with args.lock.open("x") as f:
                json.dump(lock,f,indent=2)
                f.write("\n")
        print(json.dumps(result,indent=2))
