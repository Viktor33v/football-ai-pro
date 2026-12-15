import os,json,math,tempfile
from collections import Counter, defaultdict, deque
from datetime import datetime,timezone,timedelta
from bot import PRODUCT, api,prob,send
from backtest import LABELS as LEGACY_LABELS
from handicaps import HANDICAPS, outcomes, probabilities
from schedule import BISHKEK, load_upcoming, screen_fixtures
from calibration import validate_walk_forward
from btts import individual_model, matchup_rates
from forward28 import regular_full_score
from model_versions import VERSION, tag_legacy
from btts_v31 import MatchHistory, assess

LABELS = [*LEGACY_LABELS, *(market[0] for market in HANDICAPS.values())]

LIMITS={0:.70, 2:.60, 3:.60, **dict.fromkeys(HANDICAPS, .65)}
def completed_score(match):
    score = match.get("score") or {}
    if match.get("status") != "FINISHED" or score.get("duration") not in (None, "REGULAR"):
        return None
    full = score.get("fullTime") or {}
    half = score.get("halfTime") or {}
    values = (full.get("home"), full.get("away"), half.get("home"), half.get("away"))
    if any(type(value) is not int or value < 0 for value in values):
        return None
    if values[0] >= values[2] and values[1] >= values[3]:
        return values


def collect_history(today, cached):
    start = today - timedelta(days=365)
    archive = {int(key): match for key, match in cached.items()}
    fresh = set()
    window_counts = {}
    for offset in range(1, 366, 7):
        end = today - timedelta(days=offset)
        begin = max(start, end - timedelta(days=6))
        matches = api(f"matches?dateFrom={begin}&dateTo={end}")["matches"]
        valid_count = 0
        for match in matches:
            day = match.get("utcDate", "")[:10]
            if not str(begin) <= day <= str(end) or match.get("status") != "FINISHED":
                continue
            match_id = match["id"]
            if completed_score(match) is not None:
                fresh.add(match_id)
                valid_count += 1
                archive[match_id] = match
            else:
                if regular_full_score(match) and (match_id not in archive or completed_score(archive[match_id]) is None):
                    archive[match_id] = match
                else:
                    archive.setdefault(match_id, match)
        window_counts[str(begin)] = valid_count

    training = {
        match_id: match for match_id, match in archive.items()
        if str(start) <= match.get("utcDate", "")[:10] < str(today)
        and completed_score(match) is not None
    }
    coverage = dict(
        start=str(start), end_exclusive=str(today),
        usable_from_api=len(fresh), usable_from_archive=len(training.keys() - fresh),
        archived=len(archive), by_week_from_api=window_counts,
        by_competition=dict(Counter(m["competition"]["code"] for m in training.values())),
    )
    return archive, training, coverage


def reconcile_pending_results(now, archive, pending, reader=api):
    """Bounded ID lookup when a completed fixture was missing from a date feed."""
    from bookmaker import timestamp
    ids = set()
    for row in pending:
        fixture = row.get("fixture_id")
        kickoff = timestamp(row.get("kickoff"))
        if (type(fixture) is int and row.get("result") is None and kickoff
                and now - timedelta(days=90) <= kickoff <= now - timedelta(hours=3)
                and not regular_full_score(archive.get(fixture, {}))):
            ids.add(fixture)
    ids = sorted(ids)
    if not ids:
        return
    offset = int(now.timestamp() // 21600) * 8 % len(ids)
    for fixture in (ids[offset:] + ids[:offset])[:8]:
        try:
            result = reader(f"matches/{fixture}")
        except RuntimeError as error:
            if str(error) == "Football API HTTP 404":
                continue
            # A key or service error will affect the remainder of the batch.
            break
        except (OSError, ValueError):
            break
        if not isinstance(result, dict) or result.get("id") != fixture:
            continue
        if regular_full_score(result) or not regular_full_score(archive.get(fixture, {})):
            archive[fixture] = result


def save_archive(path, archive):
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir="state", delete=False) as f:
        temporary = f.name
        try:
            json.dump(archive, f, ensure_ascii=False)
            f.close()
            os.replace(temporary, path)
        finally:
            if os.path.exists(temporary):
                os.unlink(temporary)


def goal_forecasts(history, upcoming, now, *, team_challengers=False):
    days=defaultdict(list)
    for m in history:
        v=completed_score(m)
        if v is None: continue
        ft=v[0]+v[1]; ht=v[2]+v[3]
        y={0:int(ht>=1), 2:int(ft>=3), 3:int(min(v[:2])>=1), **outcomes(*v[:2])}
        if m["utcDate"][:10]<str(now.date()): days[m["utcDate"][:10]].append((m,v,y))
    teams=defaultdict(list); leagues=defaultdict(list); prior=[]
    league_goals = defaultdict(lambda: [0, 0])
    def strength(t):
        xs=teams[t][-20:]
        return sum(z[0]-z[1] for z in xs)/(len(xs)+8)
    def av(t,side,j):
        xs=teams[t][-20:]; spec=[z for z in teams[t] if z[4]==side][-10:]
        w=[.92**(len(xs)-1-i) for i in range(len(xs))]
        g=sum(z[j]*q for z,q in zip(xs,w))/sum(w)
        return (sum(z[j] for z in spec)+4*g)/(len(spec)+4)
    def adj(t,j,sign):
        xs=teams[t][-20:]
        return sum(z[j]*math.exp(max(-.35,min(.35,sign*.12*z[5]))) for z in xs)/len(xs)
    def forecast(a,b,l):
        base={i:(sum(z[i] for z in prior)+2)/(len(prior)+4) for i in LIMITS}
        lg={i:(sum(z[i] for z in leagues[l])+30*base[i])/(len(leagues[l])+30) for i in LIMITS}
        hh=(av(a,1,0)+av(b,0,1))/2; aa=(av(b,0,0)+av(a,1,1))/2
        hh=(hh+(adj(a,0,1)+adj(b,1,-1))/2)/2
        aa=(aa+(adj(b,0,1)+adj(a,1,-1))/2)/2
        p={0:(base[0]+lg[0])/2, 2:(prob(hh+aa,3)+3*lg[2])/4}
        half = (av(a,1,2)+av(b,0,3)+av(a,1,3)+av(b,0,2))/2
        p[0] = (prob(half,1)+p[0])/2
        home_rate, away_rate = (
            (total + 10 * prior_rate) / (len(leagues[l]) + 10)
            for total, prior_rate in zip(league_goals[l], (1.5, 1.2))
        )
        p[3] = individual_model(teams[a], teams[b], home_rate, away_rate, prob)
        p.update(probabilities(hh, aa))
        rates = matchup_rates(teams[a], teams[b], home_rate, away_rate)
        rates["v30_previous"] = p[3]
        return p, lg, rates
    goal_test={i: [] for i in LIMITS}
    btts_records = []
    btts_history = MatchHistory(team_challengers=team_challengers)
    delayed_results = deque()

    def advance_btts(day):
        # Late kickoffs may finish after midnight. Exclude the preceding UTC day.
        embargo = (datetime.fromisoformat(day).date() - timedelta(days=1)).isoformat()
        while delayed_results and delayed_results[0][0] < embargo:
            _, results = delayed_results.popleft()
            btts_history.add_day(results)

    delayed_goals = deque()

    def release_goals(day):
        embargo = (datetime.fromisoformat(day).date() - timedelta(days=1)).isoformat()
        while delayed_goals and delayed_goals[0][0] < embargo:
            _, pending = delayed_goals.popleft()
            for a,b,l,v,y,sa,sb in pending:
                teams[a].append((*v,1,sb)); teams[b].append((v[1],v[0],v[3],v[2],0,sa))
                leagues[l].append(y); prior.append(y)
                league_goals[l][0] += v[0]
                league_goals[l][1] += v[1]

    for day,ms in sorted(days.items()):
        advance_btts(day)
        release_goals(day)
        pending=[]
        for m,v,y in sorted(ms,key=lambda item:(item[0]["utcDate"],item[0]["id"])):
            a=m["homeTeam"]["id"]; b=m["awayTeam"]["id"]
            l=m["competition"]["id"]
            if min(len(teams[a]),len(teams[b]))>=12 and len(leagues[l])>=20:
                pp,bb,rates=forecast(a,b,l)
                if btts_history.eligible(a, b, l):
                    btts_rates, baseline = btts_history.features(a, b, l)
                    btts_records.append((day, btts_rates, baseline, v[0], v[1], rates, bb[3]))
                for i in LIMITS: goal_test[i].append((day,pp[i],bb[i],y[i]))
            pending.append((a,b,l,v,y,strength(a),strength(b)))
        delayed_goals.append((day, pending))
        delayed_results.append((day, [
            btts_history.stage(a, b, league, v[0], v[1]) for a, b, league, v, *_ in pending
        ]))
    advance_btts(str(now.date()))
    release_goals(str(now.date()))
    _, btts = assess(btts_records, team_challengers=team_challengers)
    # The pooled audit is research evidence. Publication requires a model
    # independently confirmed in its own league; none qualify yet.
    btts["pooled_gate_passed"] = btts.get("enabled", False)
    btts["enabled"] = False
    held_out = [row for row in btts_records if row[0] >= btts.get("cutoff", "9999")]
    scored = {i: validate_walk_forward(rows) for i, rows in goal_test.items() if i != 3}
    calibrated = {i: result[:2] for i, result in scored.items()}
    calibrated[3] = (float, [(base, base, int(min(h, a) > 0))
                             for _, _, base, h, a, *_ in held_out])
    candidates=[]
    for m in upcoming:
        if m["status"] not in ("TIMED","SCHEDULED"): continue
        k=datetime.fromisoformat(m["utcDate"].replace("Z","+00:00"))
        if k<=now: continue
        a=m["homeTeam"]["id"]; b=m["awayTeam"]["id"]; l=m["competition"]["id"]
        if min(len(teams[a]),len(teams[b]))<12 or len(leagues[l])<20: continue
        p,_,_=forecast(a,b,l)
        _, p[3] = btts_history.features(a, b, l)
        p = {i: calibrated[i][0](value) for i, value in p.items()}
        candidates.append((m,k,p,[min(20,len(teams[a])),min(20,len(teams[b]))]))
    audit = {LABELS[i]: result[2] for i, result in scored.items()}
    models = btts.get("models")
    audit[LABELS[3]] = {"n": 0}
    if models:
        deployed = models["league"]
        audit[LABELS[3]] = dict(
            n=deployed["n"], cutoff=btts["cutoff"], train_n=btts["train_n"],
            raw_brier=deployed["brier"], calibrated_brier=deployed["brier"],
            baseline_brier=models["league"]["brier"], raw_gap=deployed["gap"],
            calibrated_gap=deployed["gap"], tune_n=btts["tune_n"],
            raw=deployed, model=deployed, baseline=models["league"],
        )
    return candidates, {i: result[1] for i, result in calibrated.items()}, btts, audit



def run():
    now=datetime.now(timezone.utc); today=now.date()
    cache_path = "state/v28_results.json"
    cached = {}
    if os.path.exists(cache_path):
        with open(cache_path, encoding="utf-8") as f:
            cached = json.load(f)
    archive, raw, coverage = collect_history(today, cached)
    print("История голов:", json.dumps(coverage, ensure_ascii=False))
    upcoming, pipeline = load_upcoming(now, api)
    for match in upcoming:
        if regular_full_score(match) and (match["id"] not in archive or completed_score(match) is not None
                                         or completed_score(archive[match["id"]]) is None):
            archive[match["id"]] = match
    pending = []
    for path in ("state/forward28.json", "state/extra_journal.json"):
        if os.path.exists(path):
            with open(path, encoding="utf-8") as f:
                pending.extend(json.load(f).values())
    reconcile_pending_results(now, archive, pending)
    upcoming, verification, blocked = screen_fixtures(upcoming, now, counts=pipeline)
    candidates, goal_test, btts, audit = goal_forecasts(raw.values(), upcoming, now)
    print("BTTS chronological holdout:", json.dumps(btts))
    days = defaultdict(Counter)
    for match in upcoming:
        kickoff = datetime.fromisoformat(match["utcDate"])
        day = kickoff.astimezone(BISHKEK).date().isoformat()
        days[day]["active"] += 1
        days[day]["verified"] += verification[match["id"]]["status"] == "verified"
    for _, kickoff, _, _ in candidates:
        days[kickoff.astimezone(BISHKEK).date().isoformat()]["with_model_history"] += 1
    pipeline["by_bishkek_date"] = dict(sorted(days.items()))
    pipeline["with_model_history"] = len(candidates)
    coverage["fixture_pipeline"] = pipeline
    coverage["btts_holdout"] = btts
    coverage["schedule_confirmation"] = dict(Counter(
        evidence.get("source", "unknown") for evidence in verification.values()
        if evidence["status"] == "verified"
    ))
    coverage["schedule_status"] = dict(Counter(item["status"] for item in verification.values()))
    print("Schedule confirmations:", json.dumps(coverage["schedule_confirmation"], ensure_ascii=False))
    with open("verified_fixtures.json", "w", encoding="utf-8") as f:
        json.dump([
            dict(fixture_id=m["id"], home=m["homeTeam"]["name"], away=m["awayTeam"]["name"],
                 date=m["utcDate"][:10], kickoff=m["utcDate"], competition=m["competition"]["code"],
                 schedule=verification[m["id"]])
            for m in upcoming if verification[m["id"]]["status"] == "verified"
        ], f, ensure_ascii=False)
    with open("schedule_blocks.json", "w", encoding="utf-8") as f:
        json.dump(blocked, f, ensure_ascii=False)
    os.makedirs("state",exist_ok=True)
    save_archive(cache_path, archive)
    with open("history_coverage.json", "w", encoding="utf-8") as f:
        json.dump(coverage, f, ensure_ascii=False)
    with open("goals.json","w",encoding="utf-8") as f:
        json.dump([dict(fixture_id=m["id"],home=m["homeTeam"]["name"],away=m["awayTeam"]["name"],home_short=m["homeTeam"].get("shortName"),away_short=m["awayTeam"].get("shortName"),date=k.date().isoformat(),kickoff=k.isoformat(),p=p,btts_source="league",sample=sample,competition=m["competition"]["code"],schedule=verification[m["id"]]) for m,k,p,sample in candidates],f,ensure_ascii=False)
    with open("goal_calibration_audit.json", "w", encoding="utf-8") as f:
        json.dump(audit, f, ensure_ascii=False)
    with open("state/goal_calibration.json","w",encoding="utf-8") as f:
        json.dump({"created":now.isoformat(),"markets":{LABELS[i]:[[round(p,6),y] for p,b,y in rs] for i,rs in goal_test.items()}},f,ensure_ascii=False)
    with open("goal_metrics.json","w",encoding="utf-8") as f: json.dump({LABELS[i]:dict(n=len(rs),model=sum((p-y)**2 for p,b,y in rs)/len(rs),baseline=sum((b-y)**2 for p,b,y in rs)/len(rs)) for i,rs in goal_test.items() if rs},f)
    path="state/journal.json"
    if os.path.exists(path):
        with open(path,encoding="utf-8") as f: journal=json.load(f)
    else: journal={}
    tag_legacy(journal)
    for r in journal.values():
        if r["result"] is not None:
            continue
        match = archive.get(int(r["id"]))
        full = regular_full_score(match) if match else None
        if full is None:
            continue
        fh, fa = full
        results = {2: fh + fa >= 3, 3: min(fh, fa) >= 1, **outcomes(fh, fa)}
        values = completed_score(match)
        if values is not None:
            _, _, hh, ha = values
            results.update({0: hh + ha >= 1, 1: hh + ha >= 2, 4: fh + fa - hh - ha >= 1})
        if r["market"] not in results:
            continue
        r["kickoff"] = datetime.fromisoformat(match["utcDate"].replace("Z", "+00:00")).isoformat()
        r["result"] = int(results[r["market"]])
    lines=[f"⚽ {PRODUCT} • ДЕМО","Пороги экспериментальные. Коэффициент 1/p — расчётный, не букмекерский.",f"Матчей с выборкой: {len(candidates)}"]
    for i in LIMITS:
        label=LABELS[i]
        picks=sorted([r for r in candidates if r[2][i]>=LIMITS[i] and verification[r[0]["id"]]["status"] == "verified"],key=lambda r:r[2][i],reverse=True)[:5]
        lines.append(f"\n{label} | порог {LIMITS[i]:.0%}")
        if not picks: lines.append("Нет кандидатов")
        for m,k,p,_ in picks:
            if k<=datetime.now(timezone.utc): continue
            key=f'{m["id"]}:{i}:{VERSION}'
            name=m["homeTeam"]["name"]+" — "+m["awayTeam"]["name"]
            local=k.astimezone(timezone(timedelta(hours=6)))
            source = " (средняя частота лиги)" if i == 3 else ""
            lines.append(f"{name} | {local:%d.%m %H:%M} | {p[i]:.1%}{source} | 1/p: {1/p[i]:.2f}")
            journal.setdefault(key,dict(id=str(m["id"]),market=i,p=p[i],kickoff=k.isoformat(),created=now.isoformat(),result=None,model_version=VERSION))
    future=sum(r["result"] is None and datetime.fromisoformat(r["kickoff"])>now for r in journal.values())
    lines.append(f"\nЖурнал: первый прогноз на матч/рынок. Предстоящих прогнозов: {future}")
    for n in (7,30,90):
        lines.append(f"За {n} дней:")
        for i in LIMITS:
            label=LABELS[i]
            rs=[r for r in journal.values() if r["market"]==i and now-timedelta(days=n)<=datetime.fromisoformat(r["kickoff"])<=now]
            done=[r for r in rs if r["result"] is not None]; wins=sum(r["result"] for r in done)
            rate=f" ({wins/len(done):.0%})" if done else ""
            lines.append(f"{label}: {wins}/{len(done)}{rate}; без результата {len(rs)-len(done)}")
    with open(path,"w",encoding="utf-8") as f: json.dump(journal,f,ensure_ascii=False,indent=2)
    chunk=""
    for line in lines:
        if len(chunk)+len(line)>3500:
            send(os.environ["TELEGRAM_CHAT_ID"],chunk); chunk=""
        chunk+=line+"\n"
    if chunk: send(os.environ["TELEGRAM_CHAT_ID"],chunk)
if __name__=="__main__": run()
