from collections import Counter
from functools import lru_cache
from pathlib import Path
import re
import subprocess
from math import isfinite
import os,json,unicodedata,html,time
from urllib.request import urlopen,Request
from datetime import datetime,timezone,timedelta
from snapshot import load as local_load
from corners import UNAVAILABLE_MARKETS

from runtime_io import NETWORK_ERRORS, PublishedCache, Traffic

traffic = Traffic()
published_cache = PublishedCache(traffic)
SNAPSHOT = "state/snapshot.json"


def validate_publication(data, previous, path):
    if not isinstance(data, dict):
        raise ValueError("Invalid publication")
    if path == SNAPSHOT:
        created = timestamp(data.get("created"))
        if (not created or created > datetime.now(timezone.utc)
                or not isinstance(data.get("rows"), list)
                or not isinstance(data.get("diagnostics", {}), dict)
                or not all(isinstance(row, dict) and isinstance(row.get("schedule") or {}, dict)
                           for row in data["rows"])
                or (previous and created < timestamp(previous["created"]))):
            raise ValueError("Invalid snapshot")


def published(path):
    demo = path in (DEMO_STATUS, DEMO_JOURNAL)
    ref = "btts-demo-journal" if demo else "main"
    remote_path = DEMO_JOURNAL if demo else path
    url = f"https://raw.githubusercontent.com/Viktor33v/football-ai-pro/{ref}/{remote_path}"
    return published_cache.get(url, urlopen, 120 if path == SNAPSHOT else 300,
                               lambda data, previous: validate_publication(data, previous, path))


def load(path, default):
    # Calculation jobs keep reading local state.
    if os.environ.get("TELEGRAM_CONTINUOUS") == "1" and path in (
            SNAPSHOT, "state/form.json", "state/journal.json",
            "state/extra_journal.json", "state/forward28.json", DEMO_STATUS, DEMO_JOURNAL):
        data = published(path)
        if data is not None:
            return data.get("status", default) if path == DEMO_STATUS else visible_state(path, data)
    try:
        return visible_state(path, local_load(path, default))
    except NETWORK_ERRORS + (TypeError, AttributeError, KeyError):
        return default


from btts_demo_status import DEMO_JOURNAL, DEMO_LOCK, DEMO_STATUS, status_lines
from smart import LABELS
from handicaps import HANDICAPS
from schedule import BISHKEK, BLOCKED_VERIFICATION, csv_schedule_key, league_team_key, schedule_key, team_key
from bookmaker import MIN_PUBLIC_PRICE, current_quote, quote_description, quote_matches_fixture, timestamp
from model_versions import VERSION, VERSIONS, tag_legacy
from priced_audit import minimum_profitable, report as priced_report

REMOVED_MARKETS = {"ТБ 1.5 1Т", "ТБ 0.5 2Т", "Угловые ТБ 9.5", "ЖК ТБ 4.5", "ЖК ТБ 2.5", "ЖК хозяев ТБ 1.5", "ЖК гостей ТБ 1.5"}
def visible_state(path, data):
    if path == "state/snapshot.json" and isinstance(data, dict):
        data = dict(data)
        data["rows"] = [r for r in data.get("rows", []) if r.get("market") not in REMOVED_MARKETS
                        and (not r.get("schedule") or r["schedule"].get("status") not in BLOCKED_VERIFICATION)]
        data["diagnostics"] = {k:v for k,v in data.get("diagnostics", {}).items() if k not in REMOVED_MARKETS}
    return data
from reliability26 import calibration_summary, reliability, baseline_evidence
from forward28 import report as forward_report, extra_market_report
from team_ru import display as ru_team, league_display

def telegram(method,**params):
    try:
        url="https://api.telegram.org/bot"+os.environ["TELEGRAM_BOT_TOKEN"]+"/"+method
        body = json.dumps(params).encode()
        traffic.start(body, "telegram")
        with urlopen(Request(url, data=body, headers={"Content-Type": "application/json",
                                                     "Accept-Encoding": "gzip"}), timeout=30) as r:
            out, _ = traffic.read_json(r)
        if not out.get("ok"): raise RuntimeError()
        return out["result"]
    except Exception: raise RuntimeError("Telegram API request failed") from None
def norm(s):
    return "".join(c for c in unicodedata.normalize("NFKD",s.casefold()) if not unicodedata.combining(c))
ALIASES={"бавария":"bayern","кёльн":"koln","кельн":"koln","барселона":"barcelona","реал мадрид":"real madrid","реал":"real","атлетико":"atletico","арсенал":"arsenal","челси":"chelsea","ливерпуль":"liverpool","манчестер сити":"manchester city","манчестер юнайтед":"manchester united","тоттенхэм":"tottenham","псж":"paris saint","боруссия":"borussia","дортмунд":"dortmund","ювентус":"juventus","интер":"inter","милан":"milan","наполи":"napoli","псв":"psv","аякс":"ajax","фейеноорд":"feyenoord","утрехт":"utrecht","вильярреал":"villarreal","бетис":"betis","гетафе":"getafe","валенсия":"valencia","севилья":"sevilla","лейпциг":"leipzig","байер":"leverkusen","штутгарт":"stuttgart","аугсбург":"augsburg","майнц":"mainz","эвертон":"everton","брентфорд":"brentford"}
MENU={"Прогнозы сегодня":"/today","Сегодня":"/today","Завтра":"/tomorrow","Топ-10":"/top","Голы":"/goals","Фора":"/handicap","Обе забьют":"/btts","Надёжные прогнозы":"/reliable","Угловые":"/corners","Карточки":"/cards","Статистика":"/stats","Помощь":"/help","Форма":"/form","Тактика":"/tactic","Анализ матча":"/analyze","Лучшие сегодня":"/best","Все прогнозы":"/all","Лучшие прогнозы":"/best","Состояние":"/status"}
from bot import PRODUCT

@lru_cache(maxsize=1)
def runtime_revision():
    directory = Path(__file__).resolve().parent
    if (directory / ".git").exists():
        try:
            commit = subprocess.check_output(
                ["git", "rev-parse", "HEAD"], cwd=directory,
                stderr=subprocess.DEVNULL, text=True, timeout=1,
            ).strip()
            if re.fullmatch(r"[0-9a-f]{40}", commit):
                return commit
        except (OSError, subprocess.SubprocessError):
            pass
    commit = os.environ.get("APP_GIT_COMMIT", "")
    return commit if re.fullmatch(r"[0-9a-f]{40}", commit) else None


def snapshot_version(snapshot):
    version = snapshot.get("model_version")
    return version if isinstance(version, str) and version in VERSIONS and version != "legacy" else "не указана"

GOAL_MARKETS = ("ТБ 0.5 1Т", "ТБ 2.5", "Обе забьют")
CORNER_MARKETS = ("Угловые ТБ 8.5", "Угловые 1Т ТБ 3.5")
HANDICAP_MARKETS = tuple(label for label, _, _ in HANDICAPS.values())
MARKET_ORDER = (*GOAL_MARKETS, *CORNER_MARKETS, "ЖК ТБ 3.5", *HANDICAP_MARKETS)
SECTION_MARKETS = {"/goals": GOAL_MARKETS[:2], "/corners": CORNER_MARKETS,
                   "/handicap": HANDICAP_MARKETS}


def fixture_key(row):
    kickoff = timestamp(row.get("kickoff")) or row.get("kickoff")
    code = row.get("competition")
    if type(row.get("fixture_id")) is int and code:
        return code, row["fixture_id"], kickoff
    return code, league_team_key(code, row["home"]), league_team_key(code, row["away"]), kickoff


def market_sections(rows, markets, limit):
    for market in markets:
        ranked = sorted((row for row in rows if row["market"] == market),
                        key=lambda row: row["p"], reverse=True)
        unique = {}
        for row in ranked:
            unique.setdefault(fixture_key(row), row)
        yield market, list(unique.values())[:limit]


def keyboard():
    return {"keyboard":[[{"text":x} for x in row] for row in [("Сегодня","Завтра"),("Голы","Обе забьют"),("Фора","Угловые"),("Карточки",)]],"resize_keyboard":True}
def canonical(s):
    return " ".join(norm(s).split())
def query_match(q,r):
    import re
    q=canonical(q)
    parts=[x.strip() for x in re.split(r"\s*[-‐‑‒–—−]\s*",q) if x.strip()]
    aliases={canonical(k):canonical(v) for k,v in ALIASES.items()}
    names = canonical(r["home"] + " — " + r["away"])
    translated = canonical(ru_team(r["home"]) + " — " + ru_team(r["away"]))
    return bool(parts) and all(x in translated or aliases.get(x, x) in names for x in parts)
def reconcile(rows, fixture_index=()):
    index = {}
    for row in (*rows, *fixture_index):
        if not row.get("kickoff") or (row.get("schedule") or {}).get("status") != "verified":
            continue
        key = schedule_key(row.get("competition"), row["date"], row["home"], row["away"])
        time = timestamp(row["kickoff"])
        if time:
            index.setdefault(key, {})[time, row.get("fixture_id")] = row
    result = []
    for row in rows:
        if row.get("market") in UNAVAILABLE_MARKETS:
            continue
        if not row.get("kickoff") and row.get("league"):
            key = csv_schedule_key(row)
            matches = index.get(key, {})
            if len(matches) == 1:
                source = next(iter(matches.values()))
                row = dict(row, kickoff=source["kickoff"], schedule=source["schedule"],
                           competition=source["competition"], fixture_id=source.get("fixture_id"), matched=True)
        result.append(row)
    return result


def future_kickoff(row, now):
    try:
        kickoff = datetime.fromisoformat(row["kickoff"])
    except (KeyError, TypeError, ValueError):
        return None
    if kickoff.tzinfo is not None and kickoff > now:
        return kickoff


def schedule_description(rows):
    for row in rows:
        evidence = row.get("schedule") or {}
        if evidence.get("status") == "verified":
            source = evidence.get("source", "ESPN")
            attribution = " Данные OpenLigaDB (ODbL) https://www.openligadb.de/" if "OpenLigaDB" in source else ""
            return f"Время начала подтверждено {source}.{attribution}"
    if any((row.get("schedule") or {}).get("status") == "kickoff_only" for row in rows):
        return ("Время совпало с OpenLigaDB. Статус матча не подтверждён. "
                "Данные OpenLigaDB (ODbL) https://www.openligadb.de/")
    return "Независимого подтверждения времени начала пока нет."


def team_form(q):
    data=load("state/form.json",{})
    if not data: return "База формы ещё не создана. Обнови данные."
    q,_,window=canonical(q).partition(";"); q=q.strip()
    q={canonical(k):v for k,v in ALIASES.items()}.get(q,q)
    if window.strip() not in ("","5","10","20"): return "Пример: /form Бавария; 10"
    limit=int(window.strip() or "5")
    if not q: return "Пример: /form Бавария"
    teams=[t for t in data["teams"] if q in canonical(t["name"])]
    lines=[f"⚽ {PRODUCT} • Форма команды","Источник: "+data["source"],"Данные на "+data["created"][:10]+" UTC. Только завершённые матчи лиги."]
    for t in teams[:5]:
        rs=t["matches"][-limit:]; n=len(rs)
        lines.append("\n"+t["name"]+" | "+t["league"])
        lines.append(f"Доступно {n} из {limit}: "+ " ".join("В" if r["g"]>r["c"] else "Н" if r["g"]==r["c"] else "П" for r in rs))
        for r in rs:
            lines.append(f'{r["date"]} | {r["opponent"]} | {r["g"]}:{r["c"]} ({ "дома" if r["venue"]=="home" else "в гостях"})')
        for key,label in [("g","Голы"),("c","Пропущено"),("shots","Удары"),("target","В створ"),("corners","Угловые"),("yellow","ЖК")]:
            vals=[r[key] for r in rs if r[key] is not None]
            lines.append(f"{label}: "+(f"{sum(vals)/len(vals):.1f} ({len(vals)}/{n})" if vals else "нет данных"))
    if not teams: lines.append("Команда не найдена. Попробуй латиницей.")
    if len(teams)>5: lines.append("Уточни название команды.")
    lines.append("Схемы, травмы и судьи пока недоступны. Форма не меняет вероятности модели.")
    return "\n".join(lines)
def tactic(q):
    data=load("state/tactical.json",{})
    if not data: return "База тактики ещё не создана. Обнови историю схем."
    lines=[f"⚽ {PRODUCT} • История схем",f"Матчей в базе: {data['n']}","StatsBomb Open Data https://github.com/hudl/open-data","Частоты, не прогнозы. Порядок хозяева/гости."]
    if not q:
        lines.append("Пример: /tactic 4-3-3 4-2-3-1")
        for r in sorted(data["pairs"],key=lambda r:r["n"],reverse=True)[:10]:
            lines.append(f"{'-'.join(r['home'])} — {'-'.join(r['away'])}: {r['n']} матчей")
        return "\n".join(lines)
    parts=[x.replace("-","") for x in q.split()]
    if len(parts)!=2 or any(not x.isascii() or not x.isdigit() or sum(map(int,x))!=10 for x in parts): return "Пример: /tactic 4-3-3 4-2-3-1"
    rs=[r for r in data["pairs"] if [r["home"],r["away"]]==parts]
    if not rs: return "\n".join(lines+["Нет наблюдений для этой пары."])
    r=rs[0]; n=r["n"]
    lines.append(f"{q} | n={n}")
    if n<30: lines.append("Малая выборка: менее 30 матчей.")
    for l,h in zip(data["labels"],r["hits"]):
        if l in REMOVED_MARKETS: continue
        lines.append(f"{l}: {h}/{n} ({h/n:.0%})")
    return "\n".join(lines)
def displayed_probability(row, probability=None):
    value = row["p"] if probability is None else probability
    text = f"{value:.1%}"
    if row["market"] != "Обе забьют":
        return text
    source = row.get("btts_source")
    if source == "league":
        return text + " (средняя частота лиги)"
    if source == "individual":
        return text + " (индивидуальная модель)"
    return text + " (источник оценки не указан)"


def reasons(r,snap):
    d=snap.get("diagnostics",{}).get(r["market"],{})
    out=[]
    if r["market"] in UNAVAILABLE_MARKETS:
        out.append(UNAVAILABLE_MARKETS[r["market"]])
    if r["market"] == "Обе забьют" and r.get("btts_source") == "league":
        out.append("ОЗ: используется средняя частота лиги")
    if not r["selected"]: out.append("ниже порога p")
    if min(r.get("sample") or [0])<10: out.append("выборка <10 или неизвестна")
    n = d.get("n")
    model, baseline = d.get("model"), d.get("baseline")
    if (type(n) is not int or n < 100 or
            not all(type(value) in (int, float) and 0 <= value <= 1 and isfinite(value)
                    for value in (model, baseline))):
        out.append("мало тестов или нет корректных метрик")
    elif model >= baseline:
        out.append("Brier не лучше базы")
    elif r["market"] == "Обе забьют" and baseline - model < .002:
        out.append("ОЗ: улучшение Brier менее 0.002; преимущество не подтверждено")
    return out

REJECTION_LABELS = {
    "schedule": "Расписание не подтверждено",
    "quality": "Качество модели недостаточно",
    "market": "Букмекерский рынок или коэффициент не подтверждён",
}


def rejection_reasons(row, snapshot, now, *, market=None, quality_failed=False, require_exact_quote=False):
    failures = {}
    if (row.get("schedule") or {}).get("status") != "verified":
        failures["schedule"] = ["нет независимого подтверждения времени начала"]
    details = reasons(row, snapshot)
    if quality_failed:
        details.append("калибровка или преимущество над базой не подтверждены")
    if details:
        failures["quality"] = details
    quote = current_quote(row, now, market)
    if not quote or (require_exact_quote and not quote_matches_fixture(row, quote, now, market)):
        failures["market"] = ["нет свежей котировки на точный исход"]
    else:
        price = float(quote["price"])
        p = row.get("p")
        if price < MIN_PUBLIC_PRICE:
            failures["market"] = [f"коэффициент ниже минимума {MIN_PUBLIC_PRICE:.2f}"]
        elif type(p) not in (int, float) or not isfinite(p) or not 0 < p < 1 or p * price <= 1:
            failures["market"] = ["положительное расчётное ожидание не подтверждено"]
    return failures


def strict_rejection_reasons(row, snapshot, now):
    market = row["market"]
    diagnostics = snapshot.get("diagnostics", {}).get(market, {})
    records = snapshot.get("calibration", {}).get("markets", {}).get(market)
    quality = reliability(calibration_summary(records, 0, 100), diagnostics,
                          row.get("sample"), snapshot.get("created"), now)
    return rejection_reasons(row, snapshot, now, require_exact_quote=True,
                             quality_failed=not quality["status"].startswith("🟢"))


def rejection_summary(counts):
    return [f"• {label}: {counts[key]}" for key, label in REJECTION_LABELS.items()]


def eligible(row, snapshot):
    return not rejection_reasons(row, snapshot, datetime.now(timezone.utc))


def line_description(row, market=None):
    return quote_description(row, datetime.now(BISHKEK), market)
def odds(arg):
    try:
        p,k=map(float,arg.replace(",",".").split())
        if not (0<p<=100 and 1<k<=1000): raise ValueError()
    except ValueError: return "Пример: /odds 73.5 1.50"
    p/=100
    if p == 0:
        return "Вероятность слишком мала для расчёта."
    edge=p*k-1
    threshold=1/k
    verdict=("⛔ Пропустить: расчётное ожидание не положительное" if edge<=0 else "⚪ Положительное ожидание по введённой вероятности, но преимущество не подтверждено")
    return f"ДЕМО: p={p:.1%}; коэффициент {k:.2f}\nМинимальная вероятность безубыточности: {threshold:.1%}\nБезубыточный коэффициент {1/p:.2f}; минимальный с положительным ожиданием {minimum_profitable(p):.2f}\nРасчётное ожидание {edge:+.1%}\n{verdict}\nВероятность введена вручную. Без независимой проверки калибровки это не рекомендация ставки."
def half_report():
    market = LABELS[0]
    metrics = load("state/snapshot.json", {}).get("diagnostics", {}).get(market)
    if not metrics or not metrics.get("n"):
        return f"{market}: недостаточно данных для проверки."
    return f"{market}: Brier {metrics['model']:.4f} / {metrics['baseline']:.4f}, n={metrics['n']}"

def history_summary(a):
    hist=load("state/history.json",{})
    rows=hist.get("rows",[])
    lines=["ИСТОРИЯ • только результаты OpenFootball"]
    for side in ("home","away"):
        name=canonical(a[side])
        games=[]
        for r in rows:
            h,v=canonical(r["home"]),canonical(r["away"])
            if h==name: games.append((r["date"],"home",*r["ft"]))
            elif v==name: games.append((r["date"],"away",*reversed(r["ft"])))
        games.sort()
        lines.append(ru_team(a[side]))
        for n in (5,10,20):
            ms=games[-n:]
            if ms: lines.append(f"Последние {len(ms)}/{n}: голы {sum(m[2] for m in ms)/len(ms):.2f}, пропущено {sum(m[3] for m in ms)/len(ms):.2f}")
        ms=[m for m in games if m[1]==side][-10:]
        if ms: lines.append(f"На нужном поле ({len(ms)}): голы {sum(m[2] for m in ms)/len(ms):.2f}, пропущено {sum(m[3] for m in ms)/len(ms):.2f}")
        if games: lines.append("Последняя дата архива: "+games[-1][0])
        else: lines.append("Нет точного совпадения названия.")
    matches=[r for r in rows if {canonical(r["home"]),canonical(r["away"])}=={canonical(a["home"]),canonical(a["away"])}][-10:]
    lines.append(f"Очные встречи: {len(matches)}")
    if matches:
        lines.append(f"Средний тотал: {sum(sum(r['ft']) for r in matches)/len(matches):.2f}; ТБ 2.5: {sum(sum(r['ft'])>=3 for r in matches)}/{len(matches)}")
    lines.append("Архив неполный; статистика не меняет вероятности.")
    return "\n".join(lines)

def analyze(arg):
    q,_,schemes=arg.partition(";")
    q=q.strip(); schemes=schemes.strip()
    if not q: return "Пример: /analyze Бавария - Кёльн; 4-3-3 4-2-3-1"
    snap=load("state/snapshot.json",{})
    if not snap: return "База отсутствует. Обнови данные."
    now=datetime.now(timezone.utc); local=BISHKEK
    if (now-datetime.fromisoformat(snap["created"])).total_seconds()>108000: return "Снимок старше 30 часов. Обнови базу."
    groups={}
    for r in reconcile(snap["rows"]):
        if not query_match(q,r): continue
        if not future_kickoff(r, now): continue
        key = fixture_key(r)
        groups.setdefault(key,[]).append(r)
    if not groups: return "Матч не найден среди доступных будущих встреч. Возможные причины: чемпионат не поддерживается источником, матч вне горизонта прогноза или название не распознано. /status — состояние базы."
    if len(groups)>1:
        return "Уточни матч:\n"+"\n".join(f"{ru_team(rs[0]['home'])} — {ru_team(rs[0]['away'])} | {key[2]}" for key,rs in list(groups.items())[:12])
    key,rs=next(iter(groups.items())); a=rs[0]
    stamp=datetime.fromisoformat(a["kickoff"]).astimezone(local).strftime("%d.%m %H:%M Бишкек") if a.get("kickoff") else a["date"]+" (время неизвестно)"
    lines=[f"⚽ {PRODUCT} • Подробный анализ • ДЕМО",ru_team(a["home"])+" — "+ru_team(a["away"]),stamp]
    competition = a.get("competition") or a.get("league")
    if competition:
        lines.append(league_display(competition))
    lines.extend(["Снимок: " + snap["created"], schedule_description(rs),
                  "", "ФОРМА: последние 5 матчей лиги"])
    form=load("state/form.json",{})
    for side in ("home","away"):
        teams=[t for t in form.get("teams",[]) if team_key(t["name"])==team_key(a[side])]
        leagues={r["league"] for r in rs if r.get("league")}
        if leagues: teams=[t for t in teams if t["league"] in leagues]
        lines.append(ru_team(a[side]))
        if len(teams)!=1:
            lines.append("Нет однозначных данных"); continue
        ms=teams[0]["matches"][-5:]; n=len(ms)
        lines.append(" ".join(f"{'В' if m['g']>m['c'] else 'Н' if m['g']==m['c'] else 'П'} {m['g']}:{m['c']}" for m in ms))
        for field,label in [("g","Голы"),("c","Пропущено"),("shots","Удары"),("target","В створ"),("corners","Угловые"),("yellow","ЖК")]:
            v=[m[field] for m in ms if m.get(field) is not None]
            lines.append(f"{label}: {sum(v)/len(v):.1f} ({len(v)}/{n})" if v else label+": нет данных")
    lines.append("\n"+history_summary(a))
    lines.append("\nРЫНКИ: вероятности отдельных моделей")
    by={}
    for r in rs: by.setdefault((r["group"],r["market"]),[]).append(r)
    clean=[]
    descriptions=[
        ("goals","ТБ 0.5 1Т","1+ гол до перерыва"),
        ("goals","ТБ 2.5","3+ гола за матч"),
        ("goals","Обе забьют","Каждая команда забьёт"),
        ("corners","Угловые ТБ 8.5","9+ угловых за матч"),
        ("corners","Угловые 1Т ТБ 3.5","4+ угловых до перерыва"),

        ("cards","ЖК ТБ 3.5","4+ ЖК за матч"),

        ]
    for label, side, handicap in HANDICAPS.values():
        team = "Хозяева" if side == 1 else "Гости"
        meaning = f"{team} выигрывают минимум в два гола" if handicap < 0 else f"{team} не проигрывают в два гола или больше"
        descriptions.append(("goals", label, meaning))
    lines.append("Рынок | Вероятность | Фильтр")
    for g,m,meaning in descriptions:
        rr=by.get((g,m),[])
        if len(rr)!=1:
            lines.append(f"{m} | — | —")
            lines.append("↳ "+meaning+"; "+("нет данных" if not rr else "неоднозначные данные"))
            continue
        r=rr[0]; clean.append(r)
        sample=r.get("sample")
        failures = rejection_reasons(r, snap, now)
        why = [REJECTION_LABELS[key] + " — " + ", ".join(details) for key, details in failures.items()]
        lines.append(f"{m} | {displayed_probability(r)} | "+("нет" if why else "да"))
        if g=="goals" and m=="ТБ 2.5":
            under=1-r["p"]
            lines.append(f"ТМ 2.5 | {under:.1%} | обзор (0–2 гола) | {line_description(r, 'ТМ 2.5')}")
            side="ТБ 2.5" if r["p"]>0.5 else "ТМ 2.5" if under>0.5 else "равные вероятности"
            lines.append(f"Более вероятный исход модели: {side}; не сигнал доходности.")
        lines.append(meaning)
        lines.append(line_description(r))
        if sample:
            lines.append(f"Матчей в выборке, хозяева / гости — {sample[0]} / {sample[1]}")
        if r.get("expected") is not None:
            lines.append(f"Среднее по модели — {r['expected']:.2f}")
        if why: lines.append("Причина: "+"; ".join(why))
    lines.append(f"Покрытие: {len(clean)}/{len(descriptions)}. Это полнота данных, не гарантия точности.")
    lines.append("\nФИЛЬТР ДЕМО: 10 матчей каждой команды, 100 тестовых, Brier лучше базы")
    for r in sorted([r for r in clean if eligible(r,snap)],key=lambda r:r["p"],reverse=True)[:3]:
        lines.append(f"{r['market']}: {displayed_probability(r)}")
    if not any(eligible(r,snap) for r in clean): lines.append("Нет рынков, прошедших фильтр.")
    for r in clean:
        d=snap.get("diagnostics",{}).get(r["market"],{})
        if d: lines.append(f"{r['market']}: Brier {d['model']:.4f}/{d['baseline']:.4f}; n={d['n']}")
    lines.append("\nТАКТИКА")
    lines.append("Схемы введены вручную, не подтверждены." if schemes else "Составы не подключены. Добавь после точки с запятой две схемы хозяев/гостей.")
    if schemes: lines.append(tactic(schemes))
    lines.append("Нет учёта судей, травм или букмекерских коэффициентов. Тактика и форма не изменяют p. Не экспресс.")
    return "\n".join(lines)
def status_report():
    s=load("state/snapshot.json",{}); f=load("state/form.json",{})
    revision = runtime_revision()
    identity = [f"{PRODUCT} • статус", f"Коммит приложения: {revision or 'не определён'}",
                *traffic.status_lines()]
    if not s:
        return "\n".join([*identity, "База отсутствует."])
    created = timestamp(s.get("created"))
    now = datetime.now(timezone.utc)
    if not created or created > now:
        return "\n".join([*identity, f"Версия снимка: {snapshot_version(s)}",
                          "Дата базы прогнозов некорректна."])
    age = (now-created).total_seconds()/3600
    upcoming = {fixture_key(r): r for r in reconcile(s.get("rows", [])) if future_kickoff(r, datetime.now(timezone.utc))}
    verified = sum((r.get("schedule") or {}).get("status") == "verified" for r in upcoming.values())
    lines = [*identity, f"Версия снимка: {snapshot_version(s)}",f"Снимок: {created.astimezone(BISHKEK):%d.%m.%Y %H:%M} Бишкек",f"Возраст: {age:.1f} ч",f"Рынков с метриками: {len(s.get('diagnostics',{}))}/{6+len(HANDICAPS)}",f"Команд с формой: {len(f.get('teams',[]))}","ВНИМАНИЕ: данные старше 30 часов" if age>30 else "Возраст снимка в пределах 30 часов",f"Предстоящие матчи: {len(upcoming)}. Время начала подтверждено независимыми источниками у {verified}."]
    lines.extend(f"{market} — {reason}" for market, reason in UNAVAILABLE_MARKETS.items())
    if s.get("odds_audit"):
        audit = s["odds_audit"]
        quotes = sum(audit.get("quotes_by_market", {}).values())
        lines.append(f"Котировок в последнем обновлении: {quotes}. Проверено событий: {audit.get('events_checked', 0)}.")
        if "credits_charged" in audit:
            charged = audit["credits_charged"]
            lines.append("Кредиты The Odds API за цикл: " + (str(charged) if charged is not None else "нет подтверждения") + ".")
            if "provider_remaining" in audit:
                lines.append(f"Остаток по данным поставщика: {audit['provider_remaining']} из 500.")

        odds_status = {
            "not_configured": "нет конфигурации",
            "free_tier_not_confirmed": "бесплатный тариф не подтверждён",
            "unverified_free_quota": "поставщик не подтвердил бесплатную квоту",
            "unverified_charge": "списание не подтверждено",
            "monthly_limit": "достигнут месячный лимит",
            "cycle_limit": "достигнут лимит цикла",
            "already_requested": "ключ рынка уже запрашивался в этом цикле",
            "request_limit": "запросы отключены настройкой",
            "credit_limit": "бюджет цикла равен нулю",
        }
        if audit.get("status") in odds_status:
            lines.append(f"The Odds API — {odds_status[audit['status']]}.")
        if audit.get("provider_error"):
            lines.append("The Odds API — ошибка запроса или формата ответа.")

        coverage = audit.get("market_coverage") or {}
        if coverage:
            lines.append("Рынки • запрошено / точных / от 1.20")
            for market, counts in coverage.items():
                if counts.get("unsupported_market"):
                    lines.append(f"• {market} — нет подтверждённого типа линии")
                elif counts.get("rows"):
                    lines.append(f"• {market} — {counts.get('requested', 0)} / "
                                 f"{counts.get('exact', 0)} / {counts.get('at_least_min_price', 0)}"
                                 f" · расписание не подтверждено у "
                                 f"{counts.get('schedule_unverified', 0) + counts.get('schedule_ambiguous', 0)}"
                                 f" · отсеяно моделью {counts.get('model_filtered', 0)}"
                                 f" · без запроса {counts.get('not_requested', 0)}"
                                 f" · из снимка {counts.get('reused', 0)}")
        rejection_counts = audit.get("rejections") or {}
        labels = {"bookmaker_missing": "нет выбранного букмекера", "market_missing": "нет рынка",
                  "wrong_side": "другая сторона", "wrong_line": "другая линия",
                  "invalid_price": "некорректный коэффициент", "conflicting_prices": "расхождение цен",
                  "missing_market_timestamp": "нет времени обновления рынка",
                  "market_timestamp_in_future": "время обновления из будущего",
                  "stale_market_timestamp": "котировка устарела", "outcomes_missing": "нет исходов",
                  "missing_team": "нет команды", "unsupported_market": "рынок не поддерживается",
                  "discovery_no_unique_match": "нет однозначного матча в API",
                  "discovery_invalid_kickoff": "некорректное время начала",
                  "discovery_ambiguous_event": "неоднозначное событие",
                  "discovery_kickoff_mismatch": "расхождение времени начала",
                  "discovery_teams_not_found": "пара команд не найдена",
                  "discovery_invalid_event_identity": "неверный ID или лига",
                  "discovery_duplicate_event_id": "дубликат ID события",
                  "below_min_price": f"коэффициент ниже {MIN_PUBLIC_PRICE:.2f}",
                  "event_missing": "матч отсутствует в ответе", "event_ambiguous": "дубликат матча",
                  "event_identity_mismatch": "матч не совпал", "kickoff_started": "матч уже начался",
                  "received_after_kickoff": "ответ пришёл после начала"}
        if rejection_counts:
            top = sorted(rejection_counts.items(), key=lambda item: (-item[1], item[0]))[:4]
            lines.append("Причины отклонения котировок: " + ", ".join(
                f"{labels.get(key, key)} — {count}" for key, count in top
            ) + ".")
    if s.get("handicap_settlement"):
        labels = {"upcoming":"будущие", "fixture_absent":"нет матча в архиве", "result_not_final":"матч не завершён",
                  "kickoff_conflict":"расхождение времени", "missing_regular_score":"нет счёта основного времени",
                  "invalid_forecast_time":"некорректное время прогноза"}
        lines.append("Открытые записи форы: " + ", ".join(
            f"{labels.get(key, key)} {count}" for key, count in sorted(s["handicap_settlement"].items())
        ))
    return "\n".join(lines)
def h2h_local(q):
    if not q.strip(): return "Пример: /h2h Бавария - Кёльн"
    f=load("state/form.json",{}); found={}
    for t in f.get("teams",[]):
        for m in t["matches"]:
            if m["venue"]!="home": continue
            r=dict(home=t["name"],away=m["opponent"])
            if query_match(q,r): found[(t["league"],m["date"],r["home"],r["away"])]=m
    lines=["Очные встречи: только доступная история лиги (до 20 игр каждой команды)."]
    for k,m in sorted(found.items(),key=lambda x:x[0][1],reverse=True)[:5]:
        lines.append(f"{k[1]} | {k[2]} — {k[3]} | {m['g']}:{m['c']}")
    if not found: lines.append("Нет встреч в доступной истории; это не означает, что их не было.")
    return "\n".join(lines)

def h2h(q):
    import re
    parts=[canonical(x) for x in re.split(r"\s*[-–—]\s*",q) if x.strip()]
    if len(parts)!=2: return "Пример: /h2h Бавария - Кёльн"
    aliases={canonical(k):canonical(v) for k,v in ALIASES.items()}
    a,b=[aliases.get(x,x) for x in parts]
    if a==b: return "Укажи две разные команды."
    hist=load("state/history.json",{})
    if not hist.get("rows"): return h2h_local(q)
    found=[]
    for r in hist["rows"]:
        h,v=canonical(r["home"]),canonical(r["away"])
        if (a in h and b in v) or (b in h and a in v): found.append(r)
    lines=[f"{PRODUCT} • Очные встречи OpenFootball (неполное покрытие)"]
    for r in sorted(found,key=lambda x:x["date"],reverse=True)[:10]:
        lines.append("{} | {} — {} | {}:{}".format(r["date"],r["home"],r["away"],*r["ft"]))
    lines.append("Найдено: "+str(len(found))+". История не меняет прогнозы.")
    return "\n".join(lines)

# Archive replay verified the fallback for these immutable journal entries.
CL_DIXON_BASELINE_RECORDS = {
    575415: "2026-12-03T20:33:53.557606+00:00",
    575420: "2026-12-03T20:33:53.558247+00:00",
    575322: "2026-12-04T03:11:17.804418+00:00",
    575295: "2026-12-04T03:11:17.805369+00:00",
}


def frozen_btts_display(row, research, failures, now, local):
    fixture = row.get("fixture_id")
    demo = research.get(str(fixture))
    if type(fixture) is not int or not isinstance(demo, dict):
        return None
    kickoff, recorded = timestamp(row.get("kickoff")), timestamp(demo.get("created"))
    code = row.get("competition")
    if (demo.get("model_lock") != DEMO_LOCK or demo.get("fixture_id") != fixture
            or demo.get("competition") != code or demo.get("market") != "Обе забьют"
            or demo.get("result") is not None or not recorded or not kickoff
            or not recorded <= now < kickoff or kickoff != timestamp(demo.get("kickoff"))):
        return None
    for side in ("home", "away"):
        name = league_team_key(code, row.get(side), False)
        if not name or name != league_team_key(code, demo.get(side), False):
            return None
    probabilities = demo.get("predictions")
    prior = demo.get("baseline")
    if not isinstance(probabilities, dict) or type(prior) not in (int, float) or not 0 <= prior <= 1:
        return None
    models = (("dixon_coles", "Dixon–Coles"), ("gamma", "Gamma–Poisson"))
    values = [f"{label} {p:.1%}" for key, label in models if type(p := probabilities.get(key)) in (int, float)
              and 0 <= p <= 1]
    if not values:
        return None
    if values[0].startswith("Dixon"):
        fallback = (code == "CL" and CL_DIXON_BASELINE_RECORDS.get(fixture) == demo["created"])
        values[0] += (" (подставлена база турнира: мало матчей команд)"
                      if fallback else " (режим расчёта не записан)")
    stamp = kickoff.astimezone(local).strftime("%d.%m %H:%M")
    reasons = ["преимущество исследовательской модели не подтверждено"]
    reasons.extend(REJECTION_LABELS[key].lower() for key in failures)
    quote = current_quote(row, now)
    price_status = "Котировка подтверждена." if quote else "Точная свежая котировка не подтверждена."
    return kickoff, [
        f"{stamp} Бишкек | {ru_team(row['home'])} — {ru_team(row['away'])}",
        f"ДЕМО — исследовательские оценки: {' · '.join(values)}",
        f"Замороженная база исследования (частота лиги на момент записи): {prior:.1%}",
        f"{schedule_description([row])} {price_status}",
        "Строгий отбор: " + ". ".join(reasons) + ".",
    ]


def btts_sections(ranked, snapshot, now, local, page=1):
    """Show league rates once and reserve confirmed picks for validated individual rows."""
    diag = snapshot.get("diagnostics", {}).get("Обе забьют", {})
    model, baseline = diag.get("model"), diag.get("baseline")
    legacy_league = (snapshot.get("model_version") == "V32" and type(diag.get("n")) is int
                     and diag["n"] > 0 and type(model) in (int, float) and 0 <= model <= 1
                     and model == baseline)
    confirmed, research = [], []
    journal = load(DEMO_JOURNAL, {})
    records = journal.get("rows", journal) if isinstance(journal, dict) else {}
    records = records if isinstance(records, dict) else {}
    demo_rows = []
    rates = Counter()
    rejected = Counter()
    summary = calibration_summary(snapshot.get("calibration", {}).get("markets", {}).get("Обе забьют"),
                                  0, 100)
    evidence = baseline_evidence(diag)
    for p, row in ranked:
        source = row.get("btts_source")
        quality = reliability(summary, diag, row.get("sample"), snapshot.get("created"), now)
        failures = rejection_reasons(
            row, snapshot, now, quality_failed=source != "individual"
            or not quality["status"].startswith("🟢") or not evidence["status"].startswith("🟢"))
        rejected.update(failures.keys())
        display = frozen_btts_display(row, records, failures, now, local)
        if display:
            demo_rows.append(display)
        if source == "league" or (source is None and legacy_league):
            league = row.get("competition") or "лига не указана"
            rates[league, p] += 1
            continue
        stamp = datetime.fromisoformat(row["kickoff"]).astimezone(local).strftime("%d.%m %H:%M")
        teams = f"{ru_team(row['home'])} — {ru_team(row['away'])}"
        if not failures:
            confirmed.append(f"{stamp} | {teams} | {p:.1%}")
        else:
            reason = ", ".join(REJECTION_LABELS[key] for key in failures)
            provenance = "индивидуальная оценка" if source == "individual" else "источник оценки не указан"
            research.append(f"{stamp} | {teams} | {p:.1%} ({provenance}) | {reason}")
    lines = ["Подтверждённые индивидуальные прогнозы"]
    lines.extend(confirmed[:5] or ["Нет прогнозов, прошедших строгий отбор."])
    if rejected:
        lines.extend(rejection_summary(rejected))
    lines.append(f"Средняя частота лиги по текущему снимку ({snapshot_version(snapshot)})")
    lines.extend(f"{league_display(league)}: {p:.1%} • матчей с этой оценкой: {n}"
                 for (league, p), n in sorted(rates.items()))
    if not rates:
        lines.append("Нет данных.")
    lines.append("Исследовательские оценки • ДЕМО")
    lines.append("Преимущество не подтверждено. Не рекомендация для ставок.")
    if not demo_rows:
        lines.extend(research[:5] or ["Зафиксированных предматчевых оценок пока нет."])
        return lines
    page_size = 6
    start = (page - 1) * page_size
    if start >= len(demo_rows):
        return lines + ["На этой странице нет матчей. /btts — первая страница."]
    ordered = sorted(demo_rows, key=lambda item: item[0])
    for _, detail in ordered[start:start + page_size]:
        lines.extend(["", *detail])
    last = min(start + page_size, len(demo_rows))
    lines.append(f"Матчи {start + 1}–{last} из {len(demo_rows)}.")
    if last < len(demo_rows):
        lines.append(f"Дальше: /btts {page + 1}")
    return lines


def filter_predictions(arg, days=1, compact=False, page=1):
    import re,math
    from corners import MARKETS as CORNER_MARKETS
    from cards import MARKETS as CARD_MARKETS
    aliases={"оз":"Обе забьют","btts":"Обе забьют","обе забьют":"Обе забьют",
             "тм 2.5":"ТМ 2.5","тм 2,5":"ТМ 2.5"}
    markets=[m for m in LABELS+[m[0] for m in CORNER_MARKETS+CARD_MARKETS] if m not in REMOVED_MARKETS]
    for name in markets:
        aliases[name.casefold()]=name
        aliases[name.casefold().replace(".",",")]=name
    usage=("Примеры:\n/filter обе забьют 60-80\n/filter тб 2.5 до 70\n"
           "/filter тб 0.5 1т от 60\n/filter тм 2.5 60-80\n"
           "По умолчанию: сегодня (Бишкек), все прогнозы, по убыванию вероятности.")
    arg=" ".join(arg.casefold().replace("–","-").replace("—","-").split())
    m=re.fullmatch(r"(.+?)\s+(?:(от|до)\s+)?(\d{1,3})(?:\s*-\s*(\d{1,3}))?\s*%?",arg)
    if not m: return usage
    market=aliases.get(m.group(1))
    if not market: return "Рынок не распознан.\n"+usage
    if market in UNAVAILABLE_MARKETS:
        return f"{market} — {UNAVAILABLE_MARKETS[market]}"
    a=int(m.group(3)); b=int(m.group(4)) if m.group(4) else None
    if a>100 or (b is not None and (b>100 or a>b or m.group(2))):
        return "Неверный диапазон: укажи от 0 до 100, например 60-80."
    lo,hi=(a,b) if b is not None else ((0,a) if m.group(2)=="до" else (a,100))
    snap=load("state/snapshot.json",{})
    if not snap: return "База прогнозов отсутствует."
    now=datetime.now(timezone.utc); local=BISHKEK
    try:
        created=datetime.fromisoformat(snap["created"])
        if created.tzinfo is None or (now-created).total_seconds()>108000:
            return "База старше 30 часов. Обнови прогнозы."
    except (ValueError,TypeError,KeyError):
        return "Дата базы некорректна."
    today=now.astimezone(local).date()
    if not isinstance(days,int) or not 1<=days<=7: return "Неверный период."
    found={}
    for r in reconcile(snap.get("rows",[])):
        if not r.get("kickoff"): continue
        try: k=datetime.fromisoformat(r["kickoff"])
        except (ValueError,TypeError): continue
        if k.tzinfo is None or k<=now or not today<=k.astimezone(local).date()<today+timedelta(days=days): continue
        if market=="ТМ 2.5":
            if r.get("group")!="goals" or r.get("market")!="ТБ 2.5": continue
            p=1-r.get("p",float("nan"))
        else:
            if r.get("market")!=market: continue
            p=r.get("p")
        if not isinstance(p,(int,float)) or not math.isfinite(p) or not 0<=p<=1: continue
        if not lo<=p*100<=hi: continue
        key=(canonical(r["home"]),canonical(r["away"]),k.isoformat(),market)
        if key not in found or p>found[key][0]: found[key]=(p,r)
    ranked=sorted(found.values(),key=lambda t:t[0],reverse=True)
    period="сегодня" if days==1 else "ближайшие 7 дней"
    if market == "Обе забьют" and compact:
        return "\n".join([f"🔎 {PRODUCT} • {market} | {lo}–{hi}% | {period}, Бишкек",
                          *btts_sections(ranked, snap, now, local, page)])
    lines=[f"🔎 {market} | {lo}–{hi}% | {period}, Бишкек",
           "Все прогнозы; сортировка по вероятности.",
           "Статус сверки указан для каждого матча."]
    if market=="ТМ 2.5":
        lines.append("ТМ 2.5 = 1 − P(ТБ 2.5). Отдельного теста ТМ нет.")
    calibration=snap.get("calibration",{}).get("markets",{}).get("ТБ 2.5" if market=="ТМ 2.5" else market)
    if market=="ТМ 2.5" and calibration is not None:
        calibration=[[1-p,1-y] for p,y in calibration]
    summary=calibration_summary(calibration,lo,hi)
    if summary["sufficient"]:
        lines.append(f"📊 Исторически в диапазоне {lo}–{hi}%: {summary['wins']}/{summary['n']} ({summary['observed']:.1%}) событий; средний прогноз {summary['mean']:.1%}; разница {100*summary['gap']:+.1f} п.п.")
        lines.append(f"95% интервал частоты (Уилсон): {summary['low']:.1%}–{summary['high']:.1%}.")
        lines.append("Это общая историческая частота диапазона, не точность отдельного матча.")
    else:
        lines.append(f"📊 Для диапазона {lo}–{hi}% недостаточно исторических записей: {summary['n']} (минимум 30).")
    history=snap.get("history_comparison",{})
    if history.get("markets") and market in history["markets"]:
        h=history["markets"][market]
        lines.append(f"📚 Изменение базы тестов: {h['previous']} → {h['current']} ({h['current']-h['previous']:+d}). Причина изменения автоматически не установлена.")
    if compact:
        lines.append("Краткий обзор: топ-10. 🟡 Не рекомендация для ставки.")
    for p,r in ranked[:10 if compact else 20]:
        sample=r.get("sample") or []
        d=snap.get("diagnostics",{}).get(r["market"],{})
        n=d.get("n",0)
        reasons_list=reasons(r,snap)
        if market=="ТМ 2.5":
            status="⚪ Недостаточно данных"
            why="нет отдельной исторической проверки ТМ 2.5"
        elif not sample or min(sample)<10 or n<100 or not all(isinstance(d.get(k),(int,float)) and math.isfinite(d[k]) for k in ("model","baseline")):
            status="⚪ Недостаточно данных"
            why="выборка команд <10 или тестов <100, либо нет метрик"
        elif reasons_list:
            status="🟡 Не прошёл фильтр"
            why="; ".join(reasons_list)
        else:
            status="✓ Базовые условия выполнены"
            why="это предварительный отбор, не подтверждение надёжности"
        quality=reliability(summary,d,r.get("sample"),snap.get("created"),now) if market!="ТМ 2.5" else {"score":None,"status":"⚪ Недостаточно данных","reason":"отдельная оценка ТМ не валидирована"}
        quality_text=(f"{quality['score']}/100" if quality['score'] is not None else "н/д")
        evidence=baseline_evidence(d) if market!="ТМ 2.5" else {"status":"⚪ Нет отдельного теста","delta":None}
        failures = rejection_reasons(
            r, snap, now, market=market,
            quality_failed=not quality["status"].startswith("🟢") or not evidence["status"].startswith("🟢"),
        )
        if failures:
            decision = "⛔ Пропустить. " + ". ".join(REJECTION_LABELS[key] for key in failures)
        else:
            decision = "🔎 Кандидат для наблюдения; прибыльность не доказана"
        stamp=datetime.fromisoformat(r["kickoff"]).astimezone(local).strftime("%d.%m %H:%M")
        if compact:
            lines.append(f"{stamp} | {ru_team(r['home'])} — {ru_team(r['away'])} | {displayed_probability(r, p)} | {decision} | {schedule_description([r])} | {line_description(r, market)}")
            continue
        lines.append(f"\n{stamp} | {ru_team(r['home'])} — {ru_team(r['away'])}\n"
                     f"{market}: {displayed_probability(r, p)}\n{schedule_description([r])}\n{line_description(r, market)}\nПредварительный отбор: {status}\nПричина: {why}\n"
                     f"Индекс качества: {quality_text} | {quality['status']}\nРешение: {decision}\nОснование: {quality['reason']}\nПреимущество над базой: {evidence['status']}\nИсторических тестов: {n if market!='ТМ 2.5' and n else 'нет отдельного теста'}"
                     + (f" | Brier модель/база: {d['model']:.4f}/{d['baseline']:.4f}"
                        if market!="ТМ 2.5" and isinstance(d.get("model"),(int,float)) and isinstance(d.get("baseline"),(int,float)) else ""))
    if not ranked: lines.append("На сегодня подходящих матчей нет. Попробуй другой диапазон." if days==1 else "На ближайшие 7 дней нет предстоящих матчей с известным временем в базе.")
    limit=10 if compact else 20
    if len(ranked)>limit: lines.append(f"Показано {limit} из {len(ranked)}. Подробности: /filter обе забьют 0-100" if compact else f"Показано 20 из {len(ranked)}.")
    lines.append("Порог улучшения Brier 0.002 — эвристический, не проверка статистической значимости.")
    lines.append("Индекс — эвристика качества данных и калибровки, не вероятность выигрыша. 95% интервал описывает частоту, не отдельный матч.")
    lines.append("Brier — историческая ошибка вероятностей, не процент выигрышей и не ROI.")
    return "\n".join(lines)


def all_predictions(arg):
    snap=load("state/snapshot.json",{})
    if not snap: return "Нет базы прогнозов. Запусти обновление."
    now=datetime.now(timezone.utc); local=BISHKEK
    if (now-datetime.fromisoformat(snap["created"])).total_seconds()>108000:
        return "Снимок старше 30 часов. Обнови базу."
    rows=[]
    for r in reconcile(snap["rows"]):
        kickoff = future_kickoff(r, now)
        if kickoff is None or kickoff > now + timedelta(days=7): continue
        if arg.strip() and not query_match(arg,r): continue
        rows.append(r)
    groups={}
    for r in rows:
        key = fixture_key(r)
        groups.setdefault(key,[]).append(r)
    if not groups:
        return "Нет будущих матчей в базе для этого запроса. Пример: /all Бавария - Кёльн"
    lines=[f"⚽ {PRODUCT} • Все прогнозы • обзор, БЕЗ фильтра качества","Снимок: "+snap["created"],"⚠️ Низкие вероятности и непрошедшие тесты НЕ рекомендации.","Статус сверки расписания указан у каждого матча."]
    for key,rs in sorted(groups.items(),key=lambda item:item[0][2])[:(1 if arg.strip() else 3)]:
        a=rs[0]; stamp=datetime.fromisoformat(a["kickoff"]).astimezone(local).strftime("%d.%m %H:%M Бишкек") if a.get("kickoff") else a["date"]+" (время не проверено)"
        lines.append("\n"+ru_team(a["home"])+" — "+ru_team(a["away"])+" | "+stamp)
        lines.append(schedule_description(rs))
        markets={}
        for r in rs:
            if r["market"] not in markets or r["p"]>markets[r["market"]]["p"]: markets[r["market"]]=r
        for r in sorted(markets.values(),key=lambda r:(("ТБ 0.5 1Т","ТБ 1.5 1Т","ТБ 2.5","Обе забьют","ТБ 0.5 2Т").index(r["market"]) if r["market"] in ("ТБ 0.5 1Т","ТБ 1.5 1Т","ТБ 2.5","Обе забьют","ТБ 0.5 2Т") else 20,r["market"])):
            status="фильтр пройден" if eligible(r,snap) else "не прошёл фильтр"
            lines.append(f"{r['market']}: {displayed_probability(r)} ({status}) | {line_description(r)}")
            if r["group"]=="goals" and r["market"]=="ТБ 2.5":
                lines.append(f"ТМ 2.5: {1-r['p']:.1%} (дополнение, не тестировалось отдельно) | {line_description(r, 'ТМ 2.5')}")
        lines.append(f"Рынков в базе: {len(markets)}/{6+len(HANDICAPS)}")
    if len(groups)>(1 if arg.strip() else 3): lines.append("Другие матчи: /all НАЗВАНИЕ КОМАНДЫ")
    return "\n".join(lines)

def reliable_predictions():
    """Show strict picks and clearly separated research-only candidates."""
    import math
    snap=load("state/snapshot.json",{})
    if not snap: return "Нет базы прогнозов."
    now=datetime.now(timezone.utc)
    local=BISHKEK
    try:
        created=datetime.fromisoformat(snap["created"])
        if created.tzinfo is None or created>now or (now-created).total_seconds()>108000:
            return "База прогнозов устарела. Обнови данные."
    except (ValueError,TypeError,KeyError):
        return "Не удалось проверить дату базы."
    strict=[]
    watch=[]
    rejected=Counter()
    seen=set()
    for r in reconcile(snap.get("rows",[])):
        try:
            k=datetime.fromisoformat(r["kickoff"])
            p=r["p"]
            if k.tzinfo is None or not now<k<=now+timedelta(days=7): continue
            if type(p) not in (float,int) or not math.isfinite(p) or not 0<p<1: continue
            key=(canonical(r["home"]),canonical(r["away"]),r["market"],k.isoformat())
            if key in seen: continue
            seen.add(key)
        except (ValueError,TypeError,KeyError): continue
        d=snap.get("diagnostics",{}).get(r["market"],{})
        q=reliability(calibration_summary(snap.get("calibration",{}).get("markets",{}).get(r["market"]),0,100),d,r.get("sample"),snap.get("created"),now)
        e=baseline_evidence(d)
        failures = rejection_reasons(r, snap, now,
                                     quality_failed=not q["status"].startswith("🟢") or not e["status"].startswith("🟢"))
        if not failures:
            strict.append(r)
        else:
            rejected.update(failures.keys())
            if r.get("selected") and min(r.get("sample") or [0])>=10 and baseline_evidence(d)["delta"] is not None and baseline_evidence(d)["delta"] > 0:
                watch.append(r)
    lines=[f"🛡 {PRODUCT} • Надёжные прогнозы • 7 дней, Бишкек",
           "🟢 Строгий отбор: только при подтверждённом качестве модели.",
           "Без коэффициентов доходность неизвестна."]
    for r in sorted(strict,key=lambda x:x["p"],reverse=True)[:10]:
        k=datetime.fromisoformat(r["kickoff"]).astimezone(local).strftime("%d.%m %H:%M")
        lines.append(f"🟢 {k} | {ru_team(r['home'])} — {ru_team(r['away'])} | {r['market']} {displayed_probability(r)} | {schedule_description([r])} | {line_description(r)}")
    if not strict: lines.append("🟢 Сейчас нет прогнозов, прошедших строгий отбор.")
    lines.append("\n🔎 Перспективные • исследовательский список, НЕ ставки:")
    used=set()
    for r in sorted(watch,key=lambda x:x["p"],reverse=True):
        fixture=(canonical(r["home"]),canonical(r["away"]),r["kickoff"])
        if fixture in used: continue
        used.add(fixture)
        k=datetime.fromisoformat(r["kickoff"]).astimezone(local).strftime("%d.%m %H:%M")
        lines.append(f"🟡 {k} | {ru_team(r['home'])} — {ru_team(r['away'])} | {r['market']} {displayed_probability(r)} | {schedule_description([r])} | {line_description(r)}")
        if len(used)>=5: break
    if not used: lines.append("Нет даже предварительных кандидатов с достаточной выборкой.")
    if rejected:
        lines.append("\nПочему строгий список пуст или ограничен (число отклонённых прогнозов по причинам):")
        lines.extend(rejection_summary(rejected))
    lines.append("🟡 Не означает надёжную ставку. Проверь матч и коэффициенты; гарантии нет.")
    return "\n".join(lines)


def today_quality():
    """Today's fixtures: strict picks first, research-only candidates separately."""
    import math
    snap=load("state/snapshot.json",{})
    if not snap: return "Нет базы прогнозов."
    now=datetime.now(timezone.utc)
    local=BISHKEK
    try:
        created=datetime.fromisoformat(snap["created"])
        if created.tzinfo is None or not 0<=(now-created).total_seconds()<=108000:
            return "База прогнозов устарела. Обнови данные."
    except (ValueError,TypeError,KeyError):
        return "Некорректная дата базы прогнозов."
    snapshot_age_hours=(now-created).total_seconds()/3600
    target=now.astimezone(local).date()
    candidates=[]
    rejected = Counter()
    for r in reconcile(snap.get("rows",[])):
        try:
            k=datetime.fromisoformat(r["kickoff"])
            p=r["p"]
            if k.tzinfo is None or k<=now or not math.isfinite(p) or not 0<p<1: continue
            if k>now+timedelta(hours=24) and k.astimezone(local).date()!=target: continue
        except (KeyError,TypeError,ValueError): continue
        failures = strict_rejection_reasons(r, snap, now)
        rejected.update(failures.keys())
        if not failures:
            candidates.append((r,k))
    today=[x for x in candidates if x[1].astimezone(local).date()==target]
    fallback=not today
    pool=([x for x in candidates if now<x[1]<=now+timedelta(hours=24)] if fallback else today)
    strict=[r for r,k in pool]
    lines=[f"⚽ {PRODUCT} • Прогнозы сегодня • Бишкек • "+target.strftime("%d.%m.%Y"),
           "Только будущие матчи с известным временем.",
           f"Снимок данных: {created.astimezone(local).strftime('%d.%m %H:%M')} Бишкек ({snapshot_age_hours:.1f} ч назад)."]
    if snapshot_age_hours>6:
        lines.append("⚠️ Снимок старше 6 часов: проверь обновление данных перед анализом.")
    if fallback:
        lines.append("Сегодня подходящих прогнозов нет. Проверяю ближайшие 24 часа от текущего момента (включая часть завтрашнего дня).")
    lines.append("🟢 Строгий отбор по историческим метрикам")
    def append_rows(rows, mark, limit):
        fixtures = set()
        count = 0
        for market, ranked in market_sections(rows, MARKET_ORDER, limit):
            # Reserve places for the main markets before considering handicaps.
            for r in ranked:
                key = fixture_key(r)
                if key in fixtures:
                    continue
                fixtures.add(key)
                k = datetime.fromisoformat(r["kickoff"]).astimezone(local).strftime("%d.%m %H:%M")
                lines.append(f"{mark} {k} | {ru_team(r['home'])} — {ru_team(r['away'])} | {market}: {displayed_probability(r)} | {schedule_description([r])} | {line_description(r)}")
                count += 1
                break
            if count >= limit:
                break
        return count
    if not append_rows(strict,"🟢",8): lines.append("Нет прогнозов, прошедших строгий отбор.")
    lines.append("Исследовательские оценки доступны отдельно в командах рынков.")
    if fallback and not pool: lines.append("На ближайшие 24 часа подходящих прогнозов также нет.")
    if rejected:
        lines.append("Причины отклонения в проверенном периоде")
        lines.extend(rejection_summary(rejected))
    lines.append("Вероятность — оценка модели, не гарантия. Без коэффициентов доходность неизвестна.")
    return "\n".join(lines)

def best_today():
    snap=load("state/snapshot.json",{})
    if not snap: return "Нет снимка. Обнови данные."
    now=datetime.now(timezone.utc); local=BISHKEK
    if (now-datetime.fromisoformat(snap["created"])).total_seconds()>108000: return "Снимок старше 30 часов. Обнови базу."
    rows=[]
    for r in reconcile(snap["rows"]):
        if not r.get("kickoff"): continue
        k=datetime.fromisoformat(r["kickoff"])
        if k>now and k.astimezone(local).date()==now.astimezone(local).date() and not strict_rejection_reasons(r,snap,now): rows.append(r)
    lines=[f"{PRODUCT} • кандидаты сегодня (Бишкек) • ДЕМО","Снимок: "+snap["created"]]
    for r in sorted(rows,key=lambda x:x["p"],reverse=True)[:10]:
        lines.append(f"{ru_team(r['home'])} — {ru_team(r['away'])} | {r['market']} {displayed_probability(r)} | {schedule_description([r])} | {line_description(r)}")
    if not rows: lines.append("Нет кандидатов с известным временем, прошедших фильтр.")
    lines.append("Ранжирование по вероятности.")
    return "\n".join(lines)

def shortlist_candidates(snapshot, now):
    selected = {}
    rejected = Counter()
    markets = {}
    for row in reconcile(snapshot["rows"]):
        kickoff = future_kickoff(row, now)
        if not kickoff or kickoff > now + timedelta(days=7):
            continue
        market = row["market"]
        counts = markets.setdefault(market, Counter())
        counts["reviewed"] += 1
        failures = strict_rejection_reasons(row, snapshot, now)
        if failures:
            rejected.update(failures.keys())
            counts.update(failures.keys())
            if failures.keys() == {"market"}:
                counts["market_only"] += 1
            continue
        key = (market, canonical(row["home"]), canonical(row["away"]), kickoff)
        if key not in selected:
            counts["eligible"] += 1
        if key not in selected or row["p"] > selected[key]["p"]:
            selected[key] = row
    return selected, rejected, markets


def shortlist():
    snap=load("state/snapshot.json",{})
    if not snap: return "Нет снимка."
    now=datetime.now(timezone.utc)
    local=BISHKEK
    if (now-datetime.fromisoformat(snap["created"])).total_seconds()>108000:
        return "Снимок устарел; кандидаты скрыты."
    selected, rejected, _ = shortlist_candidates(snap, now)
    lines=[f"⚽ {PRODUCT} • Кандидаты на 7 дней • ДЕМО","Статус сверки расписания указан у каждого матча."]
    used = set()
    chosen = []
    for market, rows in market_sections(selected.values(), MARKET_ORDER, 10):
        limit = 1 if market in HANDICAP_MARKETS else 2
        added = 0
        for r in rows:
            key = fixture_key(r)
            if key in used:
                continue
            used.add(key)
            chosen.append(r)
            added += 1
            stamp = datetime.fromisoformat(r["kickoff"]).astimezone(local).strftime("%d.%m %H:%M")
            lines.append(f"{stamp} | {ru_team(r['home'])} — {ru_team(r['away'])} | {market}: {displayed_probability(r)} | {schedule_description([r])} | {line_description(r)}")
            if added >= limit:
                break
    if not chosen: lines.append("Нет кандидатов, прошедших строгий отбор.")
    if rejected:
        lines.append("Причины отклонения")
        lines.extend(rejection_summary(rejected))
    lines.append("Время Бишкек. Один прогноз на матч. До двух прогнозов на основной рынок и до одного на каждый вариант форы.")
    return "\n".join(lines)


def performance():
    now=datetime.now(timezone.utc)
    rows=list(load("state/extra_journal.json",{}).values())
    for r in load("state/journal.json",{}).values():
        rows.append(dict(market=LABELS[r["market"]],date=r["kickoff"][:10],result=r["result"]))
    markets=list(dict.fromkeys(label for label in LABELS+[r["market"] for r in load("state/snapshot.json",{}).get("rows",[])] if label not in REMOVED_MARKETS))
    lines=[f"{PRODUCT} • Статистика демопрогнозов","Все сохранённые прогнозы, не только shortlist."]
    for days in (7,30,90):
        start=(now.date()-timedelta(days=days-1)).isoformat()
        lines.append(f"За {days} дней (UTC):")
        for market in markets:
            rs=[r for r in rows if r["market"]==market and start<=r["date"]<=now.date().isoformat()]
            done=[r for r in rs if r["result"] in (0,1)]
            wins=sum(r["result"] for r in done)
            rate=f"{wins/len(done):.1%}" if done else "нет результатов"
            lines.append(f"{market}: В {wins} / П {len(done)-wins}; {rate}; ждут {len(rs)-len(done)}")
    lines.append(f"Будущие прогнозы: {sum(r['date']>now.date().isoformat() and r['result'] is None for r in rows)}")
    lines.append("ROI не рассчитан: отсутствуют зафиксированные букмекерские коэффициенты. Источники результатов независимо не проверены.")
    lines.extend(status_lines(load(DEMO_STATUS, {}), now))
    return "\n".join(lines)

def paper_id(r):
    import hashlib
    key="|".join(str(r[x]) for x in ("home","away","kickoff","market"))
    return hashlib.sha256(key.encode()).hexdigest()[:12]

def paper_candidates():
    snap=load("state/snapshot.json",{})
    now=datetime.now(timezone.utc)
    if not snap or (now-datetime.fromisoformat(snap["created"])).total_seconds()>108000:
        return {}
    return {paper_id(r):r for r in reconcile(snap["rows"]) if r.get("kickoff")
            and now<datetime.fromisoformat(r["kickoff"])<=now+timedelta(days=7)
            and eligible(r,snap)}

def paper_settle(bank):
    # Only exact, unique records from the published result journal.
    # Goal entries require stable fixture IDs, not yet available.
    pending=[e for e in bank["entries"] if e["result"] is None and e["group"] in ("corners","cards") and datetime.fromisoformat(e["kickoff"])+timedelta(hours=3)<datetime.now(timezone.utc)]
    if not pending: return 0
    journal = published("state/extra_journal.json")
    if journal is None:
        raise ValueError("Result journal unavailable")
    count=0
    for e in pending:
        rows=[r for r in journal.values() if all(r.get(k)==e.get(k) for k in ("group","market","date","home","away"))]
        if len(rows)!=1: continue
        row=rows[0]
        if type(row.get("result")) is not int or row["result"] not in (0,1): continue
        if not row.get("created") or datetime.fromisoformat(row["created"])>=datetime.fromisoformat(e["kickoff"]): continue
        e["result"]=row["result"]
        e["settled_at"]=datetime.now(timezone.utc).isoformat()
        e["result_source"]="extra_journal_unverified"
        count+=1
    return count

def paper_commands(cmd,arg):
    from paper24 import load_bank,save_bank,calculate
    from decimal import Decimal
    path=os.environ.get("FOOTBALL_BANK_PATH")
    if not path: return "Хранилище не настроено."
    try:
        bank=load_bank(path)
        if cmd=="/paper_settle":
            n=paper_settle(bank)
            if n: save_bank(path,bank)
            return f"Рассчитано: {n}. Только однозначные записи угловых и ЖК. Источник независимо не проверен. Голы пока не рассчитываются."
        if cmd=="/paper_list":
            rows=sorted(paper_candidates().items(),key=lambda x:x[1]["p"],reverse=True)[:15]
            lines=["Учебные кандидаты"]
            for key,r in rows:
                lines.append(f"{key} | {ru_team(r['home'])} — {ru_team(r['away'])} | {r['market']} {displayed_probability(r)} | {schedule_description([r])} | {line_description(r)}")
            return "\n".join(lines+["Запись: /paper_add ID коэффициент. Только виртуальные $10."])
        if cmd=="/paper_open":
            return "\n".join(["Открытые учебные записи:"]+[f"{e['id']} | {e['home']} — {e['away']} | {e['market']} | {e['odds']}" for e in bank["entries"] if e["result"] is None]) if any(e["result"] is None for e in bank["entries"]) else "Открытых записей нет."
        parts=arg.split()
        if len(parts)!=2: return "Формат: /paper_add ID 1.80"
        key,odd=parts
        odds=Decimal(odd.replace(",","."))
        if not odds.is_finite() or not Decimal("1")<odds<=Decimal("1000"): return "Недопустимый коэффициент."
        r=paper_candidates().get(key)
        if not r: return "Кандидат отсутствует или устарел. /paper_list"
        if any(e["id"]==key or (canonical(e["home"])==canonical(r["home"]) and canonical(e["away"])==canonical(r["away"]) and e["kickoff"]==r["kickoff"]) for e in bank["entries"]): return "Этот матч уже записан."
        if calculate(bank["entries"])["available"]<10: return "Недостаточно виртуальных средств."
        if datetime.now(timezone.utc)>=datetime.fromisoformat(r["kickoff"]): return "Матч уже начался."
        bank["entries"].append(dict(id=key,home=r["home"],away=r["away"],kickoff=r["kickoff"],market=r["market"],group=r["group"],date=r["date"],p=r["p"],odds=str(odds),result=None,created=datetime.now(timezone.utc).isoformat(),odds_source="manual_unverified"))
        save_bank(path,bank)
        return f"Учебная запись {key} сохранена: $10, коэффициент {odds}. {schedule_description([r])} Коэффициент введён вручную. Расчёт угловых и ЖК: /paper_settle; голы пока отключены."
    except (OSError,ValueError,KeyError,TypeError,ArithmeticError):
        return "Ошибка данных или хранилища; проверьте /paper_open."

def bank_report():
    from paper24 import calculate, load_bank, save_bank, new_bank
    path=os.environ.get("FOOTBALL_BANK_PATH")
    if not path:
        return f"💰 {PRODUCT} • Демобанк\nСтартовый капитал: $1000.00\nПостоянное хранилище не настроено. Учёт операций отключён."
    try:
        bank=load_bank(path)
        if "storage_marker" not in bank:
            import uuid
            bank["storage_marker"]=uuid.uuid4().hex[:12]
            save_bank(path,bank)
        s=calculate(bank["entries"])
    except (OSError,ValueError,KeyError,TypeError):
        return "Ошибка хранилища демобанка. Баланс не сброшен."
    roi="—" if s["roi"] is None else f"{s['roi']:.2f}%"
    return "\n".join([f"💰 {PRODUCT} • Демобанк",f"Цикл: {bank['cycle']}",f"Метка хранения: {bank['storage_marker']}",f"Баланс: ${s['balance']:.2f}",f"Свободно: ${s['available']:.2f}",f"Прибыль: ${s['profit']:.2f}",f"ROI: {roi}",f"Открыто: {s['pending']} | Рассчитано: {s['settled']}","Файл банка доступен. Сохранность при Redeploy ещё не проверена.","Учебные записи: /paper_list, /paper_open, /paper_settle. Автоматический расчёт ещё отключён."])
def bank_admin(cmd,arg):
    from paper24 import load_bank,save_bank,calculate,reset_bank
    path=os.environ.get("FOOTBALL_BANK_PATH")
    if not path: return "Хранилище не настроено."
    try:
        bank=load_bank(path)
        stats=calculate(bank["entries"])
        if cmd=="/bank_history":
            lines=["История демобанка"]
            for old in bank["history"][-20:]:
                v=calculate(old["entries"])
                lines.append(f"Цикл {old['cycle']}: прибыль ${v['profit']:.2f}, операций {v['settled']}")
            return "\n".join(lines) if len(lines)>1 else "Завершённых циклов пока нет."
        if stats["pending"]: return "Сброс невозможен: есть открытые операции."
        token=f"{bank['cycle']}-{bank['storage_marker']}"
        if cmd=="/bank_reset":
            return f"Новый цикл с $1000, прежняя история сохраняется. Для подтверждения: /bank_confirm {token}"
        if arg.strip()!=token: return "Сначала отправьте /bank_reset и скопируйте команду подтверждения."
        new=reset_bank(bank,True)
        new["storage_marker"]=bank["storage_marker"]
        save_bank(path,new)
        return f"Демобанк: новый цикл {new['cycle']}, баланс $1000. История сохранена."
    except (OSError,ValueError,KeyError,TypeError,ArithmeticError):
        return "Ошибка хранилища. Сброс не выполнен."

def answer(msg):
    msg=MENU.get(msg.strip(),msg)
    local=BISHKEK; now=datetime.now(timezone.utc)
    cmd,_,arg=msg.strip().partition(" "); cmd=cmd.split("@")[0].lower()
    helptext=f"⚽ {PRODUCT} • ДЕМО\n/today — сегодня\n/tomorrow — завтра\n/top — 10 по вероятности\n/goals — голы\n/btts — обе забьют\n/handicap — фора\n/corners — угловые\n/cards — ЖК\n/stats — журнал\n/match Arsenal — поиск по названию (русский или латиница)\nРежим ДЕМО. /bank — виртуальный банк.\n/bank_reset — новый цикл\n/bank_history — история циклов"
    if cmd in ("/start","/help"): return helptext+f"\n/form Бавария — последние 5 матчей\n/tactic 4-3-3 4-2-3-1 — история схем\n/analyze Бавария - Кёльн — полный анализ\n/performance — проходимость 7/30/90 дней\n/shortlist — кандидаты на 7 дней\n/best — фильтр на сегодня\n/status — состояние базы\n/h2h Бавария - Кёльн — доступные очные встречи\n/form Бавария; 20 — форма до 20 матчей\n/half — тест 1Т\n/odds 73.5 1.50 — демо расчёт\n/forward {VERSION} — статистика версии\n/roi {VERSION} — доходность по версии"
    if cmd=="/today": return today_quality()
    if cmd=="/bank": return bank_report()
    if cmd in ("/paper_list","/paper_add","/paper_open","/paper_settle"): return paper_commands(cmd,arg)
    if cmd in ("/bank_reset","/bank_confirm","/bank_history"): return bank_admin(cmd,arg)
    if cmd == "/forward":
        version = arg.strip().upper()
        if version == "LEGACY":
            version = "legacy"
        if version and version not in VERSIONS:
            return f"Пример: /forward {VERSION}"
        goals = load("state/forward28.json", {})
        extra = load("state/extra_journal.json", {})
        tag_legacy(goals)
        tag_legacy(extra)
        if version:
            extra = {key: row for key, row in extra.items() if row["model_version"] == version}
        report = forward_report(goals, now, version)+"\n"+extra_market_report(extra, now)
        if version:
            selected = load("state/journal.json", {})
            tag_legacy(selected)
            selected = {key: dict(row, market=LABELS[row["market"]])
                        for key, row in selected.items() if row["model_version"] == version}
            report += "\n\nОтдельный журнал опубликованных демо-прогнозов\n" + forward_report(selected, now, version)
        return report
    if cmd == "/roi":
        version = arg.strip().upper()
        if version == "LEGACY":
            version = "legacy"
        if version and version not in VERSIONS:
            return f"Пример: /roi {VERSION}"
        return priced_report(load("state/snapshot.json", {}).get("priced_audit", {}), version)

    if cmd=="/performance": return performance()
    if cmd=="/shortlist": return shortlist()
    if cmd=="/best": return best_today()
    if cmd=="/all": return all_predictions(arg)
    if cmd=="/filter": return filter_predictions(arg)
    if cmd=="/reliable": return reliable_predictions()
    if cmd == "/btts":
        page = arg.strip() or "1"
        if not page.isascii() or not page.isdigit() or len(page) > 3 or int(page) < 1:
            return "Пример: /btts или /btts 2"
        return filter_predictions("обе забьют 0-100", days=7, compact=True, page=int(page))
    if cmd=="/status": return status_report()
    if cmd=="/h2h": return h2h(arg)
    if cmd=="/odds": return odds(arg)
    if cmd=="/half": return half_report()
    if cmd=="/analyze": return analyze(arg)
    if cmd=="/tactic": return tactic(arg.strip())
    if cmd=="/form": return team_form(arg.strip())
    if cmd=="/stats":
        rows=list(load("state/extra_journal.json",{}).values())
        for r in load("state/journal.json",{}).values():
            rows.append(dict(market=LABELS[r["market"]],date=r["kickoff"][:10],result=r["result"]))
        lines=["📊 Демо-журнал: первый сохранённый прогноз"]
        for d in (7,30,90):
            start=(now.date()-timedelta(days=d-1)).isoformat()
            lines.append(f"За {d} дней (UTC):")
            for market in sorted({r["market"] for r in rows} - REMOVED_MARKETS):
                rs=[r for r in rows if r["market"]==market and start<=r["date"]<=now.date().isoformat()]
                done=[r for r in rs if r["result"] is not None]
                lines.append(f"{market}: {sum(r['result'] for r in done)}/{len(done)}; ожидают {len(rs)-len(done)}")
        return "\n".join(lines)
    snap=load("state/snapshot.json",{})
    corner_notice = "\n".join(f"{market} — {reason}" for market, reason in UNAVAILABLE_MARKETS.items())
    if not snap:
        message = "База ещё не создана. Обнови данные."
        return f"{PRODUCT} • Угловые\n{corner_notice}\n{message}" if cmd == "/corners" else message
    def day(r):
        return datetime.fromisoformat(r["kickoff"]).astimezone(local).date().isoformat() if r.get("kickoff") else r["date"]
    # Do not advertise CSV-only future dates as actionable fixtures.
    # Only dated API-linked fixtures with a timezone-aware future kickoff enter
    # all prediction commands.
    try:
        created=datetime.fromisoformat(snap["created"])
        if created.tzinfo is None or not 0 <= (now-created).total_seconds() <= 108000:
            message = "База прогнозов устарела или имеет некорректную дату. Обнови данные."
            return f"{PRODUCT} • Угловые\n{corner_notice}\n{message}" if cmd == "/corners" else message
    except (ValueError,TypeError,KeyError):
        message = "Дата базы прогнозов некорректна."
        return f"{PRODUCT} • Угловые\n{corner_notice}\n{message}" if cmd == "/corners" else message
    rs = [row for row in reconcile(snap["rows"]) if future_kickoff(row, now)]
    if cmd=="/match" or not cmd.startswith("/"):
        q=arg.strip() if cmd=="/match" else msg.strip()
        if not q: return "Пример: /match Bayern"
        rs=[r for r in rs if query_match(q,r)]
    elif cmd in ("/today","/tomorrow"):
        target=(now.astimezone(local).date()+timedelta(days=cmd=="/tomorrow")).isoformat()
        rs=[r for r in rs if r.get("kickoff") and day(r)==target and not strict_rejection_reasons(r, snap, now)]
    elif cmd in SECTION_MARKETS:
        rs = [r for r in rs if r["market"] in SECTION_MARKETS[cmd] and r["selected"]]
    elif cmd == "/cards":
        rs = [r for r in rs if r["group"] == "cards" and r["selected"]]
    elif cmd=="/top":
        rs=[r for r in rs if r["selected"]]
    else: return helptext
    lines=[f"⚽ {PRODUCT} • ДЕМО",f"Версия снимка: {snapshot_version(snap)}","Снимок: "+snap["created"]+" UTC","Проценты — математические оценки модели. Котировки указываются отдельно.","Время начала и статус сверки указаны для каждого матча.",
           "Рынки второго тайма исключены из основного бота."]
    # Prefer historically supported markets when choosing ONE forecast per fixture.
    # Raw probability alone is not a measure of prediction quality.
    if cmd == "/cards":
        diagnostics=snap.get("diagnostics",{})
        def market_rank(r):
            d=diagnostics.get(r["market"],{})
            n=d.get("n",0)
            model=d.get("model")
            baseline=d.get("baseline")
            verified=(isinstance(n,(int,float)) and n>=100
                      and isinstance(model,(int,float))
                      and isinstance(baseline,(int,float))
                      and 0<=model<baseline<=1
                      and baseline-model>=0.002)
            return (int(verified),r["p"])
        unique=[]
        seen_fixtures=set()
        for r in sorted(rs,key=market_rank,reverse=True):
            fixture=(canonical(r["home"]),canonical(r["away"]),r["kickoff"])
            if fixture in seen_fixtures:
                continue
            seen_fixtures.add(fixture)
            unique.append(r)
        rs=unique
        lines.append("Один рынок на матч. Приоритет — историческое преимущество по Brier (от 100 проверок), затем вероятность.")
        lines.append("Это исследовательский отбор: даже положительный исторический Brier не доказывает точность будущих прогнозов.")
    if cmd in SECTION_MARKETS or cmd == "/tomorrow":
        markets = MARKET_ORDER if cmd == "/tomorrow" else SECTION_MARKETS[cmd]
        limit = 2 if cmd == "/tomorrow" else 5
        for market, rows in market_sections(rs, markets, limit):
            lines.append(f"\n{market}")
            if market in UNAVAILABLE_MARKETS:
                lines.append(UNAVAILABLE_MARKETS[market])
                continue
            if not rows:
                lines.append("Нет подходящих будущих прогнозов.")
            for r in rows:
                stamp = datetime.fromisoformat(r["kickoff"]).astimezone(local).strftime("%d.%m %H:%M")
                lines.append(f"{stamp} | {ru_team(r['home'])} — {ru_team(r['away'])} | {displayed_probability(r)}")
                lines.extend((schedule_description([r]), line_description(r)))
        return "\n".join(lines)
    for r in sorted(rs,key=lambda r:r["p"],reverse=True)[:(25 if cmd=="/match" else 10)]:
        stamp=datetime.fromisoformat(r["kickoff"]).astimezone(local).strftime("%d.%m %H:%M") if r.get("kickoff") else r["date"]+" (время неизвестно)"
        lines.append(f'{stamp} | {ru_team(r["home"])} — {ru_team(r["away"])}\n{schedule_description([r])}\n{r["market"]}: {displayed_probability(r)}\n{line_description(r)}')
    if not rs:
        lines.append("Нет подходящих будущих прогнозов в базе.")
        if cmd in ("/today","/tomorrow"):
            dates=sorted({day(r) for r in reconcile(snap["rows"]) if r.get("kickoff") and datetime.fromisoformat(r["kickoff"])>now and r["selected"] and day(r)>target})
            if dates: lines.append("Ближайшая дата в базе: "+dates[0])
            lines.append("Используй /shortlist для обзора ближайших 7 дней.")
    return "\n".join(lines)
def run(*, continuous=False):
    chat=int(os.environ["TELEGRAM_CHAT_ID"])
    offset=None
    received=0; accepted=0; sent=0
    if not continuous:
        info=telegram("getMe")
        print("Bot username:",info.get("username","unknown"))
        webhook=telegram("getWebhookInfo")
        print("Webhook active:",bool(webhook.get("url")),"pending:",webhook.get("pending_update_count",0))
    # Telegram acknowledges updates on the next higher-offset request.
    for batch in range(5):
        args=dict(timeout=20 if continuous and batch == 0 else 0,
                  limit=100, allowed_updates=["message"])
        if offset is not None: args["offset"]=offset
        updates=telegram("getUpdates",**args)
        if not updates:
            # This empty response already acknowledged the previous batch.
            offset = None
            break
        for u in updates:
            received+=1
            m=u.get("message",{})
            if m.get("chat",{}).get("id")==chat and m.get("chat",{}).get("type")=="private" and isinstance(m.get("text"),str):
                accepted+=1
                try:
                    text=html.unescape(answer(m["text"]))
                except Exception as error:
                    print("Command error:", type(error).__name__, flush=True)
                    text="Не удалось обработать команду. Попробуйте позже."
                for i in range(0,len(text),3500):
                    telegram("sendMessage",chat_id=chat,text=text[i:i+3500],reply_markup=keyboard())
                    sent+=1
            offset=u["update_id"]+1
    if offset is not None: telegram("getUpdates",offset=offset,timeout=0,limit=1,allowed_updates=["message"])
    print(f"Updates received={received}; authorized={accepted}; messages sent={sent}")
    if os.environ.get("TELEGRAM_DIAGNOSTIC")=="1":
        telegram("sendMessage",chat_id=chat,text=f"{PRODUCT}: проверка связи Telegram успешна.",reply_markup=keyboard())
        print("Diagnostic message delivered to Telegram API")
def serve():
    print(f"{PRODUCT} • коммит приложения: {runtime_revision() or 'не определён'}", flush=True)
    while True:
        try:
            run(continuous=True)
        except Exception as e:
            print("Polling error:",type(e).__name__,flush=True)
            time.sleep(15)
        else:
            time.sleep(2)
if __name__=="__main__":
    if os.environ.get("TELEGRAM_CONTINUOUS")=="1": serve()
    else: run()

