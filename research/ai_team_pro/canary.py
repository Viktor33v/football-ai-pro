"""Future minimal contract probe. Independent hard stop for this release."""
from gateway import policy
from registry import MODELS
from transport import Stop

CANARY_ENABLED = False


def payload(model):
    if model not in MODELS:
        raise Stop("unknown_model")
    return dict(model=model, provider=policy(), temperature=0, max_tokens=64,
                messages=[dict(role="user", content='Return only JSON {"ok":true}.')],
                response_format={"type":"json_schema", "json_schema":{
                    "name":"canary", "strict":True, "schema":{"type":"object",
                    "properties":{"ok":{"type":"boolean"}}, "required":["ok"],
                    "additionalProperties":False}}})


def probe(gateway, model):
    if not CANARY_ENABLED:
        raise Stop("canary_locked")
    from gateway import evaluate_contract
    from benchmark import parse

    def verify(result):
        choices = evaluate_contract(result, model)
        if not isinstance(choices, list) or len(choices) != 1:
            raise Stop("canary_contract")
        choice = choices[0]
        value = parse(choice["message"]["content"])
        ok = (choice.get("finish_reason") == "stop" and type(value) is dict
              and set(value) == {"ok"} and value["ok"] is True)
        return dict(status="PASS" if ok else "FAIL", hits=int(ok), reason="ok" if ok else "values")

    return gateway.post("research", model, "canary", payload(model), verify)
