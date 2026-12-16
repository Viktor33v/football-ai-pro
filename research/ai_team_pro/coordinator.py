"""Sequential, opt-in OpenRouter benchmark. No retries or redirects."""
import base64
import json
import os
import re
import time
import urllib.request
from datetime import datetime, timezone
from decimal import Decimal
from urllib.error import HTTPError

from benchmark import PROMPT, parse, score, validate

MODELS = ("nvidia/nemotron-3-ultra-550b-a55b:free", "recursive/flint-v1.1:free",
          "google/gemma-4-31b-it:free")
BRANCH = "research/ai-team-pro"
LEDGER = ("https://api.github.com/repos/Viktor33v/football-ai-pro/"
          "contents/research/ai_team_pro/quota.json")
API = "https://openrouter.ai/api/v1"


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def request(url, token=None, body=None, method=None):
    headers = {"Content-Type": "application/json"}
    if token:
        headers["Authorization"] = "Bearer " + token
    data = None if body is None else json.dumps(body, allow_nan=False).encode()
    req = urllib.request.Request(url, data, headers, method=method)
    with urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect()).open(req, timeout=60) as response:
        return parse(response.read(16_000_000), parse_float=Decimal)


def today():
    return datetime.now(timezone.utc).date().isoformat()


def reserve():
    token = os.environ["GITHUB_TOKEN"]
    file = request(LEDGER + "?ref=research%2Fai-team-pro", token)
    counts = parse(base64.b64decode(file["content"]))
    if type(counts) is not dict or any(
            datetime.strptime(k, "%Y-%m-%d").date().isoformat() != k
            or type(v) is not int or not 0 <= v <= 32 for k, v in counts.items()):
        raise RuntimeError("invalid ledger")
    day = today()
    used = counts.get(day, 0)
    if type(used) is not int or not 0 <= used < 32:
        raise RuntimeError("quota unavailable")
    counts[day] = used + 1
    data = base64.b64encode((json.dumps(counts, sort_keys=True)+"\n").encode()).decode()
    # GitHub rejects stale blob SHAs. Never send a request after a failed write.
    result = request(LEDGER, token, dict(branch=BRANCH, sha=file["sha"], content=data,
                     message="[skip render] Reserve AI benchmark attempt"), "PUT")
    if (not result["commit"]["sha"] or today() != day
            or result["content"]["sha"] == file["sha"]):
        raise RuntimeError("reservation unconfirmed")


    print("Reserved", day, used+1, result["commit"]["sha"], flush=True)


def zero(value):
    return (type(value) in (int, float, str, Decimal)
            and re.fullmatch(r"0(?:[.]0+)?(?:[eE][+-]?[0-9]+)?", str(value)) is not None
            and Decimal(str(value)).is_zero())


def run():
    key = os.environ["OPENROUTER_API_KEY"]
    if not key.strip():
        raise ValueError("empty key")
    passed = 0
    for index, model in enumerate(MODELS):
        print("Checking", model, flush=True)
        reserve()
        catalog = request(API + "/models")["data"]
        for candidate in MODELS[index:]:
            entry, = [row for row in catalog if row["id"] == candidate]
            prices = entry["pricing"]
            if (not candidate.endswith(":free") or type(prices) is not dict
                    or not {"prompt", "completion"} <= prices.keys()
                    or not all(map(zero, prices.values()))):
                raise ValueError("unverified prices")
        print("Zero prices verified", *MODELS[index:], flush=True)
        body = dict(model=model, messages=[dict(role="user", content=PROMPT)],
                    max_tokens=4096, provider=dict(allow_fallbacks=False,
                    max_price=dict(prompt=0, completion=0, request=0)))
        reserve()
        start = time.monotonic()
        result = request(API + "/chat/completions", key, body)
        elapsed = time.monotonic() - start
        if ("error" in result or result["model"] != model
                or not zero(result["usage"]["cost"])):
            raise ValueError("unconfirmed response")
        choice, = result["choices"]
        answer = choice["message"]["content"]
        metrics = score(answer, choice["finish_reason"] == "stop")
        print(model, json.dumps(metrics), flush=True)
        try:
            if type(answer) is not str or choice["finish_reason"] != "stop":
                raise ValueError("invalid completion")
            validate(answer)
        except (ValueError, RecursionError):
            status = "FAIL"
        else:
            status = "PASS"
            passed += 1
        print(model, status, f"{elapsed:.3f}s cost=0")
    return passed == len(MODELS)


if __name__ == "__main__":
    import sys
    if sys.argv[1:] != ["--live"]:
        raise SystemExit("Use benchmark.py offline or explicitly select --live")
    try:
        success = run()
    except HTTPError as exc:
        raise SystemExit(f"Stopped: HTTP {exc.code}") from None
    except Exception as exc:
        raise SystemExit(f"Stopped: {type(exc).__name__}") from None
    raise SystemExit(0 if success else 1)
