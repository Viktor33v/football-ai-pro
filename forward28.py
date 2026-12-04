"""V28 forward-only forecast audit. Never backfill outcomes for predictions not archived before kickoff."""
import hashlib,json,math
from datetime import datetime,timezone,timedelta
from handicaps import HANDICAP_LABELS
from bot import PRODUCT
from bookmaker import timestamp
from model_versions import VERSION

GOAL_MARKETS={"ТБ 0.5 1Т":lambda ht,ft:ht>=1,
              "ТБ 1.5 1Т":lambda ht,ft:ht>=2,
              "ТБ 2.5":lambda ht,ft:ft>=3,
              "Обе забьют":lambda ht,ft:None,
              "ТБ 0.5 2Т":lambda ht,ft:ft-ht>=1}

def key(row):
    identity = [row.get("fixture_id"), row.get("market"), row.get("model_version", VERSION)]
    return hashlib.sha256(json.dumps(identity, ensure_ascii=False).encode()).hexdigest()[:20]

def archive(journal,rows,now):
    """First prediction only; no editing archived probability."""
    for r in rows:
        if r.get("group")!="goals" or r.get("market") not in GOAL_MARKETS and r.get("market") not in HANDICAP_LABELS:continue
        fixture=r.get("fixture_id")
        if type(fixture) is not int or type(r.get("p")) not in (int,float) or not math.isfinite(r["p"]) or not 0<=r["p"]<=1:continue
        try:kickoff=datetime.fromisoformat(r["kickoff"])
        except (ValueError,TypeError,KeyError):continue
        if kickoff.tzinfo is None or kickoff<=now:continue
        k=key(r)
        if k not in journal:
            journal[k]=dict(fixture_id=fixture,market=r["market"],home=r["home"],away=r["away"],kickoff=r["kickoff"],p=r["p"],created=now.isoformat(),result=None,result_source=None,
                            model_version=r.get("model_version", VERSION))
    return journal

def regular_full_score(match):
    score = match.get("score") or {}
    if match.get("status") != "FINISHED" or score.get("duration") not in (None, "REGULAR"):
        return None
    full = score.get("fullTime") or {}
    values = full.get("home"), full.get("away")
    if not all(type(value) is int and value >= 0 for value in values):
        return None
    half = score.get("halfTime") or {}
    if any(type(half.get(side)) is int and not 0 <= half[side] <= value
           for side, value in zip(("home", "away"), values)):
        return None
    return values


def settlement_issue(row, fixture, now):
    kickoff = timestamp(row.get("kickoff"))
    created = timestamp(row.get("created"))
    if not (created and kickoff and created < kickoff):
        return "invalid_forecast_time"
    if kickoff > now:
        return "upcoming"
    if not isinstance(fixture, dict):
        return "fixture_absent"
    if fixture.get("status") != "FINISHED":
        return "result_not_final"
    actual = timestamp(fixture.get("utcDate"))
    if not actual or not created < actual <= now or abs(actual - kickoff) > timedelta(hours=12):
        return "kickoff_conflict"
    if not regular_full_score(fixture):
        return "missing_regular_score"
    return None


def settle(journal, results, now):
    """Use regulation full-time score for handicap, BTTS and full-time totals."""
    count = 0
    for row in journal.values():
        if row.get("result") is not None:
            continue
        fixture = results.get(str(row.get("fixture_id")))
        issue = settlement_issue(row, fixture, now)
        if issue:
            row["settlement_issue"] = issue
            continue
        home, away = regular_full_score(fixture)
        market = row["market"]
        if market in HANDICAP_LABELS:
            side, line = HANDICAP_LABELS[market]
            y = side * (home - away) + line > 0
        elif market == "Обе забьют":
            y = min(home, away) > 0
        elif market == "ТБ 2.5":
            y = home + away >= 3
        elif market in GOAL_MARKETS:
            half = (fixture["score"].get("halfTime") or {})
            hh, ha = half.get("home"), half.get("away")
            if (type(hh) is not int or type(ha) is not int
                    or not 0 <= hh <= home or not 0 <= ha <= away):
                row["settlement_issue"] = "missing_half_score"
                continue
            y = GOAL_MARKETS[market](hh + ha, home + away)
        else:
            continue
        row.update(result=int(y), result_source="football-data.org/v4", settled_at=now.isoformat(),
                   actual_kickoff=timestamp(fixture["utcDate"]).isoformat())
        row.pop("settlement_issue", None)
        count += 1
    return count


def report(journal,now,version=None):
    lines=[f"📊 {PRODUCT} • Проверка новых прогнозов (демо)","Только прогнозы, сохранённые ДО начала матча. Не ретроспективный бэктест."]
    if version:
        journal = {key: row for key, row in journal.items() if row.get("model_version") == version}
        lines.append(f"Версия прогноза: {version}")
    future = [row for row in journal.values() if (kickoff := timestamp(row.get("kickoff")))
              and kickoff > now and (created := timestamp(row.get("created"))) and created <= now]
    quotes = [quote for row in future if (quote := row.get("priced_forecast"))
              and (received := timestamp(quote.get("received_at"))) and received <= now]
    priced = len(quotes)
    qualified = sum(quote.get("qualified") is True for quote in quotes)
    lines.append(f"Будущие прогнозы: {len(future)}. С котировками: {priced}, прошли фильтры: {qualified}.")
    for days in (7,30,90):
        start=now-timedelta(days=days)
        rs=[]
        done=[]
        for row in journal.values():
            kickoff = timestamp(row.get("kickoff"))
            created = timestamp(row.get("created"))
            settled = timestamp(row.get("settled_at"))
            if not kickoff or not start <= kickoff <= now or (created and created >= kickoff):
                continue
            rs.append(row)
            if row.get("result") in (0,1) and (settled is None or settled <= now):
                done.append(row)
        lines.append(f"\nЗа {days} дней: завершено {len(done)}, ожидают {len(rs)-len(done)}")
        for market in sorted({r["market"] for r in rs}):
            m=[r for r in done if r["market"]==market]
            if not m:continue
            hits=sum(r["result"] for r in m)
            brier=sum((r["p"]-r["result"])**2 for r in m)/len(m)
            lines.append(f"{market}: {hits}/{len(m)} ({hits/len(m):.1%}), Brier {brier:.4f}")
            if len(m)>=30:
                mean_p=sum(x["p"] for x in m)/len(m)
                gap=hits/len(m)-mean_p
                lines.append(f"  Калибровка: средний прогноз {mean_p:.1%}, факт {hits/len(m):.1%}, отклонение {gap*100:+.1f} п.п.")
                for low,high in ((0.0,0.5),(0.5,0.6),(0.6,0.7),(0.7,0.8),(0.8,1.000001)):
                    bucket=[x for x in m if low<=x["p"]<high]
                    if len(bucket)<20: continue
                    observed=sum(x["result"] for x in bucket)/len(bucket)
                    expected=sum(x["p"] for x in bucket)/len(bucket)
                    lines.append(f"  {low:.0%}–{min(high,1):.0%}: {len(bucket)} прогнозов, ожидалось {expected:.1%}, произошло {observed:.1%}")
            else:
                lines.append("  Калибровка: недостаточно завершённых прогнозов (минимум 30).")
    lines.append("ROI по архивным котировкам: /roi. Неподтверждённые исходы остаются открытыми.")
    return "\n".join(lines)

def extra_market_report(journal,now):
    """CSV audit: distinguish pending by date; kickoff is not verified."""
    lines=["\n📐 Угловые и карточки • отдельный журнал",
           "Для записей только с датой CSV это НЕ независимая forward-проверка до стартового свистка."]
    timed = sum(bool(r.get("kickoff_verified_at")) for r in journal.values())
    corroborated = sum("SoccersAPI" in (r.get("result_source") or "") for r in journal.values())
    lines.append(f"С подтверждённым временем: {timed}. Исходы с данными SoccersAPI: {corroborated}.")
    for days in (7,30,90):
        start=(now-timedelta(days=days)).date()
        records=[]
        for r in journal.values():
            if r.get("group") not in ("corners","cards"):continue
            try:
                match_date=datetime.fromisoformat(r["date"]).date()
                created=datetime.fromisoformat(r["created"])
            except (KeyError,ValueError,TypeError):continue
            if created.tzinfo is None or not start<=match_date<=now.date()+timedelta(days=7):continue
            records.append((r,match_date))
        done=[r for r,d in records if type(r.get("result")) is int and r["result"] in (0,1) and d<=now.date() and d>=start]
        pending=[(r,d) for r,d in records if r.get("result") is None]
        future=sum(d>now.date() for r,d in pending)
        today=sum(d==now.date() for r,d in pending)
        overdue=sum(d<now.date() for r,d in pending)
        lines.append(f"\nЗа {days} дней: завершено {len(done)}, ожидают {len(pending)} (будущие {future}, сегодня {today}, прошлые без результата {overdue})")
        if overdue:
            lines.append("  ⚠️ Прошлые без результата: проверь CSV results, доступность лиги и совпадение названий команд.")
            reasons={"source_unavailable":"источник недоступен",
                     "fixture_not_found":"матч не найден",
                     "ambiguous_fixture":"дублирующийся матч в CSV",
                     "missing_corner_stats":"нет статистики угловых",
                     "missing_first_half_corners":"нет угловых 1Т",
                     "missing_card_stats":"нет статистики карточек",
                     "conflicting_regular_score":"счёт основного времени расходится",
                     "conflicting_stats":"источники статистики расходятся",
                     "unconfirmed_result_fixture":"итог матча или время начала не подтверждены",
                     "not_checked":"причина ещё не определена"}
            counts={}
            leagues={}
            for r,d in pending:
                if d>=now.date():continue
                issue=r.get("settlement_issue") or "not_checked"
                counts[issue]=counts.get(issue,0)+1
                league=r.get("league") or "неизвестная лига"
                leagues[league]=leagues.get(league,0)+1
            lines.append("  Причины: "+", ".join(f"{reasons.get(k,k)} — {v}" for k,v in sorted(counts.items(),key=lambda x:-x[1])))
            lines.append("  Лиги с незакрытыми записями: "+", ".join(f"{k} — {v}" for k,v in sorted(leagues.items(),key=lambda x:-x[1])[:5]))
        for market in sorted({r.get("market","") for r in done}):
            matches=[r for r in done if r.get("market")==market and type(r.get("p")) in (int,float) and math.isfinite(r["p"]) and 0<=r["p"]<=1]
            if not matches:continue
            hits=sum(r["result"] for r in matches)
            brier=sum((r["p"]-r["result"])**2 for r in matches)/len(matches)
            lines.append(f"{market}: {hits}/{len(matches)} ({hits/len(matches):.1%}), Brier {brier:.4f}")
            if len(matches)>=30:
                expected=sum(r["p"] for r in matches)/len(matches)
                actual=hits/len(matches)
                lines.append(f"  Калибровка: прогноз {expected:.1%}, факт {actual:.1%}, разница {(actual-expected)*100:+.1f} п.п.")
            else:
                lines.append("  Мало наблюдений для калибровки (минимум 30).")
    lines.append("Записи только с CSV и без связи с расписанием не имеют независимого подтверждения.")
    return "\n".join(lines)
