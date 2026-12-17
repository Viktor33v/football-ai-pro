"""V0.5 offline gate. Only fixed HTTPS operations, no ambient proxy or redirects."""
import http.client
import json
import os
import subprocess
import sys
import time
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from email.utils import parsedate_to_datetime
from pathlib import Path

from benchmark import parse

BRANCH = "research/ai-team-pro"
PATH = "/repos/Viktor33v/football-ai-pro/contents/research/ai_team_pro/state/ledger.json"
GITHUB = "api.github.com"
ROUTER = "openrouter.ai"
ROUTES = {
    "read": (GITHUB, "GET", PATH + "?ref=research%2Fai-team-pro", "GITHUB_TOKEN"),
    "write": (GITHUB, "PUT", PATH, "GITHUB_TOKEN"),
    "catalog": (ROUTER, "GET", "/api/v1/models", None),
    "chat": (ROUTER, "POST", "/api/v1/chat/completions", "OPENROUTER_API_KEY"),
}
MAX_BYTES = 16_000_000
LIVE_ENABLED = False


class Stop(RuntimeError):
    def __init__(self, code, retry_after=None):
        self.code = code
        self.retry_after = retry_after
        super().__init__(code)


def valid_credential(value):
    # Reject empty or header-unsafe values locally. No claim about provider validity.
    return (type(value) is str and bool(value)
            and all(33 <= ord(ch) <= 126 for ch in value))


def preflight():
    """Default transport must have both credentials before any ledger I/O."""
    if not LIVE_ENABLED:
        raise Stop("live_locked")
    if not all(valid_credential(os.environ.get(name, ""))
               for name in ("GITHUB_TOKEN", "OPENROUTER_API_KEY")):
        raise Stop("credential_scope")


def today():
    return datetime.now(timezone.utc).date().isoformat()


def remaining(end):
    left = end - time.monotonic()
    if not 0 < left <= 120:
        raise Stop("deadline")
    return left


def retry_seconds(value):
    if not value:
        return None
    try:
        n = int(value) if value.isascii() and value.isdigit() else int(
            parsedate_to_datetime(value).timestamp() - time.time())
        return max(0, min(n, 86400))
    except (ValueError, TypeError, OverflowError, OSError):
        return None


def decode(raw):
    try:
        return parse(raw.decode("utf-8"), parse_float=Decimal)
    except (ValueError, InvalidOperation, RecursionError):
        raise Stop("invalid_json") from None


def bounded(command, payload, end):
    # The worker gets only the selected credential on stdin. No environment keys.
    env = {k: os.environ[k] for k in ("SystemRoot", "WINDIR") if k in os.environ}
    remaining(end)
    with subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                          stderr=subprocess.DEVNULL, env=env) as child:
        try:
            data, _ = child.communicate(payload, timeout=remaining(end))
        except (subprocess.TimeoutExpired, Stop):
            child.kill()
            child.wait()
            raise Stop("deadline") from None
        remaining(end)
        if child.returncode:
            raise Stop("worker_failed")
        return data


def exchange(op, body, credentials, end, day):
    # HTTPSConnection never follows redirects. No URL, scheme or port from input.
    if op not in ROUTES:
        raise Stop("route_denied")
    if not LIVE_ENABLED:
        raise Stop("live_locked")
    host, method, path, name = ROUTES[op]
    headers = {"Content-Type": "application/json", "Cache-Control": "no-cache",
               "User-Agent": "AI-TEAM-PRO-research/0.5", "Accept": "application/json"}
    if host == GITHUB:
        headers.update({"Accept": "application/vnd.github+json",
                        "X-GitHub-Api-Version": "2022-11-28"})
    if name:
        if set(credentials) != {name} or not valid_credential(credentials[name]):
            raise Stop("credential_scope")
        headers["Authorization"] = "Bearer " + credentials[name]
    elif credentials:
        raise Stop("credential_scope")
    if op == "write" and (not isinstance(body, dict) or body.get("branch") != BRANCH):
        raise Stop("branch_denied")
    data = None if body is None else json.dumps(body, allow_nan=False).encode()
    conn = http.client.HTTPSConnection(host, timeout=remaining(end))
    try:
        conn.connect()
        remaining(end)
        if op == "chat" and day != today():
            raise Stop("utc_changed")
        conn.request(method, path, data, headers)
        response = conn.getresponse()
        status = response.status
        service = "github" if host == GITHUB else "router"
        if status == 429:
            raise Stop(service + "_429", retry_seconds(response.getheader("Retry-After")))
        if status == 409 and op == "write":
            raise Stop("cas_conflict")
        if 300 <= status < 400:
            raise Stop(service + "_redirect")
        if status != 200:
            raise Stop(service + "_http_" + str(status))
        raw = response.read(MAX_BYTES + 1)
        if len(raw) > MAX_BYTES:
            raise Stop("response_size")
        remaining(end)
        return raw
    finally:
        conn.close()


def worker():
    try:
        op, body, credentials, end, day = json.load(sys.stdin)
        if not LIVE_ENABLED:
            raise Stop("live_locked")
        raw = exchange(op, body, credentials, end, day)
        sys.stdout.buffer.write(b"OK\n" + raw)
    except Stop as exc:
        print(json.dumps([exc.code, exc.retry_after]))
    except Exception:
        print('["transport_failed", null]')


def request(op, end, body=None, day=None):
    if op not in ROUTES:
        raise Stop("route_denied")
    if not LIVE_ENABLED:
        raise Stop("live_locked")
    name = ROUTES[op][3]
    credentials = {name: os.environ.get(name, "")} if name else {}
    if name and not valid_credential(credentials[name]):
        raise Stop("credential_scope")
    payload = json.dumps([op, body, credentials, end, day], allow_nan=False).encode()
    cmd = [sys.executable, "-B", "-S", str(Path(__file__).resolve())]
    raw = bounded(cmd, payload, end)
    if not raw.startswith(b"OK\n"):
        code, seconds = decode(raw)
        raise Stop(code, seconds)
    result = decode(raw[3:])
    remaining(end)
    return result


if __name__ == "__main__":
    worker()
