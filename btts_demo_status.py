"""Count-only status for the frozen BTTS cohort."""
from collections import defaultdict
from datetime import timedelta, timezone

from bookmaker import timestamp
from team_ru import league_display

DEMO_LOCK = "6a8efe5a5f2eabb05baae00c32c0eb26f106daf2049b6b595f387dcda2898c02"
DEMO_JOURNAL = "state/btts_demo.json"
DEMO_STATUS = "state/btts_demo_status.json"


def counts(journal):
    leagues = defaultdict(lambda: [0, 0, 0])
    for row in journal.values():
        if row.get("model_lock") != DEMO_LOCK:
            continue
        total = leagues[row["competition"]]
        total[0] += 1
        total[1 if type(row.get("result")) is int and row["result"] in (0, 1) else 2] += 1
    return dict(leagues)


def status_lines(status, now):
    run = timestamp(status.get("checked_at"))
    leagues = status.get("leagues")
    lines = ["БТТС • накопление независимой демовыборки"]
    if not run or run > now or not isinstance(leagues, dict):
        return lines + ["Статус деможурнала пока недоступен."]
    local = run.astimezone(timezone(timedelta(hours=6)))
    lines.append(f"Проверка {local:%d.%m %H:%M} Бишкек")
    if now - run > timedelta(hours=36):
        lines.append("Сводка старше 36 часов.")
    lines.append("Сохранено / завершено / ожидает")
    for code, values in sorted(leagues.items()):
        if (isinstance(values, list) and len(values) == 3
                and all(type(n) is int and n >= 0 for n in values)
                and values[0] == sum(values[1:])):
            lines.append(f"{league_display(code)}: " + " / ".join(map(str, values)))
    if not leagues:
        lines.append("Сохранённых матчей пока нет.")
    return lines
