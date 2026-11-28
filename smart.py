import os,json,math,tempfile
from collections import Counter, defaultdict
from datetime import datetime,timezone,timedelta
from bot import api,prob,send
from backtest import LABELS

LIMITS={0:.70, 2:.60, 3:.60}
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


def run():
    now=datetime.now(timezone.utc); today=now.date()
    cache_path = "state/v28_results.json"
    cached = {}
    if os.path.exists(cache_path):
        with open(cache_path, encoding="utf-8") as f:
            cached = json.load(f)
    archive, raw, coverage = collect_history(today, cached)
    print("История голов:", json.dumps(coverage, ensure_ascii=False))
    upcoming=api("matches?dateFrom="+str(today)+"&dateTo="+str(today+timedelta(days=6)))["matches"]
    days=defaultdict(list)
    for m in raw.values():
        v=completed_score(m)
        ft=v[0]+v[1]; ht=v[2]+v[3]
        y={0:int(ht>=1), 2:int(ft>=3), 3:int(min(v[:2])>=1)}
        if m["utcDate"][:10]<str(today): days[m["utcDate"][:10]].append((m,v,y))
    teams=defaultdict(list); leagues=defaultdict(list); prior=[]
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
        p={0:(base[0]+lg[0])/2, 2:(prob(hh+aa,3)+lg[2])/2,
           3:(prob(hh,1)*prob(aa,1)+lg[3])/2}
        # BTTS: venue-specific observed scoring and conceding, shrunk to league prior.
        def rate(t,side,kind):
            xs=teams[t][-20:]
            vs=[z for z in xs if z[4]==side][-10:]
            def hit(z):
                return int(min(z[:2])>0) if kind==2 else int(z[kind]>0)
            overall=(sum(hit(z) for z in xs)+2)/(len(xs)+4)
            return (sum(hit(z) for z in vs)+6*overall)/(len(vs)+6)
        empirical=(rate(a,1,2)+rate(b,0,2))/2
        scoring=((rate(a,1,0)+rate(b,0,1))/2)*((rate(b,0,0)+rate(a,1,1))/2)
        p[3]=.4*p[3]+.4*empirical+.2*scoring
        return p,lg
    goal_test={i: [] for i in LIMITS}
    for day,ms in sorted(days.items()):
        pending=[]
        for m,v,y in sorted(ms,key=lambda item:(item[0]["utcDate"],item[0]["id"])):
            a=m["homeTeam"]["id"]; b=m["awayTeam"]["id"]
            l=m["competition"]["id"]
            if min(len(teams[a]),len(teams[b]))>=12 and len(leagues[l])>=20:
                pp,bb=forecast(a,b,l)
                for i in LIMITS: goal_test[i].append((pp[i],bb[i],y[i]))
            pending.append((a,b,l,v,y,strength(a),strength(b)))
        for a,b,l,v,y,sa,sb in pending:
            teams[a].append((*v,1,sb)); teams[b].append((v[1],v[0],v[3],v[2],0,sa))
            leagues[l].append(y); prior.append(y)
    candidates=[]
    for m in upcoming:
        if m["status"] not in ("TIMED","SCHEDULED"): continue
        k=datetime.fromisoformat(m["utcDate"].replace("Z","+00:00"))
        if k<=now: continue
        a=m["homeTeam"]["id"]; b=m["awayTeam"]["id"]; l=m["competition"]["id"]
        if min(len(teams[a]),len(teams[b]))<12 or len(leagues[l])<20: continue
        p,lg=forecast(a,b,l)
        candidates.append((m,k,p))
    os.makedirs("state",exist_ok=True)
    save_archive(cache_path, archive)
    with open("history_coverage.json", "w", encoding="utf-8") as f:
        json.dump(coverage, f, ensure_ascii=False)
    with open("goals.json","w",encoding="utf-8") as f:
        json.dump([dict(fixture_id=m["id"],home=m["homeTeam"]["name"],away=m["awayTeam"]["name"],date=k.date().isoformat(),kickoff=k.isoformat(),p=p,sample=[min(20,len(teams[m['homeTeam']['id']])),min(20,len(teams[m['awayTeam']['id']]))]) for m,k,p in candidates],f,ensure_ascii=False)
    with open("state/goal_calibration.json","w",encoding="utf-8") as f:
        json.dump({"created":now.isoformat(),"markets":{LABELS[i]:[[round(p,6),y] for p,b,y in rs] for i,rs in goal_test.items()}},f,ensure_ascii=False)
    with open("goal_metrics.json","w",encoding="utf-8") as f: json.dump({LABELS[i]:dict(n=len(rs),model=sum((p-y)**2 for p,b,y in rs)/len(rs),baseline=sum((b-y)**2 for p,b,y in rs)/len(rs)) for i,rs in goal_test.items() if rs},f)
    path="state/journal.json"
    if os.path.exists(path):
        with open(path,encoding="utf-8") as f: journal=json.load(f)
    else: journal={}
    for r in journal.values():
        if r["result"] is not None:
            continue
        match = archive.get(int(r["id"]))
        values = completed_score(match) if match else None
        if values is None:
            continue
        fh, fa, hh, ha = values
        outcomes = (hh + ha >= 1, hh + ha >= 2, fh + fa >= 3,
                    min(fh, fa) >= 1, fh + fa - hh - ha >= 1)
        r["kickoff"] = datetime.fromisoformat(match["utcDate"].replace("Z", "+00:00")).isoformat()
        r["result"] = int(outcomes[r["market"]])
    lines=["⚽ FOOTBALL AI PRO V6 • ДЕМО","Фиксированные модели V5; пороги экспериментальные. Коэффициент 1/p — расчётный, не букмекерский.",f"Матчей с выборкой: {len(candidates)}"]
    for i in LIMITS:
        label=LABELS[i]
        picks=sorted([r for r in candidates if r[2][i]>=LIMITS[i]],key=lambda r:r[2][i],reverse=True)[:5]
        lines.append(f"\n{label} | порог {LIMITS[i]:.0%}")
        if not picks: lines.append("Нет кандидатов")
        for m,k,p in picks:
            if k<=datetime.now(timezone.utc): continue
            key=str(m["id"])+":"+str(i)
            name=m["homeTeam"]["name"]+" — "+m["awayTeam"]["name"]
            local=k.astimezone(timezone(timedelta(hours=6)))
            lines.append(f"{name} | {local:%d.%m %H:%M} | {p[i]:.1%} | 1/p: {1/p[i]:.2f}")
            journal.setdefault(key,dict(id=str(m["id"]),market=i,p=p[i],kickoff=k.isoformat(),created=now.isoformat(),result=None))
    future=sum(r["result"] is None and datetime.fromisoformat(r["kickoff"])>now for r in journal.values())
    lines.append(f"\nЖурнал V6: первый прогноз на матч/рынок. Предстоящих прогнозов: {future}")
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
