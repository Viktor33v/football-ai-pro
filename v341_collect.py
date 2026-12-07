"""One-shot V34.1 shadow collector. Only local published inputs; no network."""
from argparse import ArgumentParser
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from hashlib import sha256
from pathlib import Path
import json
import platform
import re
import sqlite3
import subprocess

import audit_btts_v34 as btts
import audit_half_v34 as half
import audit_totals_v34 as totals
import v341_handicaps as handicaps
from handicaps import HANDICAPS
from bookmaker import timestamp
from schedule import league_team_key
from v34_demo_journal import cohort, collect, counts, settle

ROOT = Path(__file__).parent
MANIFEST = ROOT / "v341_manifest.json"


def digest(raw):
    return sha256(raw).hexdigest()


def load_lock():
    raw = MANIFEST.read_bytes()
    manifest = json.loads(raw)
    for name, expected in manifest["sha256"].items():
        if digest((ROOT / name).read_bytes()) != expected:
            raise ValueError(f"Frozen artifact changed: {name}")
    return manifest, digest(raw)


def fixtures(snapshot, archive, now):
    published = timestamp(snapshot.get("created"))
    if not published or not published <= now <= published + timedelta(hours=30):
        raise ValueError("Snapshot is stale, invalid or from the future")
    aliases, leagues = defaultdict(set), defaultdict(set)
    for match in archive.values():
        kickoff = timestamp(match.get("utcDate"))
        if not kickoff or kickoff >= published or match.get("status") != "FINISHED":
            continue
        competition = match.get("competition") or {}
        code = competition.get("code")
        if code not in btts.DOMESTIC or type(competition.get("id")) is not int:
            continue
        leagues[code].add(competition["id"])
        for side in ("homeTeam", "awayTeam"):
            team = match.get(side) or {}
            if team.get("name") and type(team.get("id")) is int:
                aliases[code, league_team_key(code, team["name"], False)].add(team["id"])
    claims, verified = defaultdict(set), set()
    for row in snapshot["rows"]:
        fid = row.get("fixture_id")
        code = row.get("competition")
        kickoff = timestamp(row.get("kickoff"))
        if type(fid) is not int or fid <= 0 or code not in btts.DOMESTIC or not kickoff:
            continue
        if not isinstance(row.get("home"), str) or not isinstance(row.get("away"), str):
            continue
        identity = (code, kickoff, *(league_team_key(code, row[s], False) for s in ("home","away")))
        claims[fid].add(identity)
        schedule = row.get("schedule") or {}
        if schedule.get("status") == "verified" and schedule.get("source"):
            verified.add((fid, identity))
    output = []
    for fid, identities in claims.items():
        if len(identities) != 1:
            continue
        identity, = identities
        code, kickoff, home, away = identity
        teams = [aliases[code, name] for name in (home, away)]
        if ((fid, identity) not in verified or kickoff <= now or str(fid) in archive
                or not home or not away or home == away or len(leagues[code]) != 1
                or any(len(ids) != 1 for ids in teams) or teams[0] == teams[1]):
            continue
        output.append(dict(id=fid, utcDate=kickoff.isoformat(), status="TIMED",
                           competition={"id": next(iter(leagues[code])), "code": code},
                           homeTeam={"id": next(iter(teams[0]))}, awayTeam={"id": next(iter(teams[1]))}))
    return output


def calculate(archive, future, now, goals, half_lock, handicap_lock):
    end = now.date()
    _, cohort_hash = cohort()
    times = {match["id"]: match["utcDate"] for match in future}

    def rows(fid, league, market, estimates):
        for model, p in estimates.items():
            yield dict(fixture_id=fid, competition=league, market=market, model=model, p=p,
                       kickoff=times[fid], schedule={"status":"verified"},
                       model_lock=cohort_hash, created=now.isoformat())

    records, _ = btts.walk(archive, end, future=future)
    for row in records:
        if row["score"] is None:
            estimates = {"league": row["baseline"]}
            estimates.update({family: btts.probability(row, family, model)
                              for family, model in goals["sets"]["btts"]["parameters"].items()})
            yield from rows(row["id"], row["league"], "Обе забьют", estimates)
    records, _ = btts.walk(archive, end, future=future, history=totals.TotalsHistory(),
                           extra_features=totals.historical_features)
    for row in records:
        if row["score"] is None:
            estimates = {"reference": row["v33_raw"]}
            estimates.update({family: totals.prediction(row, family, model).markets()[0][3]
                              for family, model in goals["sets"]["totals"]["parameters"].items()})
            yield from rows(row["id"], row["league"], "ТБ 2.5", estimates)
    for row in half.forecast(archive, future, half_lock, now):
        estimates = {"reference": row["reference_over_05"]}
        estimates.update({family: 1 - probabilities[0]
                          for family, probabilities in row["distributions"].items()})
        yield from rows(row["fixture_id"], row["league"], "ТБ 0.5 1Т", estimates)
    for fid, league, families in handicaps.prospective(archive, future, now, handicap_lock):
        for number, (market, _, _) in HANDICAPS.items():
            yield from rows(fid, league, market, {name: values[number] for name, values in families.items()})


def published_inputs(revision):
    if not re.fullmatch(r"[0-9a-f]{40}", revision):
        raise ValueError("Expected the full published Git commit SHA")
    return [subprocess.check_output(["git", "show", f"{revision}:state/{name}.json"], cwd=ROOT)
            for name in ("v28_results", "snapshot")]


def bind_database(database, checksum):
    if (not database.name.endswith(".v341-demo.sqlite3") or "state" in database.resolve().parts
            or database.is_symlink()):
        raise ValueError("Use a dedicated *.v341-demo.sqlite3 file outside state/")
    with sqlite3.connect(database) as db:
        db.execute("BEGIN IMMEDIATE")
        tables = {name for name, in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if not tables:
            db.execute("CREATE TABLE v341_lock (digest TEXT NOT NULL)")
            db.execute("INSERT INTO v341_lock VALUES (?)", (checksum,))
        elif ("v341_lock" not in tables
              or db.execute("SELECT digest FROM v341_lock").fetchall() != [(checksum,)]):
            raise ValueError("Database belongs to another journal or model lock")


def run(database, revision):
    manifest, checksum = load_lock()
    archive_raw, snapshot_raw = published_inputs(revision)
    archive, snapshot = json.loads(archive_raw), json.loads(snapshot_raw)
    now = datetime.now(timezone.utc)
    if now < timestamp(manifest["start_utc"]):
        raise ValueError("Prospective cohort has not started")
    protocol = json.loads((ROOT / "v341_admission.json").read_bytes())
    closing_time = timestamp(protocol["cohort_end_exclusive_utc"])
    future = fixtures(snapshot, archive, now) if now < closing_time else []
    goals = json.loads((ROOT / "v341_goal_lock.json").read_bytes())
    half_lock = json.loads((ROOT / "v34_first_half_lock.json").read_bytes())
    handicap_lock = json.loads((ROOT / "v341_handicap_research.json").read_bytes())
    published_day = timestamp(snapshot["created"]).date()
    history = {key: match for key, match in archive.items()
               if (kickoff := timestamp(match.get("utcDate"))) and kickoff.date() < published_day}
    evidence = json.dumps(dict(schema=manifest["schema"], manifest_sha256=checksum,
                               published_revision=revision, fixture_teams={
                                   f["id"]: [f[s]["id"] for s in ("homeTeam", "awayTeam")] for f in future},
                               archive_sha256=digest(archive_raw),
                               snapshot_sha256=digest(snapshot_raw),
                               snapshot_created=snapshot["created"], issuance_started=now.isoformat(),
                               python=platform.python_version()),
                          sort_keys=True)
    proposals = list(calculate(history, future, now, goals, half_lock, handicap_lock)) if future else []
    observed = datetime.now(timezone.utc)
    for row in proposals:
        row["created"] = observed.isoformat()
    if observed >= closing_time:
        proposals = []
    bind_database(database, checksum)
    added = collect(database, proposals, observed, provenance=evidence)
    settled = settle(database, archive, datetime.now(timezone.utc), provenance=evidence, verify_teams=True)
    return dict(verified_fixtures=len(future), added=added, settled=settled, totals=counts(database))


if __name__ == "__main__":
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("database",type=Path)
    parser.add_argument("revision", help="Full SHA of a locally fetched publication")
    args = parser.parse_args()
    print(json.dumps(run(args.database, args.revision), ensure_ascii=False))
