"""Freeze BTTS candidates, replay archives and collect pre-match demo forecasts."""
import argparse
from collections import Counter, defaultdict
from datetime import date, datetime, timedelta, timezone
from hashlib import sha256
import json
from math import log
from pathlib import Path
import re

from audit_btts_leagues import (FINAL, TRAIN, TUNE, interval, locked_probabilities, read_seasons,
                                select_models, walk)
from btts_demo_status import DEMO_LOCK, DEMO_STATUS, counts
from btts_v31 import MIN_GAIN, MIN_HOLDOUT, _fit_logistic, _raw, metrics
from schedule import league_team_key
from forward28 import settle
from smart import completed_score, save_archive
from bookmaker import timestamp

DOMESTIC = {"PL": "en.1", "ELC": "en.2", "BL1": "de.1", "PD": "es.1",
            "SA": "it.1", "FL1": "fr.1", "DED": "nl.1", "PPL": "pt.1"}
CALENDAR = ("2019", "2020", "2021", "2022", "2023", "2024", "2025")
SOURCES = {"BSA": CALENDAR, "CLI": CALENDAR, "CL": (*TRAIN, *TUNE, FINAL),
           "WC": ("2010", "2014", "2018", "2022", "2026")}
COMPETITIONS = (*DOMESTIC, *SOURCES)
DATE_LINE = re.compile(r"^(?:Mon|Tue|Wed|Thu|Fri|Sat|Sun) ([A-Z][a-z]{2} \d+)(?: (\d{4}))?$")
RESULT_LINE = re.compile(r"^(?:\d\d:\d\d\s+)?(.+?)\s+v\s+(.+?)\s+(\d+)-(\d+)(?:\s|$)")


def txt_season(path, season, stages):
    groups = defaultdict(list)
    active = False
    year = int(season[:4])
    prior_month = 0
    day = None
    for text in path.read_text(encoding="utf-8-sig").splitlines():
        line = text.strip()
        if line.startswith("▪"):
            active = line[1:].strip().startswith(stages)
            day = None
        parsed = DATE_LINE.fullmatch(line)
        if parsed:
            month_day, explicit_year = parsed.groups()
            month = datetime.strptime(month_day.split()[0], "%b").month
            year = int(explicit_year) if explicit_year else year + int(prior_month >= 10 and month <= 2)
            prior_month = month
            day = datetime.strptime(f"{month_day} {year}", "%b %d %Y").date()
        if active and " v " in line:
            match = RESULT_LINE.match(line)
            if not day or not match or " pen." in line or " a.e.t." in line:
                raise ValueError(f"Unsupported regular-time row in {path}: {line}")
            home, away, h, a = match.groups()
            groups[day].append((home.strip(), away.strip(), int(h), int(a)))
    if not groups:
        raise ValueError(f"No parsed group or league results in {path}")
    return sorted(groups.items())


def groups_for(root, code, season):
    if code == "BSA":
        return txt_season(root/"brazil"/"brazil"/f"{season}_br1.txt", season, ("Matchday",))
    if code == "CLI":
        return txt_season(root/"brazil"/"copa-libertadores"/f"{season}_copal.txt", season, ("Group", "Gruppe"))
    if code == "CL":
        return txt_season(root/"cl"/season/"cl.txt", season, ("Group", "Gruppe", "League"))
    data = json.loads((root/"wc"/season/"worldcup.json").read_text(encoding="utf-8"))
    groups = defaultdict(list)
    for match in data["matches"]:
        if match.get("group"):
            score = match["score"]
            h, a = score["ft"] if isinstance(score, dict) else score
            if any(type(x) is not int or x < 0 for x in (h, a)):
                raise ValueError(f"Invalid World Cup score in {season}")
            groups[date.fromisoformat(match["date"])].append((match["team1"], match["team2"], h, a))
    return sorted(groups.items())


def competition_rows(root, code, include_final):
    if code in DOMESTIC:
        split = (*TRAIN, *TUNE, FINAL) if include_final else (*TRAIN, *TUNE)
        series = read_seasons(root/"json", DOMESTIC[code], split=split, before=None,
                              excluded="2024-25" if include_final else None, missing_final=include_final)
        series = list(series)
        return series, set(TUNE), FINAL
    split = SOURCES[code]
    previous = set()
    series = []
    for season in (split if include_final else split[:-1]):
        days = groups_for(root, code, season)
        teams = {team for _, games in days for game in games for team in game[:2]}
        series.append((season, teams & previous, days, 0))
        previous = teams
    return series, set(split[-3:-1]), split[-1]


def freeze(root):
    manifest = {}
    for code in COMPETITIONS:
        seasons, tuning, _ = competition_rows(root, code, False)
        rows = list(walk(seasons, code, include_form=True))
        train = [r for r in rows if r[1] not in tuning]
        tune = [r for r in rows if r[1] in tuning]
        choices = select_models(train, tune)
        selected = min(choices, key=lambda name: choices[name][0])
        offsets = []
        for row in train:
            p = locked_probabilities(row, choices)[selected]
            offsets.append(log(p / (1-p)))
        form = _fit_logistic([r[4]["form"] for r in train], [int(min(r[-2:]) > 0) for r in train],
                             regularization=.5, offsets=offsets)
        manifest[code] = dict(models=choices, primary=selected, form=form, train_n=len(train), tune_n=len(tune))
    return manifest


def inferences(days, baseline, prediction, actual):
    errors = [(b-y)**2-(p-y)**2 for b, p, y in zip(baseline, prediction, actual)]
    band = interval(days, errors)
    simultaneous = interval(days, errors, comparisons=len(COMPETITIONS))
    return dict(metrics(prediction, actual), gain=mean_gain(errors), ci95=band,
                simultaneous_ci95=simultaneous)


def mean_gain(errors):
    return sum(errors)/len(errors)


def replay(root, manifest):
    report = {}
    for code in COMPETITIONS:
        seasons, _, final = competition_rows(root, code, True)
        rows = [r for r in walk(seasons, code, include_form=True) if r[1] == final]
        models = manifest[code]["models"]
        chosen = manifest[code]["primary"]
        raw = [locked_probabilities(r, models) for r in rows]
        for r, p in zip(rows, raw):
            base = p[chosen]
            offset = log(base/(1-base))
            p["form_ablation"] = _raw({"inputs": r[4]["form"]},
                                      manifest[code]["form"], intercept_offset=offset)
        days = [r[0] for r in rows]
        baseline = [r[2] for r in rows]
        actual = [int(min(r[-2:]) > 0) for r in rows]
        report[code] = {"baseline": metrics(baseline, actual), "primary": chosen,
                        "first_date": days[0], "last_date": days[-1], "missing": seasons[-1][-1],
                        "models": {k: inferences(days, baseline, [p[k] for p in raw], actual) for k in raw[0]}}
    return report


def demo_predictions(archive, snapshot, manifest, journal, now, clock=None):
    """Append one prediction per verified fixture for a frozen research cohort."""
    clock = clock or (lambda: now)
    created = timestamp(snapshot.get("created"))
    if not created or not timedelta(0) <= now-created <= timedelta(hours=30):
        return 0
    seasons = defaultdict(lambda: defaultdict(lambda: defaultdict(list)))

    def team_key(code, name):
        return league_team_key(code, name, translate=False)

    def append(code, season, day, home, away, goals):
        h, a = team_key(code, home), team_key(code, away)
        if h and a and h != a:
            seasons[code][season][day].append((h, a, *goals))

    seen = set()
    for match in archive.values():
        kickoff = timestamp(match.get("utcDate"))
        result = completed_score(match)
        code = match["competition"]["code"]
        season = (match.get("season") or {}).get("startDate")
        if result and kickoff and kickoff < now and code in manifest and season and match["id"] not in seen:
            append(code, season, kickoff.date(), match["homeTeam"]["name"],
                   match["awayTeam"]["name"], result[:2])
            seen.add(match["id"])
    pending = defaultdict(dict)
    cohort = sha256(json.dumps(manifest, sort_keys=True).encode()).hexdigest()
    row_ids = Counter(row.get("fixture_id") for row in snapshot["rows"] if row.get("market") == "Обе забьют")
    for row in snapshot["rows"]:
        code, kickoff = row.get("competition"), timestamp(row.get("kickoff"))
        fixture = row.get("fixture_id")
        if (row.get("market") != "Обе забьют" or type(fixture) is not int
                or row_ids[fixture] != 1 or str(fixture) in journal or fixture in seen
                or code not in manifest or not seasons[code]
                or not kickoff or not now < kickoff <= now + timedelta(days=7)
                or (row.get("schedule") or {}).get("status") != "verified"):
            continue
        h, a = team_key(code, row.get("home")), team_key(code, row.get("away"))
        if not h or not a or h == a:
            continue
        key = (str(kickoff.date()), h, a)
        pending[code].setdefault(key, []).append(row)
    count = 0
    for code, queries in pending.items():
        current = max(seasons[code])
        by_day = defaultdict(dict)
        for (day, home, away), rows in queries.items():
            if len(rows) == 1:
                by_day[day][home, away] = rows[0]
        previous = set()
        series = []
        for season, days in sorted(seasons[code].items()):
            teams = {t for games in days.values() for game in games for t in game[:2]}
            series.append((season, teams & previous, sorted(days.items()), 0))
            previous = teams
        # Append queries to the real calendar day, so older eligible results
        # are released normally. Unknown future scores never enter history.
        for day, matches in by_day.items():
            day = date.fromisoformat(day)
            seasons[code][current][day].extend((h, a, None, None) for h, a in matches)
        season, returning, _, missing = series[-1]
        series[-1] = season, returning, sorted(seasons[code][current].items()), missing
        query_order = {day: iter(matches.values()) for day, matches in by_day.items()}
        for prediction in walk(series, code):
            day, _, baseline, *_, h, _ = prediction
            if h is not None:
                continue
            row = next(query_order[day])
            saved_at = clock()
            kickoff = timestamp(row["kickoff"])
            if saved_at >= kickoff or str(row["fixture_id"]) in journal:
                continue
            journal[str(row["fixture_id"])] = dict(
                fixture_id=row["fixture_id"], home=row["home"], away=row["away"],
                competition=code, market="Обе забьют", kickoff=row["kickoff"],
                created=saved_at.isoformat(), model_lock=cohort,
                primary=manifest[code]["primary"], predictions=locked_probabilities(prediction, manifest[code]["models"]),
                baseline=baseline, result=None)
            count += 1
    return count


def settle_demo(journal, archive, now):
    matched = {}
    for key, row in journal.items():
        if row["result"] is not None:
            continue
        fixture = archive.get(key) or {}
        code = row["competition"]
        if fixture.get("id") != row["fixture_id"] or (fixture.get("competition") or {}).get("code") != code:
            continue
        teams = [league_team_key(code, (fixture.get(side + "Team") or {}).get("name"), False)
                 for side in ("home", "away")]
        expected = [league_team_key(code, row.get(side), False) for side in ("home", "away")]
        if all(teams) and teams == expected:
            matched[key] = fixture
    return settle(journal, matched, now)


def confirm_demo(journal, manifest, now):
    # One prespecified look after the 2026/27 season. Early status checks
    # report counts only, to avoid repeatedly testing a growing sample.
    checkpoint = datetime(2027, 7, 15, tzinfo=timezone.utc)
    cohort = sha256(json.dumps(manifest, sort_keys=True).encode()).hexdigest()
    groups = defaultdict(list)
    for r in journal.values():
        created, kickoff = timestamp(r.get("created")), timestamp(r.get("kickoff"))
        if (r.get("model_lock") == cohort and type(r.get("result")) is int
                and r["result"] in (0, 1) and created and kickoff and created < kickoff < checkpoint
                and r["competition"] in manifest and r["primary"] == manifest[r["competition"]]["primary"]):
            groups[r["competition"]].append(r)
    report = {}
    for code in COMPETITIONS:
        rows = sorted(groups[code], key=lambda r: r["kickoff"])
        report[code] = {"n": len(rows), "confirmed": False}
        if now < checkpoint or len(rows) < MIN_HOLDOUT:
            continue
        score = inferences([r["kickoff"][:10] for r in rows], [r["baseline"] for r in rows],
                           [r["predictions"][r["primary"]] for r in rows], [r["result"] for r in rows])
        band = score["simultaneous_ci95"]
        report[code].update(score=score, confirmed=bool(band and band[0] >= MIN_GAIN))
    return {"checkpoint": checkpoint.isoformat(), "leagues": report}


def load_json(path, fallback=None):
    if fallback is not None and not path.exists():
        return fallback
    return json.loads(path.read_text(encoding="utf-8"))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=("freeze", "replay", "collect", "confirm"))
    parser.add_argument("data", type=Path)
    parser.add_argument("--manifest", type=Path, default=Path("btts_research_lock.json"))
    parser.add_argument("--snapshot", type=Path, default=Path("state/snapshot.json"))
    parser.add_argument("--journal", type=Path, default=Path("state/btts_demo.json"))
    parser.add_argument("--status", type=Path, default=Path(DEMO_STATUS))
    args = parser.parse_args()
    if args.mode == "freeze":
        print(json.dumps(freeze(args.data), indent=2, sort_keys=True))
    elif args.mode == "replay":
        print(json.dumps(replay(args.data, load_json(args.manifest)), indent=2))
    else:
        manifest = load_json(args.manifest)
        if sha256(json.dumps(manifest, sort_keys=True).encode()).hexdigest() != DEMO_LOCK:
            raise SystemExit("Frozen BTTS manifest mismatch")
        journal = load_json(args.journal, {})
        clock = lambda: datetime.now(timezone.utc)
        now = clock()
        if args.mode == "confirm":
            print(json.dumps(confirm_demo(journal, manifest, now), indent=2))
        else:
            archive = load_json(args.data)
            settled = settle_demo(journal, archive, now)
            added = demo_predictions(archive, load_json(args.snapshot), manifest, journal, now, clock)
            if added or settled:
                save_archive(args.journal, journal)
            status = dict(checked_at=clock().isoformat(), added=added, settled=settled, leagues=counts(journal))
            save_archive(args.status, status)
            print(json.dumps(status))


if __name__ == "__main__":
    main()
