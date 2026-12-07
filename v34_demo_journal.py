"""Separate local demo journal. Reads published/supplied evidence, never calls APIs."""
from argparse import ArgumentParser
from contextlib import closing
from datetime import datetime, timezone
from hashlib import sha256
from math import isfinite
from pathlib import Path
import json
import sqlite3

from bookmaker import same_kickoff_minute, timestamp
from forward28 import regular_full_score
from handicaps import HANDICAP_LABELS

LOCK = Path(__file__).with_name("v34_demo_cohorts.json")


def cohort():
    content = LOCK.read_bytes()
    return json.loads(content), sha256(content).hexdigest()


def database(path):
    db = sqlite3.connect(path, isolation_level="IMMEDIATE")
    db.execute("""CREATE TABLE IF NOT EXISTS forecasts(
        fixture INTEGER, market TEXT, model TEXT, league TEXT, kickoff TEXT,
        observed TEXT, lock TEXT, p REAL, result INTEGER, settled TEXT,
        PRIMARY KEY(fixture,market,model,lock))""")
    return db


def collect(path, rows, now, *, provenance=None):
    """Record supplied frozen predictions backed by an independent schedule."""
    lock, digest = cohort()
    added = 0
    with closing(database(path)) as db, db:
        if provenance:
            db.execute("""CREATE TABLE IF NOT EXISTS provenance(
                fixture INTEGER, market TEXT, model TEXT, lock TEXT, evidence TEXT NOT NULL,
                PRIMARY KEY(fixture,market,model,lock))""")
        for row in rows:
            fid, market, model = (row.get(k) for k in ("fixture_id","market","model"))
            kickoff = timestamp(row.get("kickoff"))
            captured = timestamp(row.get("created"))
            league = row.get("competition")
            p = row.get("p")
            if not (type(fid) is int and fid>0 and isinstance(league,str) and league
                    and isinstance(market,str) and model in lock["markets"].get(market,[])
                    and type(p) in (int,float) and isfinite(p) and 0<=p<=1
                    and row.get("model_lock")==digest and (row.get("schedule") or {}).get("status")=="verified"
                    and captured and kickoff and timestamp(lock["starts_at"])<=captured<=now<kickoff):
                continue
            inserted = db.execute("""INSERT OR IGNORE INTO forecasts
                                  VALUES (?,?,?,?,?,?,?,?,NULL,NULL)""",
                               (fid,market,model,league,kickoff.isoformat(),captured.isoformat(),digest,p)).rowcount
            if inserted and provenance:
                db.execute("INSERT INTO provenance VALUES(?,?,?,?,?)",
                           (fid, market, model, digest, provenance))
            added += inserted
    return added


def settle(path, archive, now, *, provenance=None, verify_teams=False):
    """Only regular-time goal and handicap outcomes are settled by this adapter."""
    changed = 0
    with closing(database(path)) as db, db:
        db.execute("BEGIN IMMEDIATE")
        if provenance:
            db.execute("""CREATE TABLE IF NOT EXISTS settlement_provenance(
                fixture INTEGER, market TEXT, model TEXT, lock TEXT, evidence TEXT NOT NULL,
                PRIMARY KEY(fixture,market,model,lock))""")
        pending = list(db.execute("SELECT fixture,market,model,league,kickoff,observed,lock FROM forecasts WHERE result IS NULL"))
        for fid,market,model,league,kickoff,observed,digest in pending:
            match = archive.get(str(fid)) or {}
            actual = timestamp(match.get("utcDate"))
            expected = timestamp(kickoff)
            if (match.get("id")!=fid or (match.get("competition") or {}).get("code")!=league
                    or not actual or not timestamp(observed)<actual<now
                    or not same_kickoff_minute(expected,actual)):
                continue
            if verify_teams:
                origin = db.execute("""SELECT evidence FROM provenance
                                       WHERE fixture=? AND market=? AND model=? AND lock=?""",
                                    (fid, market, model, digest)).fetchone()
                expected = json.loads(origin[0]).get("fixture_teams", {}).get(str(fid)) if origin else None
                actual_ids = [(match.get(side) or {}).get("id") for side in ("homeTeam", "awayTeam")]
                if expected != actual_ids or not all(type(team) is int for team in actual_ids):
                    continue
            goals = regular_full_score(match)
            if goals is None:
                continue
            home,away = goals
            if market in HANDICAP_LABELS:
                side,line = HANDICAP_LABELS[market]
                y = int(side*(home-away)+line>0)
            elif market=="ТБ 2.5":
                y = int(home+away>=3)
            elif market=="Обе забьют":
                y = int(min(home,away)>0)
            elif market=="ТБ 0.5 1Т":
                half = (match.get("score") or {}).get("halfTime") or {}
                h,a = half.get("home"),half.get("away")
                if not (type(h) is int and type(a) is int and 0<=h<=home and 0<=a<=away):
                    continue
                y = int(h+a>=1)
            else:
                continue
            updated = db.execute("""UPDATE forecasts SET result=?, settled=?
                                  WHERE fixture=? AND market=? AND model=? AND lock=? AND result IS NULL""",
                                  (y,now.isoformat(),fid,market,model,digest)).rowcount
            if updated and provenance:
                db.execute("INSERT INTO settlement_provenance VALUES(?,?,?,?,?)",
                           (fid, market, model, digest, provenance))
            changed += updated
    return changed


def counts(path):
    with closing(database(path)) as db:
        return {market: {"saved":n,"settled": settled,"pending":n-settled}
                for market,n,settled in db.execute("SELECT market,count(*),count(result) FROM forecasts GROUP BY market")}


if __name__ == "__main__":
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("database",type=Path)
    parser.add_argument("operation",choices=("collect","settle","status","lock"))
    parser.add_argument("input",type=Path,nargs="?")
    args = parser.parse_args()
    if args.database.suffix not in {".sqlite",".sqlite3"} or "state" in args.database.resolve().parts or args.database.name.endswith(".v341-demo.sqlite3"):
        parser.error("Use a separate SQLite file outside all published state folders")
    if args.operation in {"collect","settle"}:
        if not args.input:
            parser.error("Input JSON required")
        operation = collect if args.operation=="collect" else settle
        print(operation(args.database,json.loads(args.input.read_text()),datetime.now(timezone.utc)))
    elif args.operation=="lock":
        print(cohort()[1])
    else:
        print(json.dumps(counts(args.database),ensure_ascii=False))
