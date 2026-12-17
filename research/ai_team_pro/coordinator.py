"""V0.9 v4 qualification. Live routing is locked pending external review."""
import json
import os
import gate
import gateway
import transport
from offline import isolated
from functools import partial
import signal
import threading
import time
from contextlib import contextmanager

from benchmark import STAGES, diagnose, parse, schema
from ledger import GitStore, Ledger, blocked, held, retryable, check_quota
from gateway import evaluate_contract, check_prices, capabilities
from transport import Stop, remaining, today

from registry import MODELS as REGISTRY, slot_id

MODELS = tuple(REGISTRY)
OUTPUT_LIMITS = (512, 2048)


def body_for(model, stage, params):
    body = dict(model=model, messages=[dict(role="user", content=STAGES[stage][1])],
                response_format=schema(stage), temperature=0, max_tokens=OUTPUT_LIMITS[stage],
                provider=gateway.policy())
    if "seed" in params:
        body["seed"] = 42
    if "reasoning" in params:
        body["reasoning"] = {"effort": "low", "exclude": True}
    return body


def evaluate(result, model, stage):
    choices = evaluate_contract(result, model)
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


@contextmanager
def budget(seconds):
    if type(seconds) not in (int, float) or not 0 < seconds <= 120:
        raise Stop("deadline")
    end = time.monotonic()+seconds
    try:
        with watchdog(end):
            yield end
    except Stop:
        raise
    except TimeoutError:
        raise Stop("deadline") from None
    except Exception:
        raise Stop("internal_error") from None


def run(*, run_id=None, seconds=120, live=False, mode="one-slot", reviewed=None,
        signature=None, model=None, one_slot=True, **overrides):
    """Real path. Test senders, stores, clocks and caller credentials are forbidden."""
    if overrides:
        raise Stop("transport_override")
    with budget(seconds) as end:
        approval = (live, mode, reviewed, str(signature) if signature else None)
        gate.authorize(*approval, end)
        credentials = transport.preflight(os.environ)
        wire = partial(transport.request, source=credentials, approval=approval)
        ledger = Ledger(GitStore(wire), today() if run_id is None else run_id, end)
        one_slot = True
        broker = gateway.Gateway(ledger, wire, credentials, one_slot=one_slot)
        return qualify(broker, mode, model)


@isolated()
def simulate(*, send, credentials, store=None, clock=today, run_id=None,
             seconds=120, one_slot=True):
    """Offline tests only. Never load environment credentials or a live approval."""
    with budget(seconds) as end:
        values = transport.preflight(credentials)
        ledger = Ledger(store or GitStore(send), clock() if run_id is None else run_id, end, clock)
        broker = gateway.Gateway(ledger, send, values, one_slot=one_slot)
        return qualify(broker, "one-slot", None)


def canary_candidate(state, selected):
    """Pure planning check. Never imports or runs the probe."""
    if selected not in MODELS:
        raise Stop("unknown_model")
    key = slot_id(selected, "canary")
    if blocked(state, key):
        raise Stop("already_claimed")
    return selected


def qualify(broker, mode, selected):
    ledger = broker.ledger
    summary = {"passed": [], "results": {}, "diagnostics": []}

    def slot(model, stage):
        return slot_id(model, STAGES[stage][0])

    def needed(model, stage):
        key = slot(model, stage)
        history = ledger.entries(key)
        return not blocked(ledger.state, key) and (
            not history or (len(history) == 1 and retryable(history[-1])))

    def passed(model, stage):
        history = ledger.entries(slot(model, stage))
        return history and history[-1]["status"] == "PASS"

    active = [m for m in MODELS if needed(m, 0) or (passed(m, 0) and needed(m, 1))]
    if mode == "canary":
        active = [canary_candidate(ledger.state, selected)]
    if active:
        check_quota(ledger.state, ledger.window()[0], "research")
    params = broker.prepare(active)
    for model in active:
        if model not in params:
            summary["diagnostics"].append(dict(model=model, status="NOT_EVALUATED",
                                               reason="schema_unconfirmed"))
    if mode == "canary":
        from canary import probe
        if selected not in params:
            raise Stop("schema_unconfirmed")
        return probe(broker, selected)
    for stage in range(len(STAGES)):
        for model in active:
            if model not in params or (stage and not passed(model, 0)):
                continue
            while needed(model, stage):
                if broker.one_slot and broker.used:
                    break
                metrics = broker.post("research", model, STAGES[stage][0],
                                      body_for(model, stage, params[model]),
                                      lambda result: evaluate(result, model, stage))
                summary["diagnostics"].append(metrics)
    summary["attempts"] = broker.used
    summary["run_id"] = ledger.rid
    summary["passed"] = [m for m in MODELS if passed(m, 1)]
    summary["results"] = ledger.state["runs"].get(ledger.rid, {})
    # An older ambiguous attempt followed by a terminal score still needs
    # review. Do not label the completed score itself as missing.
    summary["blocked"], summary["historical_review"] = [], []
    for m in MODELS:
        for i in range(len(STAGES)):
            key = slot(m,i)
            histories = [slots[key] for slots in ledger.state["runs"].values()
                         if key in slots and held(slots[key])]
            if histories:
                historical = all(h[-1]["status"] in ("PASS","FAIL") for h in histories)
                summary["historical_review" if historical else "blocked"].append(key)
    return summary


def main():
    import argparse
    from pathlib import Path
    parser = argparse.ArgumentParser(allow_abbrev=False)
    parser.add_argument("--live", action="store_true")
    parser.add_argument("--reviewed-sha256")
    parser.add_argument("--signature")
    parser.add_argument("--run-id")
    parser.add_argument("--canary", choices=MODELS)
    parser.add_argument("--catalog", type=Path)
    parser.add_argument("--shadow", type=Path)
    parser.add_argument("--panel", type=Path)
    parser.add_argument("--fingerprint", action="store_true")
    flags = parser.parse_args()
    if sum(map(bool, (flags.catalog, flags.shadow, flags.panel, flags.fingerprint, flags.live))) > 1:
        raise Stop("mode_invalid")
    if flags.canary and not flags.live:
        raise Stop("live_flag_required")
    with isolated():
        # Reject UNC/device paths before even stat() on Windows.
        for path in (flags.catalog, flags.shadow, flags.panel):
            if path is not None and str(path).startswith(("//", "\\\\")):
                raise Stop("local_file_required")
        if flags.catalog:
            if flags.catalog.is_symlink() or not flags.catalog.is_file():
                raise Stop("catalog_file")
            with flags.catalog.open("rb") as handle:
                raw = handle.read(transport.MAX_BYTES+1)
            if len(raw) > transport.MAX_BYTES:
                raise Stop("catalog_size")
            return capabilities(parse(raw)["data"])
        if flags.panel:
            from panel import decide, MAX_INPUT
            if flags.panel.is_symlink() or not flags.panel.is_file():
                raise Stop("panel_file")
            with flags.panel.open("rb") as handle:
                return decide(handle.read(MAX_INPUT+1))
        if flags.shadow:
            from tasks import shadow
            if not flags.shadow.is_file() or flags.shadow.is_symlink():
                raise Stop("snapshot_invalid")
            with flags.shadow.open("rb") as handle:
                return shadow(handle.read(4097))
        if flags.fingerprint:
            return gate.fingerprint()
    return run(run_id=flags.run_id, live=flags.live, reviewed=flags.reviewed_sha256,
               signature=flags.signature, mode="canary" if flags.canary else "one-slot",
               model=flags.canary)


if __name__ == "__main__":
    try:
        print(json.dumps(main(), allow_nan=False))
    except Stop as exc:
        raise SystemExit(json.dumps(dict(error=exc.code, retry_after=exc.retry_after))) from None
    except Exception:
        raise SystemExit("input_invalid") from None
