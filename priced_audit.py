"""First observed pre-match quote per forecast and flat-unit demo returns."""
from collections import defaultdict
from decimal import Decimal
from math import isfinite

from bookmaker import FRESHNESS, MIN_PUBLIC_PRICE, SOURCE, current_quote, decimal_price, same_kickoff_minute, timestamp

MIN_PRICED = 30


def minimum_profitable(p):
    """Smallest two-decimal price with a strictly positive expected return."""
    cents = int(Decimal(100) / Decimal(str(p))) + 1
    return Decimal(cents) / 100


def qualified_price(quote):
    p, odds = quote.get("p"), quote.get("price")
    return (quote.get("qualified") is True and type(p) in (int, float) and 0 < p < 1
            and decimal_price(odds) and odds >= MIN_PUBLIC_PRICE and p * odds > 1)



def strict_priced_journal(journal):
    """Revalidate historical flags for display without altering the archive."""
    return {
        key: dict(row, priced_forecast=dict(offer, qualified=qualified_price(offer)))
        if isinstance(offer := row.get("priced_forecast"), dict) else row
        for key, row in journal.items()
    }

def capture(entry, row, now, qualified):
    """Keep the probability that was actually paired with the first exact quote."""
    if "priced_forecast" in entry or (row.get("schedule") or {}).get("status") != "verified":
        return
    quote = current_quote(row, now)
    received = timestamp(quote.get("received_at")) if quote else None
    created = timestamp(entry.get("created"))
    if not (received and created and created <= received) or entry.get("result") is not None:
        return
    p = row.get("p")
    if type(p) not in (int, float) or not isfinite(p) or not 0 < p < 1:
        return
    offer = dict(quote, p=p, qualified=bool(qualified))
    entry["priced_forecast"] = dict(offer, qualified=qualified_price(offer))


def summary(*journals):
    groups = defaultdict(list)
    for journal in journals:
        for row in journal.values():
            price = row.get("priced_forecast")
            if not isinstance(price, dict):
                continue
            p, odds = price.get("p"), price.get("price")
            updated, received, kickoff = [timestamp(price.get(key))
                                          for key in ("updated_at", "received_at", "kickoff")]
            if not (type(p) in (float, int) and 0 < p < 1 and decimal_price(odds)
                    and updated and received and kickoff and updated <= received < kickoff
                    and received - updated <= FRESHNESS and price.get("market") == row.get("market")
                    and price.get("source") == SOURCE):
                continue
            result = row.get("result")
            actual = timestamp(row.get("actual_kickoff"))
            settled = (type(result) is int and result in (0, 1) and actual
                       and received < actual and same_kickoff_minute(kickoff, actual))
            groups[row.get("model_version", "legacy"), row["market"]].append(
                (p, odds, result if settled else None, qualified_price(price)))
    output = {}
    for (version, market), offers in sorted(groups.items()):
        qualified = [(p, odds, y) for p, odds, y, eligible in offers if eligible]
        settled = [(odds, y) for _, odds, y in qualified if y is not None]
        metrics = dict(quoted=len(offers), qualified=len(qualified), settled=len(settled))
        if len(qualified) >= MIN_PRICED:
            metrics["expected_roi"] = sum(p * odds - 1 for p, odds, _ in qualified) / len(qualified)
            metrics["mean_break_even"] = sum(1 / p for p, _, _ in qualified) / len(qualified)
        if len(settled) >= MIN_PRICED:
            metrics["roi"] = sum(odds * result - 1 for odds, result in settled) / len(settled)
        output.setdefault(version, {})[market] = metrics
    return output


def report(metrics, version=None):
    lines = ["📊 Демо-доходность по моделям",
             "По одной виртуальной единице на сохранённый прогноз. Минимум 30 наблюдений на рынок и версию.",
             "Ожидаемая доходность: p × коэффициент − 1. Безубыточный коэффициент: 1/p, для положительного ожидания требуется выше."]
    for label, markets in metrics.items():
        if version and label != version:
            continue
        for market, item in markets.items():
            lines.append(f"{label} · {market}: котировок {item['quoted']}, прошли фильтры {item['qualified']}, рассчитано {item['settled']}.")
            if "expected_roi" in item:
                lines.append(f"Ожидание {item['expected_roi']:+.1%}, средний безубыточный К {item['mean_break_even']:.2f}.")
            if "roi" in item:
                lines.append(f"Фактический ROI {item['roi']:+.1%}.")
    if len(lines) == 3:
        lines.append("Подтверждённых предматчевых котировок пока нет.")
    elif not any(item.get("roi") is not None for label, values in metrics.items() if not version or label == version
                 for item in values.values()):
        lines.append("Недостаточно завершённых наблюдений для публикации ROI.")
    return "\n".join(lines)
