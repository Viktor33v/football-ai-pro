import json,os,tempfile
from pathlib import Path
from datetime import datetime,timezone,timedelta
from collections import Counter
import corners,cards
from smart import LABELS, LIMITS
from forward28 import archive, key as forward_key, regular_full_score, settle
from schedule import csv_schedule_key
from bookmaker import attach_quotes, timestamp
from handicaps import HANDICAP_LABELS
from model_versions import VERSION, tag_legacy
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
            rows.append(dict(fixture_id=r.get("fixture_id"),home=r["home"],away=r["away"],date=r["date"],kickoff=r["kickoff"],competition=r.get("competition"),schedule=r.get("schedule"),group="goals",sample=r.get("sample"),market=LABELS[i],p=p,selected=p>=LIMITS[i]))
            if i == 3 and r.get("btts_source") in {"individual", "league"}:
                rows[-1]["btts_source"] = r["btts_source"]
    for group,mod in [("corners",corners),("cards",cards)]:
        d=load(group+".json",{})
        calibration_audit.update(d.get("calibration_audit", {}))
        for i,rr in d.get("metrics",{}).items():
            if rr and int(i) in mod.ACTIVE_MARKETS:
                label = mod.MARKETS[int(i)][0]
                diagnostics[label] = dict(n=len(rr), model=sum((p-y)**2 for p,b,y in rr)/len(rr),
                                          baseline=sum((b-y)**2 for p,b,y in rr)/len(rr))
                calibration_markets[label] = [[round(p, 6), y] for p, _, y in rr]
        for i,rs in d.get("picks",{}).items():
            i=int(i)
            if i not in mod.ACTIVE_MARKETS: continue
            for r in rs:
                if csv_schedule_key(r) in blocked: continue
                row=dict(r,group=group,market=mod.MARKETS[i][0],selected=r["p"]>=.65)
                rows.append(row)
                if row["selected"] and r["date"]>today:
                    key = csv_journal_key(dict(row, index=i))
                    journal.setdefault(key, dict(row, index=i, created=now.isoformat(), result=None,
                                                 model_version=VERSION))
                row["index"] = i
    odds_audit = {}
    print(f"Confirmed bookmaker quotes: {attach_quotes(rows, now, diagnostics=odds_audit)}")
    # Use the same exact CSV fixture association and gates as the Telegram views.
    from commands import reconcile, rejection_reasons
    from reliability26 import baseline_evidence, calibration_summary, reliability
    checked_at = datetime.now(timezone.utc)
    goal_audit = load("state/forward28.json", {})
    tag_legacy(goal_audit)
    archive(goal_audit, rows, now)
    results = load("state/v28_results.json", {})
    settle(goal_audit, results, checked_at)
    context = {"diagnostics": diagnostics}
    for row in reconcile(rows):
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
        if entry is not None and "priced_forecast" not in entry:
            capture(entry, row, checked_at, qualified)
            if row["group"] != "goals" and "priced_forecast" in entry:
                entry["fixture_id"] = row["fixture_id"]

    pending={}
    for r in journal.values():
        if r["result"] is None and r["date"]<today: pending.setdefault(r["league"],[]).append(r)
    for league,rs in pending.items():
        try: history=corners.read(league,"results")
        except Exception as e:
            for r in rs: r["settlement_issue"]="source_unavailable"
            continue
        completed,ambiguous=completed_result_index(history,today)
        for r in rs:
            fixture_key=(r["date"],r["home"],r["away"])
            if fixture_key in ambiguous:
                r["settlement_issue"]="ambiguous_fixture"
                continue
            x=completed.get(fixture_key)
            if x is None:
                r["settlement_issue"]="fixture_not_found"
                continue
            if r["group"]=="corners":
                _,k,half=corners.MARKETS[r["index"]]; v=corners.counts(x)
                if v is None:
                    r["settlement_issue"]="missing_corner_stats"
                    continue
                pair=v[2:] if half else v[:2]
                if None in pair:
                    r["settlement_issue"]="missing_first_half_corners"
                    continue
                value=sum(pair)
            else:
                _,k,side=cards.MARKETS[r["index"]]; v=cards.pair(x,"yellow")
                if v is None:
                    r["settlement_issue"]="missing_card_stats"
                    continue
                value=[sum(v),v[0],v[1]][side]
            r["result"]=int(value>=k)
            r.pop("settlement_issue",None)
            r["settled_at"]=now.isoformat()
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
         diagnostics=diagnostics, calibration=calibration, history_coverage=load("history_coverage.json", {}),
         history_comparison={"previous_created":previous.get("created"),"markets":changes},
         odds_audit=odds_audit, priced_audit=summary(goal_audit, journal),
         handicap_settlement=dict(handicap)))
if __name__=="__main__": run()
