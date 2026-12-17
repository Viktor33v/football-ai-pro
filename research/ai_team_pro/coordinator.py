"""V0.5 qualification. Live routing is locked pending external review."""
import json
import re
import signal
import threading
import time
from contextlib import contextmanager
from decimal import Decimal

from benchmark import STAGES, diagnose, parse, schema
from ledger import GitStore, Ledger, RUN_CAP
from transport import Stop, preflight, remaining, request, today

MODELS = ("nvidia/nemotron-3-ultra-550b-a55b:free", "recursive/flint-v1.1:free",
          "google/gemma-4-31b-it:free")


def zero(value):
    return (type(value) in (int, float, str, Decimal)
            and re.fullmatch(r"0(?:[.]0+)?(?:[eE][+-]?[0-9]+)?", str(value)) is not None)


def capabilities(catalog):
    report = {}
    for model in MODELS:
        matches = [r for r in catalog if r.get("id") == model]
        params = matches[0].get("supported_parameters") if len(matches) == 1 else None
        known = type(params) is list and all(type(v) is str for v in params)
        report[model] = {key: (key in params if known else None)
                         for key in ("response_format", "structured_outputs")}
    return report


def check_prices(catalog, active=MODELS):
    if type(catalog) is not list or any(type(row) is not dict for row in catalog):
        raise Stop("catalog_invalid")
    for model in active:
        matches = [row for row in catalog if row.get("id") == model]
        if len(matches) != 1:
            raise Stop("catalog_model")
        prices = matches[0].get("pricing")
        if (model not in MODELS or not model.endswith(":free") or type(prices) is not dict
                or not {"prompt", "completion"} <= prices.keys()
                or not all(map(zero, prices.values()))):
            raise Stop("price_unconfirmed")


def body_for(model, stage, params):
    body = dict(model=model, messages=[dict(role="user", content=STAGES[stage][1])],
                response_format=schema(stage), temperature=0, max_tokens=(4096, 8192)[stage],
                provider=dict(allow_fallbacks=False, require_parameters=True,
                              max_price=dict(prompt="0", completion="0", request="0")))
    if "seed" in params:
        body["seed"] = 42
    if "reasoning" in params:
        body["reasoning"] = {"effort": "low", "exclude": True}
    return body


def evaluate(result, model, stage):
    if type(result) is not dict:
        raise Stop("response_invalid")
    if "error" in result:
        error = result["error"]
        if isinstance(error, dict) and error.get("code") in (429, "429"):
            raise Stop("router_429")
        raise Stop("provider_error")
    usage = result.get("usage")
    if type(usage) is not dict or not zero(usage.get("cost")):
        raise Stop("cost_unconfirmed")
    if usage.get("is_byok", False) is not False:
        raise Stop("byok_unconfirmed")
    if result.get("model") != model:
        raise Stop("model_mismatch")
    choices = result.get("choices")
    if type(choices) is not list or len(choices) != 1:
        return dict(status="NOT_EVALUATED", category="FORMAT", reason="invalid_choices", hits=None)
    return diagnose(choices[0], stage)


@contextmanager
def watchdog(end):
    # Stop blocking operations too on the supported Linux CLI / Actions runner.
    def alarm(*_):
        raise Stop("deadline")

    if (hasattr(signal, "setitimer") and threading.current_thread() is threading.main_thread()
            and not signal.getitimer(signal.ITIMER_REAL)[0]):
        previous = signal.signal(signal.SIGALRM, alarm)
        try:
            signal.setitimer(signal.ITIMER_REAL, remaining(end))
            yield
        finally:
            signal.setitimer(signal.ITIMER_REAL, 0)
            signal.signal(signal.SIGALRM, previous)
    else:
        yield
    remaining(end)


# Conservative fixed lower bound, not a guarantee of completion.
MIN_RESERVE_SECONDS = 30


def run(*, run_id=None, seconds=120, send=request, store=None, clock=today,
        post_limit=None):
    if not 0 < seconds <= 120:
        raise Stop("deadline")
    default_transport = send is request
    if post_limit is None:
        post_limit = 1 if default_transport else RUN_CAP
    if (type(post_limit) is not int or not 1 <= post_limit <= RUN_CAP
            or (default_transport and post_limit != 1)):
        raise Stop("post_limit")
    end = time.monotonic()+seconds
    try:
        with watchdog(end):
            if default_transport:
                preflight()
            ledger = Ledger(store or GitStore(send), run_id or clock(), end, clock)
            return qualify(ledger, send, post_limit=post_limit)
    except Stop:
        raise
    except Exception:
        raise Stop("internal_error") from None


def qualify(ledger, send, *, post_limit=RUN_CAP):
    end = ledger.end
    summary = {"passed": [], "results": {}, "diagnostics": []}

    def slot(model, stage):
        return f"{MODELS.index(model)}:{STAGES[stage][0]}"

    def needed(model, stage):
        history = ledger.entries(slot(model, stage))
        return not history or (len(history) == 1 and history[-1]["status"] == "NOT_EVALUATED")

    def passed(model, stage):
        history = ledger.entries(slot(model, stage))
        return history and history[-1]["status"] == "PASS"

    def report():
        summary["run_id"] = ledger.rid
        summary["passed"] = [m for m in MODELS if passed(m, 1)]
        summary["results"] = ledger.state["runs"].get(ledger.rid, {})
        return summary

    posted = 0
    active = [m for m in MODELS if needed(m, 0) or (passed(m, 0) and needed(m, 1))]
    params = {}
    if active:
        remaining(end)
        response = send("catalog", end)
        if type(response) is not dict:
            raise Stop("catalog_invalid")
        catalog = response.get("data")
        check_prices(catalog, active)
        support = capabilities(catalog)
        for model in active:
            if all(support[model].values()):
                params[model] = next(r["supported_parameters"] for r in catalog if r["id"] == model)
            else:
                summary["diagnostics"].append(dict(model=model, status="NOT_EVALUATED",
                                                   reason="schema_unconfirmed"))
    for stage in range(len(STAGES)):
        for model in active:
            if model not in params or (stage and not passed(model, 0)):
                continue
            key = slot(model, stage)
            body = body_for(model, stage, params[model])
            while needed(model, stage):
                if posted >= post_limit:
                    return report()
                remaining(end)
                if send is request:
                    preflight()
                    if remaining(end) < MIN_RESERVE_SECONDS:
                        raise Stop("insufficient_time")
                day = ledger.reserve(key)
                posted += 1
                remaining(end)
                if ledger.clock() != day:
                    raise Stop("utc_changed")
                start = time.monotonic()
                result = send("chat", end, body, day)
                remaining(end)
                metrics = evaluate(result, model, stage)
                elapsed = round(time.monotonic()-start, 3)
                ledger.finish(key, metrics)
                summary["diagnostics"].append(dict(metrics, model=model, seconds=elapsed))
    return report()


if __name__ == "__main__":
    import sys
    from pathlib import Path
    if len(sys.argv) == 3 and sys.argv[1] == "--catalog":
        try:
            print(json.dumps(capabilities(parse(Path(sys.argv[2]).read_bytes())["data"])))
        except Exception:
            raise SystemExit("catalog_invalid") from None
    elif sys.argv[1:] == ["--live"]:
        raise SystemExit("live_locked")
    else:
        raise SystemExit("Use python3 -m unittest -v for offline checks")
