"""Single path for all metered requests. No bot clients and no caller-supplied URLs."""
from functools import partial
import json
import time
import re
from decimal import Decimal

from registry import MODELS, slot_id
from transport import Stop, preflight, remaining, request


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


def provider_error(row):
    if "error" in row:
        error = row["error"]
        if type(error) is dict and error.get("code") in (429, "429"):
            raise Stop("router_429")
        raise Stop("provider_error")


def evaluate_contract(result, model):
    if type(result) is not dict:
        raise Stop("response_invalid")
    provider_error(result)
    choices = result.get("choices")
    if type(choices) is list:
        for choice in choices:
            if type(choice) is dict:
                provider_error(choice)
                if type(choice.get("message")) is dict:
                    provider_error(choice["message"])
    usage = result.get("usage")
    if type(usage) is not dict or not zero(usage.get("cost")):
        raise Stop("cost_unconfirmed")
    if usage.get("is_byok") is not False:
        raise Stop("byok_unconfirmed")
    if result.get("model") != model:
        raise Stop("model_mismatch")
    if type(choices) is not list or len(choices) != 1 or type(choices[0]) is not dict:
        raise Stop("invalid_choices")
    choice = choices[0]
    msg = choice.get("message")
    if type(msg) is not dict:
        raise Stop("missing_message")
    if choice.get("finish_reason") not in ("stop", "length"):
        raise Stop("unfinished")
    if type(msg.get("content")) is not str or not msg["content"].strip():
        raise Stop("empty_content")
    return choices


def client(credentials, wire=request):
    values = preflight(credentials)
    if wire is request:
        return partial(request, source=values)
    return wire


class Gateway:
    def __init__(self, ledger, send, credentials, *, one_slot=True):
        self.ledger = ledger
        self.send = client(credentials, send)
        self.one_slot = one_slot
        self.used = 0
        self.params = None

    def prepare(self, active):
        if self.params is not None:
            return self.params.copy()
        if not active:
            return {}
        remaining(self.ledger.end)
        response = self.send("catalog", self.ledger.end)
        remaining(self.ledger.end)
        if type(response) is not dict:
            raise Stop("catalog_invalid")
        provider_error(response)
        rows = response.get("data")
        check_prices(rows, active)
        support = capabilities(rows)
        self.params = {row["id"]: tuple(row["supported_parameters"]) for row in rows
                       if row.get("id") in active and all(support[row["id"]].values())}
        return self.params.copy()

    def post(self, product, model, stage, body, evaluate):
        end = self.ledger.end
        remaining(end)
        if self.one_slot and self.used:
            raise Stop("slot_limit")
        key = slot_id(model, stage, product)
        allowed = {"model","messages","provider","temperature","max_tokens","response_format",
                   "reasoning","seed"}
        if (type(body) is not dict or model not in MODELS or body.get("model") != model
                or not set(body) <= allowed or body.get("provider") != policy()
                or body["provider"]["allow_fallbacks"] is not False
                or body["provider"]["require_parameters"] is not True):
            raise Stop("routing_policy")
        if not self.params or model not in self.params:
            raise Stop("catalog_required")
        try:
            # Freeze and validate the exact payload before committing a debit.
            body = json.loads(json.dumps(body, allow_nan=False))
        except (TypeError, ValueError, RecursionError):
            raise Stop("payload_invalid") from None
        remaining(end)
        self.used += 1
        day = self.ledger.reserve(key)
        remaining(end)
        if self.ledger.clock() != day:
            raise Stop("utc_changed")
        remaining(end)
        start = time.monotonic()
        result = self.send("chat", end, body, day)
        remaining(end)
        elapsed = round(time.monotonic()-start, 3)
        evaluate_contract(result, model)
        metrics = evaluate(result)
        remaining(end)
        self.ledger.finish(key, metrics)
        return dict(metrics, model=model, seconds=elapsed)


def policy():
    return dict(allow_fallbacks=False, require_parameters=True,
                max_price=dict(prompt="0", completion="0", request="0"))
