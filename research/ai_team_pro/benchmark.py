"""Synthetic V0.2 fixture. Decimal odds, net return per unit stake."""
import json
import math


def poisson(rate, k):
    return math.exp(-rate) * rate**k / math.factorial(k)


def over(rate, line):
    return 1 - math.fsum(poisson(rate, k) for k in range(int(line) + 1))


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
    raise ValueError("invalid JSON number or duplicate key")


def unique(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        reject()
    return result


def parse(raw, **options):
    return json.loads(raw, parse_constant=reject, object_pairs_hook=unique, **options)


def validate(raw):
    expected = reference()
    x = parse(raw)
    if type(x) is not dict or x.keys() != expected.keys():
        raise ValueError("schema")
    for key, target in expected.items():
        v = x[key]
        if (type(v) not in (float, int) or not -10 <= v <= 10
                or not math.isfinite(v) or abs(v-target) > 5e-7):
            raise ValueError(key)
    checks = [
        x['home']+x['away']+x['draw']-1,
        x['over25']+x['under25']-1,
        x['home_minus1_win']+x['home_minus1_push']-x['home'],
        x['away_plus05']+x['home']-1,
        x['dnb_fair']*x['home']+x['draw']-1,
        .8*x['home']-x['away']-x['dnb_ev']]
    if (x['draw'] != x['dnb_push'] or x['away_plus05'] != x['home_minus1_loss']
            or max(map(abs, checks)) > 5e-7):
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


def score(answer, finished):
    """Report only trusted names and metrics, never model-supplied text."""
    expected = reference()
    try:
        x = parse(answer, parse_float=float) if type(answer) is str else {}
    except (ValueError, RecursionError):
        x = {}
    if type(x) is not dict:
        x = {}
    valid = {k: x[k] for k in expected if type(x.get(k)) in (int, float)
             and -10 <= x[k] <= 10 and math.isfinite(x[k])}
    hits = [k for k, v in valid.items() if abs(v-expected[k]) <= 5e-7]
    consistent = 0
    if len(valid) == len(expected):
        checks = [
            x['home']+x['away']+x['draw']-1,
            x['over25']+x['under25']-1,
            x['home_minus1_win']+x['home_minus1_push']-x['home'],
            x['away_plus05']+x['home']-1,
            x['dnb_fair']*x['home']+x['draw']-1,
            .8*x['home']-x['away']-x['dnb_ev'],
            x['draw']-x['dnb_push'],
            x['away_plus05']-x['home_minus1_loss']]
        consistent = sum(abs(v) <= 5e-7 for v in checks)
    return dict(hits=len(hits), correct=hits, identities=consistent,
                format_ok=finished and x.keys() == expected.keys() == valid.keys())
