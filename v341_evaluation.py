"""Offline paired checkpoint reports for the frozen seven-market journal."""
from argparse import ArgumentParser
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path
from statistics import mean
import json
import sqlite3

from bookmaker import MIN_PUBLIC_PRICE, current_quote, quote_matches_fixture, timestamp
from btts_v31 import metrics
from commands import strict_rejection_reasons
from schedule import BLOCKED_VERIFICATION, league_team_key
from v341_collect import published_inputs, run

CHECKPOINTS = (50, 100, 200, 500)
HALF = "ТБ 0.5 1Т"
BASELINES = ("reference", "league")
THRESHOLD = .75


def check_schedule(snapshot):
    """Quarantine a publication when confirmed identities conflict across rows."""
    verified = defaultdict(set)
    fixtures = defaultdict(set)
    blocked = set()
    for row in snapshot["rows"]:
        fid, code = row.get("fixture_id"), row.get("competition")
        status = (row.get("schedule") or {}).get("status")
        kickoff = timestamp(row.get("kickoff"))
        if type(fid) is not int or not code or not kickoff:
            continue
        if status in BLOCKED_VERIFICATION:
            blocked.add(fid)
        if status == "verified":
            ordered = tuple(league_team_key(code, row.get(side), False) for side in ("home", "away"))
            if not all(ordered) or ordered[0]==ordered[1]:
                raise ValueError(f"Invalid confirmed teams for fixture {fid}")
            identity = code, kickoff, ordered
            verified[identity].add(fid)
            fixtures[fid].add(identity)
    if (any(len(ids)>1 or ids & blocked for ids in verified.values())
            or any(len(keys)>1 for keys in fixtures.values())):
        raise ValueError("Conflicting confirmed schedule identities")


def collect_and_evaluate(database, revision):
    started = datetime.now(timezone.utc)
    _, raw_snapshot = published_inputs(revision)
    snapshot = json.loads(raw_snapshot)
    check_schedule(snapshot)
    result = run(database, revision)
    preserve_quotes(database, snapshot, started)
    return result


def preserve_quotes(database, snapshot, started):
    """Save evidence only for forecasts issued in this collection."""
    rows = defaultdict(list)
    for row in snapshot["rows"]:
        rows[row.get("fixture_id"), row["market"]].append(row)
    with sqlite3.connect(database) as db:
        db.execute("""CREATE TABLE IF NOT EXISTS evaluation_prices(
            fixture INTEGER, market TEXT, model TEXT, lock TEXT, evidence TEXT,
            strict INTEGER, PRIMARY KEY(fixture,market,model,lock))""")
        db.execute("""CREATE TABLE IF NOT EXISTS evaluation_working_half(
            fixture INTEGER, lock TEXT, p REAL, price TEXT, strict INTEGER,
            PRIMARY KEY(fixture,lock))""")
        forecasts = db.execute("""SELECT fixture,market,model,lock,observed,p,kickoff
                                FROM forecasts WHERE observed>=?""", (started.isoformat(),)).fetchall()
        for fixture, market, model, lock, observed, p, kickoff in forecasts:
            at = timestamp(observed)
            valid = []
            working = []
            for row in rows[fixture, market]:
                if ((row.get("schedule") or {}).get("status") != "verified"
                        or timestamp(row.get("kickoff")) != timestamp(kickoff)):
                    continue
                quote = current_quote(row, at)
                exact = quote if quote and quote_matches_fixture(row, quote, at) else None
                wp = row.get("p")
                if market == HALF and model == "logistic" and type(wp) in (float, int) and 0 < wp < 1:
                    working.append((wp, exact, bool(exact and not strict_rejection_reasons(row, snapshot, at))))
                if exact:
                    strict = not strict_rejection_reasons(dict(row, p=p), snapshot, at)
                    valid.append((exact, strict))
            if working and all(item==working[0] for item in working[1:]):
                wp, exact, eligible = working[0]
                db.execute("INSERT OR IGNORE INTO evaluation_working_half VALUES(?,?,?,?,?)",
                           (fixture,lock,wp,json.dumps(exact,sort_keys=True) if exact else None,int(eligible)))
            if valid and all(item == valid[0] for item in valid[1:]):
                quote, strict = valid[0]
                db.execute("INSERT OR IGNORE INTO evaluation_prices VALUES(?,?,?,?,?,?)",
                           (fixture, market, model, lock, json.dumps(quote, sort_keys=True), int(strict)))


def entries(db):
    has_prices = db.execute("SELECT 1 FROM sqlite_master WHERE name='evaluation_prices'").fetchone()
    prices = {(f,m,n,k): (json.loads(e)["price"], strict) for f,m,n,k,e,strict in
              db.execute("SELECT * FROM evaluation_prices")} if has_prices else {}
    groups = defaultdict(dict)
    for f,m,name,lock,p,y,settled,observed in db.execute(
            "SELECT fixture,market,model,lock,p,result,settled,observed FROM forecasts WHERE result IS NOT NULL"):
        groups[m,lock].setdefault(f, {})[name] = (p,y,settled,prices.get((f,m,name,lock)),observed)
    if db.execute("SELECT 1 FROM sqlite_master WHERE name='evaluation_working_half'").fetchone():
        for fid,lock,p,raw,strict in db.execute("SELECT * FROM evaluation_working_half"):
            models = groups.get((HALF,lock),{}).get(fid,{})
            if "logistic" in models:
                _, actual, settled, _, observed = models["logistic"]
                models["published_reference"] = (p,actual,settled,
                    (json.loads(raw)["price"],strict) if raw else None,observed)
    return groups


def scores(items):
    actual = [r[1] for r in items]
    probabilities = [r[0] for r in items]
    selected = [r for r in items if r[0] >= THRESHOLD]
    confirmed = sum(r[3] is not None for r in items)
    strict = [r for r in items if r[3] and r[3][1]
              and r[3][0] >= MIN_PUBLIC_PRICE and r[0]*r[3][0] > 1]
    measures = metrics(probabilities, actual)
    return dict(n=len(items), brier=measures["brier"], ece=measures["ece"],
                log_loss=measures["log_loss"], at_least_75=len(selected),
                hits_at_least_75=sum(r[1] for r in selected), confirmed_quotes=confirmed,
                strict_priced=len(strict), roi=mean(r[1]*r[3][0]-1 for r in strict) if len(strict)>=30 else None)


def report(database, *, reveal=False):
    """List paired checkpoints per market and model. No metrics by default."""
    with sqlite3.connect(database.resolve().as_uri()+"?mode=ro", uri=True) as db:
        groups = entries(db)
    result = []
    for (market, lock), fixtures in sorted(groups.items()):
        names = {model for models in fixtures.values() for model in models}
        reference = next((name for name in BASELINES if name in names), None)
        if reference is None:
            continue
        comparisons = [(reference, model) for model in sorted(names-{reference,"published_reference"})]
        if market==HALF and {"published_reference","logistic"}<=names:
            comparisons.append(("published_reference","logistic"))
        for reference, model in comparisons:
            pairs = [(max(models[reference][2],models[model][2]), fid, models)
                     for fid,models in fixtures.items() if reference in models and model in models
                     and models[reference][1] == models[model][1]
                     and models[reference][4] == models[model][4]]
            pairs.sort(key=lambda row: row[:2])
            checkpoints = {}
            for n in CHECKPOINTS:
                if len(pairs)<n:
                    continue
                sample = [models for _,_,models in pairs[:n]]
                slot = {"matched_fixtures":n}
                if reveal:
                    slot.update({name: scores([models[name] for models in sample])
                                 for name in (reference,model)})
                    common = [models for models in sample if all(models[name][3] and
                              models[name][3][1] and models[name][3][0] >= MIN_PUBLIC_PRICE
                              and models[name][0]*models[name][3][0] > 1 for name in (reference,model))
                              and models[reference][3][0] == models[model][3][0]]
                    slot["common_strict_priced"] = len(common)
                    slot["roi_on_common_quotes"] = {
                        name: mean(models[name][1]*models[name][3][0]-1 for models in common)
                        if len(common)>=30 else None for name in (reference,model)
                    }
                checkpoints[n] = slot
            result.append(dict(market=market, lock=lock, reference=reference, model=model,
                               paired_settled=len(pairs), checkpoints=checkpoints))
    return {"interim_not_evidence_of_superiority": True, "comparisons":result}


if __name__ == "__main__":
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("database",type=Path)
    parser.add_argument("--closed-metrics",action="store_true")
    args = parser.parse_args()
    rules = json.loads(Path(__file__).with_name("v341_admission.json").read_text())
    if args.closed_metrics and datetime.now(timezone.utc)<timestamp(rules["cohort_end_exclusive_utc"]):
        parser.error("Only counts are available before the cohort closes")
    print(json.dumps(report(args.database, reveal=args.closed_metrics), ensure_ascii=False))
