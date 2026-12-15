import json,os,tempfile
from pathlib import Path
from datetime import datetime,timezone,timedelta
from collections import Counter
import corners,cards
from smart import LABELS, LIMITS
from forward28 import archive, key as forward_key, regular_full_score, settle
from schedule import csv_schedule_key
from bookmaker import attach_quotes, same_kickoff_minute, timestamp
from soccersapi import FreeSoccer
from handicaps import HANDICAP_LABELS
from model_versions import STRICT_CSV_VERSIONS, VERSION, tag_legacy
from priced_audit import capture, summary

def load(path,default):
    if not os.path.exists(path): return default
    with open(path,encoding="utf-8") as f: return json.load(f)
def save(path,obj):
    destination = Path(path)
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=destination.parent,
                                     delete=False) as stream:
        temporary = Path(stream.name)
        try:
            json.dump(obj, stream, ensure_ascii=False, indent=2)
            stream.close()
            os.replace(temporary, destination)
        finally:
            temporary.unlink(missing_ok=True)
def completed_result_index(history,today):
    """Index only unambiguous completed CSV matches; return duplicate keys."""
    actual={}
    ambiguous=set()
    for x in history:
        try:
            key=(x["date"],x["home"],x["away"])
            if x["date"]>=today: continue
        except (KeyError,TypeError): continue
        if key in actual: ambiguous.add(key)
        else: actual[key]=x
    completed={key:x for key,x in actual.items()
               if str(x.get("ft_home","")).isdigit() and str(x.get("ft_away","")).isdigit()
               and key not in ambiguous}
    return completed,ambiguous

def csv_journal_key(row):
    return json.dumps([row["group"], row["league"], row["date"], row["home"], row["away"],
                       row["index"], VERSION], ensure_ascii=False)


def settle_extra(record, completed, ambiguous, results, soccer, now, source_issue):
    identity = record["date"], record["home"], record["away"]
    if identity in ambiguous:
        record["settlement_issue"] = "ambiguous_fixture"
        return
    csv = completed.get(identity, {})
    group, index = record["group"], record["index"]
    half = group == "corners" and corners.MARKETS[index][2]
    if group == "corners":
        pair = corners.counts(csv)
        raw = pair[2:] if pair and half else pair[:2] if pair else None
        issue = "missing_first_half_corners" if pair and half else "missing_corner_stats"
    else:
        raw = cards.pair(csv, "yellow")
        issue = "missing_card_stats"
    if raw and None in raw:
        raw = None
    independent = None
    kickoff = timestamp(record.get("kickoff"))
    if kickoff and record.get("model_version") in STRICT_CSV_VERSIONS:
        fixture = results.get(str(record.get("fixture_id")), {})
        score = regular_full_score(fixture)
        actual = timestamp(fixture.get("utcDate"))
        created = timestamp(record.get("created"))
        if not score or not (actual and actual < now and created and created < actual
                             and same_kickoff_minute(kickoff, actual)):
            record["settlement_issue"] = "unconfirmed_result_fixture"
            return
        record["actual_kickoff"] = actual.isoformat()
        if csv and (int(csv["ft_home"]), int(csv["ft_away"])) != score:
            record["settlement_issue"] = "conflicting_regular_score"
            return
        if not half:
            independent = soccer.match_stats(record, actual, score).get(
                "corners" if group == "corners" else "yellowcards")
    if raw is not None and independent is not None and raw != independent:
        record["settlement_issue"] = "conflicting_stats"
        return
    pair = raw if raw is not None else independent
    if pair is None:
        record["settlement_issue"] = issue if csv else source_issue
        return
    if group == "corners":
        hit = sum(pair) >= corners.MARKETS[index][1]
    else:
        _, threshold, side = cards.MARKETS[index]
        hit = [sum(pair), *pair][side] >= threshold
    record.update(result=int(hit), settled_at=now.isoformat(),
                  result_source=("open-matchday и SoccersAPI" if raw is not None and independent is not None
                                 else "open-matchday" if raw is not None else "SoccersAPI"))
    record.pop("settlement_issue", None)



def publication_funnel(rows, context, checked_at):
    from bookmaker import current_quote, exact_quote_identity
    from commands import daily_forecast_gates, daily_quality_failure, future_kickoff, reasons

    counts = Counter(calculated=len(rows))
    for row in rows:
        if not future_kickoff(row, checked_at):
            continue
        counts["future_with_time"] += 1
        if (row.get("schedule") or {}).get("status") != "verified":
            continue
        counts["verified_schedule"] += 1
        if reasons(row, context) or daily_quality_failure(row, context, checked_at):
            continue
        counts["confirmed_quality"] += 1
        quote = current_quote(row, checked_at)
        if not quote or not exact_quote_identity(row, quote):
            continue
        counts["fresh_exact_quote"] += 1
        if quote["price"] < 1.20:
            continue
        counts["minimum_price"] += 1
        if not daily_forecast_gates(row, context, checked_at):
            counts["strict_positive_ev"] += 1
    return {key: counts[key] for key in ("calculated", "future_with_time", "verified_schedule",
            "confirmed_quality", "fresh_exact_quote", "minimum_price", "strict_positive_ev")}

def run():
    now=datetime.now(timezone.utc); today=now.date().isoformat()
    os.makedirs("state",exist_ok=True)
    previous=load("state/snapshot.json",{})
    blocked = {tuple(key) for key in load("schedule_blocks.json", [])}
    calibration = load("state/goal_calibration.json", {})
    calibration_markets = calibration.setdefault("markets", {})
    calibration_audit = load("goal_calibration_audit.json", {})
    rows=[]; diagnostics=load('goal_metrics.json',{}); journal=load("state/extra_journal.json",{})
    tag_legacy(journal)
    for r in load("goals.json",[]):
        for i in LIMITS:
            probabilities = r["p"]
            p = probabilities.get(str(i)) if isinstance(probabilities, dict) else probabilities[i] if i < len(probabilities) else None
            if p is None: continue
            rows.append(dict(fixture_id=r.get("fixture_id"),home=r["home"],away=r["away"],home_short=r.get("home_short"),away_short=r.get("away_short"),date=r["date"],kickoff=r["kickoff"],competition=r.get("competition"),schedule=r.get("schedule"),group="goals",sample=r.get("sample"),market=LABELS[i],p=p,selected=p>=LIMITS[i]))
            if i == 3 and r.get("btts_source") in {"individual", "league"}:
                rows[-1]["btts_source"] = r["btts_source"]
    for group,mod in [("corners",corners),("cards",cards)]:
        d=load(group+".json",{})
        calibration_audit.update({label: audit for label, audit in d.get("calibration_audit", {}).items()
                                  if label not in corners.UNAVAILABLE_MARKETS})
        for i,rr in d.get("metrics",{}).items():
            if rr and int(i) in mod.ACTIVE_MARKETS:
                label = mod.MARKETS[int(i)][0]
                if label in corners.UNAVAILABLE_MARKETS:
                    continue
                diagnostics[label] = dict(n=len(rr), model=sum((p-y)**2 for p,b,y in rr)/len(rr),
                                          baseline=sum((b-y)**2 for p,b,y in rr)/len(rr))
                calibration_markets[label] = [[round(p, 6), y] for p, _, y in rr]
        for i,rs in d.get("picks",{}).items():
            i=int(i)
            if i not in mod.ACTIVE_MARKETS or mod.MARKETS[i][0] in corners.UNAVAILABLE_MARKETS: continue
            for r in rs:
                if csv_schedule_key(r) in blocked: continue
                row=dict(r,group=group,market=mod.MARKETS[i][0],selected=r["p"]>=.65)
                rows.append(row)
                row["index"] = i
    for label in corners.UNAVAILABLE_MARKETS:
        calibration_markets.pop(label, None)
    from commands import reconcile, reasons, rejection_reasons
    from reliability26 import baseline_evidence, calibration_summary, reliability
    rows = reconcile(rows, load("verified_fixtures.json", []))
    for row in rows:
        if row["group"] != "goals" and row["selected"] and row["date"] > today:
            entry = journal.setdefault(csv_journal_key(row), dict(
                row, created=now.isoformat(), result=None, model_version=VERSION
            ))
            kickoff = timestamp(row.get("kickoff"))
            if (not entry.get("kickoff_verified_at") and kickoff and kickoff > now
                    and (row.get("schedule") or {}).get("status") == "verified"
                    and (not entry.get("kickoff") or timestamp(entry["kickoff"]) == kickoff)
                    and entry.get("fixture_id", row["fixture_id"]) == row["fixture_id"]):
                entry.update(fixture_id=row["fixture_id"], kickoff=row["kickoff"], schedule=row["schedule"],
                             competition=row["competition"], kickoff_verified_at=now.isoformat())
    context = {"diagnostics": diagnostics}
    odds_audit = {}
    quote_rejections = []
    results = load("state/v28_results.json", {})
    goal_audit = load("state/forward28.json", {})
    history = [
        dict(row, competition=(results.get(str(row.get("fixture_id")), {}).get("competition") or {}).get("code"))
        for row in goal_audit.values() if row.get("priced_forecast")
    ]
    captured = attach_quotes(rows, now, diagnostics=odds_audit, quality=lambda row: not reasons(row, context),
                             historical_rows=[*history, *previous.get("rows", [])], details=quote_rejections)
    print(f"Confirmed bookmaker quotes: {captured}")
    print("Odds API audit:", json.dumps(odds_audit, ensure_ascii=False, sort_keys=True))
    save("odds_diagnostics.json", {"summary": odds_audit, "rejected": quote_rejections})
    checked_at = datetime.now(timezone.utc)
    tag_legacy(goal_audit)
    archive(goal_audit, rows, now)
    settle(goal_audit, results, checked_at)
    for row in rows:
        if not row.get("bookmaker_quote"):
            continue
        market = row["market"]
        evidence = diagnostics.get(market, {})
        quality = reliability(calibration_summary(calibration_markets.get(market), 0, 100),
                              evidence, row.get("sample"), now.isoformat(), checked_at)
        qualified = not rejection_reasons(row, context, checked_at, quality_failed=(
            not quality["status"].startswith("🟢") or not baseline_evidence(evidence)["status"].startswith("🟢")
        ))
        if row["group"] == "goals":
            entry = goal_audit.get(forward_key(row))
        else:
            entry = journal.setdefault(csv_journal_key(row), dict(
                {key: value for key, value in row.items() if key != "bookmaker_quote"},
                created=now.isoformat(), result=None, model_version=VERSION
            ))
        if (entry is not None and "priced_forecast" not in entry
                and entry.get("fixture_id", row.get("fixture_id")) == row.get("fixture_id")
                and (not entry.get("kickoff") or timestamp(entry["kickoff"]) == timestamp(row["kickoff"]))):
            capture(entry, row, checked_at, qualified)
            if row["group"] != "goals" and "priced_forecast" in entry:
                entry["fixture_id"] = row["fixture_id"]

    pending = {}
    soccer = FreeSoccer()
    for record in journal.values():
        if record["result"] is None and record["date"] < today:
            pending.setdefault(record["league"], []).append(record)
    for league, records in pending.items():
        try:
            completed, ambiguous = completed_result_index(corners.read(league, "results"), today)
            source_issue = "fixture_not_found"
        except (OSError, ValueError, TypeError, KeyError):
            completed, ambiguous = {}, set()
            source_issue = "source_unavailable"
        for record in records:
            settle_extra(record, completed, ambiguous, results, soccer, checked_at, source_issue)
    for record in journal.values():
        if record.get("result") is None or not record.get("priced_forecast"):
            continue
        fixture = results.get(str(record.get("fixture_id")))
        if fixture and regular_full_score(fixture):
            actual = timestamp(fixture.get("utcDate"))
            if actual and actual <= checked_at:
                record["actual_kickoff"] = actual.isoformat()
    save("state/extra_journal.json",journal)
    issues={}
    for r in journal.values():
        if r.get("result") is None and r.get("date","")<today:
            issue=r.get("settlement_issue","not_checked")
            issues[issue]=issues.get(issue,0)+1
    handicap = Counter(row.get("settlement_issue", "not_checked") for row in goal_audit.values()
                       if row["market"] in HANDICAP_LABELS and row.get("result") is None)
    save("state/settlement_diagnostics.json", dict(created=now.isoformat(), issues=issues,
                                                  handicaps=dict(handicap)))
    save("state/forward28.json", goal_audit)
    changes={}
    for market,d in diagnostics.items():
        old=previous.get("diagnostics",{}).get(market,{})
        if isinstance(d,dict) and isinstance(old,dict) and type(d.get("n")) is int and type(old.get("n")) is int and d["n"]!=old["n"]:
            changes[market]={"previous":old["n"],"current":d["n"]}
    save("state/calibration_audit.json", dict(created=now.isoformat(), markets=calibration_audit))
    save("state/snapshot.json", dict(created=now.isoformat(), model_version=VERSION, rows=rows,
         diagnostics=diagnostics, unavailable_markets=corners.UNAVAILABLE_MARKETS, calibration=calibration, history_coverage=load("history_coverage.json", {}),
         history_comparison={"previous_created":previous.get("created"),"markets":changes},
         odds_audit=odds_audit, priced_audit=summary(goal_audit, journal),
         forecast_pipeline=publication_funnel(rows, {"diagnostics": diagnostics,
             "calibration": calibration, "created": now.isoformat()}, checked_at),
         handicap_settlement=dict(handicap)))
if __name__=="__main__": run()
