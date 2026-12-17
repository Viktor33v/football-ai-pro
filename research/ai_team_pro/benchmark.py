"""Synthetic V0.2 fixture. Decimal odds, net return per unit stake."""
import json
import math
from decimal import Decimal, InvalidOperation
from numeric import distribution_inputs, finite


def poisson(rate, k):
    rate = distribution_inputs(rate, k)
    if not rate:
        return float(k == 0)
    if k > 150:
        return math.exp(-rate + k*math.log(rate) - math.lgamma(k+1))
    return math.exp(-rate) * rate**k / math.factorial(k)


def over(rate, line):
    line = finite(line, "invalid_line")
    if not 0 <= line < 10000:
        raise ValueError("invalid_line")
    first = math.floor(line)+1
    rate = distribution_inputs(rate, first)
    if first <= rate:
        return 1 - math.fsum(poisson(rate, k) for k in range(first))
    term = poisson(rate, first)
    terms = [term]
    k = first
    while term:
        k += 1
        term *= rate/k
        terms.append(term)
        if term <= 1e-17*terms[0]:
            break
    return math.fsum(terms)


def reference():
    h, a, rho = 1.6, 1.1, -0.05
    tau = {(0, 0): 1-h*a*rho, (0, 1): 1+h*rho,
           (1, 0): 1+a*rho, (1, 1): 1-rho}
    scores = {(i, j): poisson(h, i)*poisson(a, j)*tau.get((i, j), 1)
              for i in range(32) for j in range(32)}

    def prob(condition):
        return math.fsum(p for (i, j), p in scores.items() if condition(i, j))

    if abs(math.fsum(scores.values()) - 1) > 1e-14 or min(scores.values()) < 0:
        raise ArithmeticError("invalid score distribution")
    win = prob(lambda i, j: i > j)
    draw = prob(lambda i, j: i == j)
    loss = prob(lambda i, j: i < j)
    return dict(
        poisson_00=poisson(h, 0)*poisson(a, 0), dc_00=scores[0, 0],
        home=win, draw=draw, away=loss, btts=prob(lambda i, j: i*j > 0),
        home_minus1_win=prob(lambda i, j: i-j > 1),
        home_minus1_push=prob(lambda i, j: i-j == 1),
        home_minus1_loss=draw+loss, away_plus05=draw+loss,
        over25=prob(lambda i, j: i+j >= 3), under25=prob(lambda i, j: i+j <= 2),
        over2_push=prob(lambda i, j: i+j == 2),
        first_over05=over(1.15, .5), second_over05=over(1.55, .5),
        corners_over95=over(9.5, 9.5), cards_over35=over(3.2, 3.5),
        dnb_push=draw, dnb_fair=(1-draw)/win, dnb_ev=win*.8-loss)


def reject(*_):
    raise ValueError("nonfinite")


def unique(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("duplicate_key")
    return result


def parse(raw, *, parse_float=float):
    """One JSON boundary for the wire, model, snapshots and ledger."""
    def token_size(token):
        if len(token) > 512:
            reject()

    def number(token):
        token_size(token)
        try:
            precise = Decimal(token)
            if (not precise.is_finite() or abs(precise.adjusted()) > 1024
                    or not math.isfinite(float(precise))):
                reject()
            if parse_float is Decimal:
                return precise  # e.g. a nonzero price of 1e-400 must never become free
            value = float(precise)
            if value == 0 and precise != 0:
                reject()
            return value
        except InvalidOperation:
            raise ValueError("nonfinite") from None

    def integer(token):
        token_size(token)
        return int(token)

    def check(value, depth=0):
        if depth > 64:
            raise ValueError("json_depth")
        if type(value) is str:
            value.encode("utf-8")  # reject escaped lone surrogates too
        elif type(value) is dict:
            for key, item in value.items():
                check(key, depth+1)
                check(item, depth+1)
        elif type(value) is list:
            for item in value:
                check(item, depth+1)

    if type(raw) is bytes:
        raw = raw.decode("utf-8")
    if type(raw) is not str:
        raise ValueError("invalid_json")
    try:
        result = json.loads(raw, parse_float=number, parse_int=integer,
                            parse_constant=reject, object_pairs_hook=unique)
        check(result)
        return result
    except RecursionError:
        raise ValueError("json_depth") from None


TOLERANCE = 5e-7


def identities(x):
    return (
        x['home'] + x['away'] + x['draw'] - 1,
        x['over25'] + x['under25'] - 1,
        x['home_minus1_win'] + x['home_minus1_push'] - x['home'],
        x['away_plus05'] + x['home'] - 1,
        x['dnb_fair'] * x['home'] + x['draw'] - 1,
        .8*x['home'] - x['away'] - x['dnb_ev'],
        x['draw'] - x['dnb_push'],
        x['away_plus05'] - x['home_minus1_loss'],
    )


def validate(raw):
    expected = reference()
    x = parse(raw)
    if type(x) is not dict or x.keys() != expected.keys():
        raise ValueError("schema")
    for key, target in expected.items():
        v = x[key]
        if (type(v) not in (float, int) or not -10 <= v <= 10
                or not math.isfinite(v) or abs(v-target) > TOLERANCE):
            raise ValueError(key)
    if any(abs(v) > TOLERANCE for v in identities(x)):
        raise ValueError("inconsistent markets")


PROMPT = """Only a flat JSON object with these exact numeric keys, 9 decimal places:
""" + ", ".join(reference()) + """
Independent Poisson home 1.6 away 1.1. poisson_00 is uncorrected.
For all full match markets use Dixon-Coles rho=-0.05, dc_00 corrected.
home/draw/away are 1X2. BTTS yes. Asian handicaps home -1 and away +0.5
(win probability). over25/under25 mean 2.5 goals, over2_push exactly 2.
Home DNB at 1.80, draw refunds stake. Give push probability, fair decimal
odds and expected net profit per unit. Separate Poisson totals for first
and second half (rates 1.15, 1.55, over 0.5 each), corners (9.5 over 9.5)
and cards (3.2 over 3.5). Probabilities in [0,1]. No code or prose."""


if __name__ == "__main__":
    print(json.dumps(reference(), indent=2))


STAGES = (
    ("math", """Return only numeric JSON with nine decimal places.
sum: 17+25. product: 7*8. ratio: 3/8. fair: reciprocal of 0.625.
ev: expected net profit on a unit stake with decimal odds 1.80,
win probability .45, refund .25 and loss .30.""",
     dict(sum=17+25, product=7*8, ratio=3/8, fair=1/.625, ev=.45*.8-.30)),
    ("full", PROMPT, reference()),
)


def schema(stage):
    name, _, fields = STAGES[stage]
    return dict(type="json_schema", json_schema=dict(name=name, strict=True, schema={
        "type": "object", "properties": {k: {"type": "number"} for k in fields},
        "required": list(fields), "additionalProperties": False}))


def diagnose(choice, stage=1):
    """Only fixed labels, known field names and counts may leave this function."""
    name, _, fields = STAGES[stage]
    if type(choice) is not dict:
        choice = {}
    msg = choice.get("message")
    msg = msg if type(msg) is dict else {}
    raw = msg.get("content")
    finish = choice.get("finish_reason")
    if finish not in ("stop", "length", "error", "content_filter", "tool_calls", None):
        finish = "unknown"
    out = dict(stage=name, finish_reason=finish, has_content="content" in msg,
               has_reasoning=any(bool(msg.get(k)) for k in ("reasoning", "reasoning_details")),
               chars=len(raw) if type(raw) is str else 0, structure="unknown",
               status="NOT_EVALUATED", hits=None, identities=None, format_ok=False)

    def fail(category, reason):
        return dict(out, category=category, reason=reason)

    if type(raw) is str and raw.strip():
        out["structure"] = {"{": "object_prefix", "[": "array_prefix"}.get(raw.lstrip()[0], "text")
    if finish == "length":
        return fail("LIMIT", "max_tokens")
    if raw is None or (type(raw) is str and not raw.strip()):
        return fail("EMPTY", "empty_content" if "content" in msg else "missing_content")
    if finish != "stop":
        return fail("FORMAT", "unfinished")
    if type(raw) is not str:
        return fail("FORMAT", "content_type")
    if raw.strip().startswith("```"):
        return fail("FORMAT", "markdown")
    try:
        x = parse(raw)
    except json.JSONDecodeError as exc:
        cut = exc.pos >= len(raw.rstrip()) or exc.msg.startswith("Unterminated")
        return fail("FORMAT", "truncated_json" if cut else "invalid_json")
    except (ValueError, RecursionError) as exc:
        return fail("FORMAT", str(exc) if str(exc) in ("duplicate_key", "nonfinite") else "invalid_json")
    out["structure"] = {dict: "object", list: "array"}.get(type(x), "scalar")
    if type(x) is not dict:
        return fail("FORMAT", "not_object")
    out.update(field_count=len(x), missing=sorted(fields.keys()-x.keys()),
               unexpected_count=len(x.keys()-fields.keys()))
    if out["missing"] or out["unexpected_count"]:
        return fail("FORMAT", "field_set")
    for key in fields:
        v = x[key]
        if type(v) not in (int, float):
            return fail("FORMAT", "wrong_type_" + key)
        if type(v) is float and not math.isfinite(v):
            return fail("FORMAT", "nonfinite")
    wrong = [k for k, v in fields.items() if abs(x[k]) > 1e100 or abs(x[k]-v) > TOLERANCE]
    out.update(format_ok=True, wrong=wrong)
    out["hits"] = len(fields)-len(wrong)
    if stage == 1 and all(abs(v) <= 1e100 for v in x.values()):
        out["identities"] = sum(abs(v) <= TOLERANCE for v in identities(x))
        if not wrong and out["identities"] != 8:
            return dict(out, status="FAIL", category="ARITHMETIC", reason="inconsistent")
    return dict(out, status="FAIL" if wrong else "PASS",
                category="ARITHMETIC" if wrong else "OK", reason="values" if wrong else "ok")


def score(answer, finished):
    return diagnose(dict(message=dict(content=answer), finish_reason="stop" if finished else None))
