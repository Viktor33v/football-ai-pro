"""Sequential, opt-in OpenRouter benchmark. No retries or redirects."""
import base64
import json
import os
import re
import time
from transport import request
from datetime import datetime, timezone
from decimal import Decimal
from urllib.error import HTTPError

from benchmark import STAGES, diagnose, parse, schema

MODELS = ("nvidia/nemotron-3-ultra-550b-a55b:free", "recursive/flint-v1.1:free",
          "google/gemma-4-31b-it:free")
BRANCH = "research/ai-team-pro"
LEDGER = ("https://api.github.com/repos/Viktor33v/football-ai-pro/"
          "contents/research/ai_team_pro/quota.json")
API = "https://openrouter.ai/api/v1"


def today():
    return datetime.now(timezone.utc).date().isoformat()


class QuotaLimit(RuntimeError):
    pass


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
        raise QuotaLimit("quota unavailable")
    counts[day] = used + 1
    data = base64.b64encode((json.dumps(counts, sort_keys=True)+"\n").encode()).decode()
    # GitHub rejects stale blob SHAs. Never send a request after a failed write.
    result = request(LEDGER, token, dict(branch=BRANCH, sha=file["sha"], content=data,
                     message="[skip render] Reserve AI benchmark attempt"), "PUT")
    if (not result["commit"]["sha"] or today() != day
            or result["content"]["sha"] == file["sha"]):
        raise RuntimeError("reservation unconfirmed")

    print("Reserved", day, used+1, flush=True)


def zero(value):
    return (type(value) in (int, float, str, Decimal)
            and re.fullmatch(r"0(?:[.]0+)?(?:[eE][+-]?[0-9]+)?", str(value)) is not None
            and Decimal(str(value)).is_zero())


def capabilities(catalog):
    report = {}
    for model in MODELS:
        matches = [r for r in catalog if r.get("id") == model]
        params = matches[0].get("supported_parameters") if len(matches) == 1 else None
        known = type(params) is list and all(type(v) is str for v in params)
        report[model] = {key: (key in params if known else None)
                         for key in ("response_format", "structured_outputs")}
    return report


def check_prices(catalog):
    for model in MODELS:
        entry, = [row for row in catalog if row["id"] == model]
        prices = entry["pricing"]
        if (not model.endswith(":free") or type(prices) is not dict
                or not {"prompt", "completion"} <= prices.keys()
                or not all(map(zero, prices.values()))):
            raise ValueError("unverified prices")


def run():
    key = os.environ["OPENROUTER_API_KEY"]
    if not key.strip():
        raise ValueError("empty key")
    active = list(MODELS)
    for stage, (_, prompt, _) in enumerate(STAGES):
        passed = []
        for model in active:
            reserve()
            catalog = request(API + "/models")["data"]
            check_prices(catalog)
            support = capabilities(catalog)[model]
            if not all(support.values()):
                print(model, "NOT_EVALUATED", "schema_unconfirmed", support)
                continue
            body = dict(model=model, messages=[dict(role="user", content=prompt)],
                        response_format=schema(stage), max_tokens=4096,
                        provider=dict(allow_fallbacks=False, require_parameters=True,
                                      max_price=dict(prompt=0, completion=0, request=0)))
            reserve()
            start = time.monotonic()
            result = request(API + "/chat/completions", key, body)
            elapsed = time.monotonic() - start
            if ("error" in result or result["model"] != model
                    or not zero(result["usage"]["cost"])):
                raise ValueError("unconfirmed response")
            choices = result.get("choices")
            if type(choices) is not list or len(choices) != 1:
                print(model, "NOT_EVALUATED", "invalid_choices")
                continue
            metrics = diagnose(choices[0], stage)
            print(model, json.dumps(metrics), f"{elapsed:.3f}s cost=0", flush=True)
            if metrics["status"] == "PASS":
                passed.append(model)
        active = passed
    return len(active) == len(MODELS)


if __name__ == "__main__":
    import sys
    if len(sys.argv) == 3 and sys.argv[1] == "--catalog":
        from pathlib import Path
        try:
            rows = parse(Path(sys.argv[2]).read_bytes())["data"]
            print(json.dumps(capabilities(rows), indent=2))
        except Exception:
            raise SystemExit("Invalid catalog snapshot") from None
        raise SystemExit(0)
    if sys.argv[1:] != ["--live"]:
        raise SystemExit("Use benchmark.py offline or explicitly select --live")
    try:
        success = run()
    except QuotaLimit:
        raise SystemExit("NOT_EVALUATED LIMIT quota") from None
    except TimeoutError:
        raise SystemExit("NOT_EVALUATED LIMIT deadline") from None
    except HTTPError as exc:
        if exc.code == 429:
            raise SystemExit("NOT_EVALUATED LIMIT HTTP 429") from None
        raise SystemExit(f"Stopped: HTTP {exc.code}") from None
    except Exception as exc:
        raise SystemExit(f"Stopped: {type(exc).__name__}") from None
    raise SystemExit(0 if success else 1)
