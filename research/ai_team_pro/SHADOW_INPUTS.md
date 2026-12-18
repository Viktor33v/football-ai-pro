# Офлайн-входы Football AI PRO, TACTIC AI PRO и ГОЛ PRO

Эксперимент использует три отдельных **синтетических** формата. Прямого доступа к рабочим базам, файлам ботов или учётным данным нет. Совместимость с реальным форматом экспорта каждого бота предстоит проверить отдельно.

Из `research/ai_team_pro`

```sh
python -B -S shadow_integration.py outcomes.example.json football.snapshot.example.json tactic.snapshot.example.json gol.snapshot.example.json
python -B -S shadow_probes.py
python -B -S -m unittest -v test_shadow_next
python -B -S -m unittest -v
python -B -S crosscheck.py
python -B -S mutations.py
python -B -S infra_mutations.py
```

Python 3.13.5 и стандартная библиотека. Полная регрессия дополнительно требует локальных тестовых сокетов и OpenSSL.

## Интерфейсы

| Модуль | Вход | Отображение в feeds.v4 |
|---|---|---|
| [football_adapter.adapt(raw)](football_adapter.py) | [football.snapshot.v1](football.snapshot.example.json) | home_rate, away_rate → rates.home, rates.away. goals_over25 → goals.p["2"]. both_score → goals.p["3"] |
| [tactic_adapter.adapt(raw)](tactic_adapter.py) | [tactic.snapshot.v1](tactic.snapshot.example.json) | corners с line 8.5 → corners.picks["0"][0]. cards с line 3.5 → cards.picks["1"][0]. Оба передают expected и p |
| [gol_adapter.adapt(raw)](gol_adapter.py) | [gol.snapshot.v1](gol.snapshot.example.json) | first_rate, second_rate → rates.first, rates.second. first_over05 → goals.p["0"]. Вход второго тайма не выдумывается |

Каждый адаптер принимает bytes до 4096 байт, возвращает пару (Fixture, dict). Для тактического адаптера линия 9,5 вместо 8,5 приводит к отказу. Поля входа обязательны, неизвестные поля исключены. Время — целые секунды UTC. JSON — UTF-8 без повторных имён и нечисловых вероятностей. Слишком точная дробь, которая изменилась бы при преобразовании в float и обратно, отклоняется с adapter_precision.

Общие поля каждого документа

- `schema` соответствует выбранному продукту, `synthetic` строго true.
- `fixture` содержит `case`, `league`, `kickoff_ts`, `home_id`, `away_id`. Строковые ID удовлетворяют `sim-[a-z0-9-]{1,48}`. Команды различны и порядок существенен.
- `feature_cutoff_ts` — момент доступности самого позднего использованного признака. Обязательно `feature_cutoff_ts < observed_ts <= available_ts < snapshot.observed_ts`. V4 ограничивает возраст наблюдения на момент решения 3600 секундами.
- `values` содержит перечисленные в таблице поля продукта. Вероятности в [0,1]. Интенсивности голов команд в [0,20], таймов и средние счётчики событий в [0,30].

Вход панели — [outcomes.example.json](outcomes.example.json), до 262144 байт. Внутренние данные приводятся к [feeds.example.json](feeds.example.json). Формат панели и список рыночных ID не менялись. См. [INTEGRATION_V4.md](INTEGRATION_V4.md).

## Сессия и восстановление

```python
from pathlib import Path
from shadow_integration import ShadowRun

paths = ("outcomes.example.json", "football.snapshot.example.json",
         "tactic.snapshot.example.json", "gol.snapshot.example.json")
batch = tuple(Path(p).read_bytes() for p in paths)
run = ShadowRun()
result = run.evaluate(*batch)
receipts = run.receipts()
resumed = ShadowRun(accepted=receipts)
repeat = resumed.evaluate(*batch)
```

- Публичный путь с полной проверкой — `ShadowRun.evaluate(raw_panel, football, tactic, gol)`. Низкоуровневые адаптеры проверяют только свой формат и могут выбрасывать ValueError.
- При выполнении всех условий сохраняется контракт прематчевой диагностики `SHADOW_ONLY`. На отказе передаются только status=ABSTAIN и фиксированная reason. Сырые поля в ответ не попадают. Вывод CLI — один JSON в stdout. Код 0 допустим при отказе.
- Учётный ключ — SHA-256 канонического списка из лиги, старта, двух упорядоченных команд и 1X2. Он не зависит от псевдонима, порядка моделей, выбранного допустимого варианта или ID повторной доставки. Ошибочные события не занимают слот. Список ключей возвращается отдельно, без вероятностей и ID запросов.
- Для накопительного аудита вызывающая сторона передаёт одну сессию всей партии. Для следующего процесса нужно восстановить доверенный список receipts. Список хранит потребитель эксперимента. Не принимать receipts из недоверенного прогноза. Этот механизм не связан с суточной API-квотой.

## Реестр синтетического эксперимента

В [shadow_study.py](shadow_study.py) закреплён SHA-256 отдельного [shadow_study.json](shadow_study.json). Контрольные записи не генерируются при поступлении прогнозов. Порядок матчей и ключей объектов несущественен. Десятичные числа при вычислении хешей содержимого сравниваются через точные числители и знаменатели. Целые и десятичные токены в этих записях имеют различное представление. Содержимое, временные метки, source_id, origin_trace и request_id входят в проверки. Имя для отображения исключено.

В ZIP скрипт AUDIT/derive_study.py пересчитывает синтетический реестр из зафиксированного исходного примера и второго положительного контроля. Он печатает результат в stdout без записи доверенного файла. Для нового состава выборки понадобится отдельная рецензия и новый контрольный хеш. Не регистрировать вход автоматически и не использовать этот реестр как сертификат независимости поставщиков.
