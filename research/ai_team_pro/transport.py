"""V0.9 v3 fixed HTTPS operations with independent parent and worker authorization."""
import http.client
import json
import os
import re
import ssl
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


class Stop(RuntimeError):
    def __init__(self, code, retry_after=None):
        self.code = code
        self.retry_after = retry_after
        super().__init__(code)


def today():
    return datetime.now(timezone.utc).date().isoformat()


def remaining(end):
    if type(end) not in (int, float) or not 0 < end <= 1e100:
        raise Stop("deadline")
    left = end - time.monotonic()
    if not 0 < left <= 120:
        raise Stop("deadline")
    return left


def credential(name, value):
    # Reject control characters, placeholders and credentials for a different host.
    pattern = {"GITHUB_TOKEN": r"github_pat_[A-Za-z0-9_]{40,240}",
               "OPENROUTER_API_KEY": r"sk-or-v1-[a-fA-F0-9]{64}"}
    if name not in pattern or type(value) is not str or not re.fullmatch(pattern[name], value):
        raise Stop("credential_invalid")
    return value


def preflight(source):
    return {name: credential(name, source.get(name))
            for name in ("GITHUB_TOKEN", "OPENROUTER_API_KEY")}


def retry_seconds(value):
    if type(value) is not str or not value or len(value) > 128:
        return None
    try:
        n = int(value) if value.isascii() and value.isdigit() else int(
            parsedate_to_datetime(value).timestamp() - time.time())
        return max(0, min(n, 86400))
    except (ValueError, TypeError, OverflowError, OSError, IndexError):
        return None


def decode(raw):
    try:
        if type(raw) is not bytes or len(raw) > MAX_BYTES:
            raise ValueError
        return parse(raw, parse_float=Decimal)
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
        except BaseException as exc:
            # Do not leave an in-flight child behind on alarm or cancellation.
            child.kill()
            child.wait()
            if isinstance(exc, subprocess.TimeoutExpired):
                raise Stop("deadline") from None
            raise
        remaining(end)
        if child.returncode:
            raise Stop("worker_failed")
        return data


def read_response(response, op, end):
    service = "github" if ROUTES[op][0] == GITHUB else "router"
    status = response.status
    if type(status) is not int or not 100 <= status <= 599:
        raise Stop("http_invalid")
    if status == 429:
        raise Stop(service + "_429", retry_seconds(response.getheader("Retry-After")))
    if status == 409 and op == "write":
        raise Stop("cas_conflict")
    if 300 <= status < 400:
        raise Stop(service + "_redirect")
    if status != 200:
        raise Stop(service + "_http_" + str(status), retry_seconds(response.getheader("Retry-After")))
    remaining(end)
    length = response.getheader("Content-Length")
    transfer = response.getheader("Transfer-Encoding")
    if length is None and transfer is None:
        raise Stop("http_framing")  # EOF alone cannot distinguish truncation
    if transfer is not None and (transfer.lower() != "chunked" or length is not None):
        raise Stop("http_framing")
    if length is not None:
        if not re.fullmatch("[0-9]{1,20}", length):
            raise Stop("http_framing")
        length = int(length)
        if length > MAX_BYTES:
            raise Stop("response_size")
    raw = response.read(MAX_BYTES + 1)
    remaining(end)
    if len(raw) > MAX_BYTES:
        raise Stop("response_size")
    # HTTPResponse.read(n) can silently return a valid-looking prefix on EOF.
    if length is not None and len(raw) != length:
        raise Stop("http_incomplete")
    return raw


def require_access(approval, end):
    # Never trust a flag, cached approval result, callable identity or the parent
    # process. Recheck all evidence in the process which opens the socket.
    import gate
    if approval is None:
        approval = (False, "one-slot", None, None)
    if type(approval) not in (tuple, list) or len(approval) != 4:
        raise Stop("approval_invalid")
    gate.authorize(*approval, end)
    remaining(end)


def exchange(op, body, credentials, end, day, *, approval=None):
    # HTTPSConnection never follows redirects. No URL, scheme or port from input.
    if op not in ROUTES:
        raise Stop("route_denied")
    require_access(approval, end)
    host, method, path, name = ROUTES[op]
    headers = {"Content-Type": "application/json", "Cache-Control": "no-cache",
               "User-Agent": "AI-Team-Pro/0.9-v3", "Accept": "application/json"}
    if host == GITHUB:
        headers["Accept"] = "application/vnd.github+json"
        headers["X-GitHub-Api-Version"] = "2026-03-10"
    if name:
        if set(credentials) != {name}:
            raise Stop("credential_scope")
        headers["Authorization"] = "Bearer " + credential(name, credentials[name])
    elif credentials:
        raise Stop("credential_scope")
    if op == "write" and (not isinstance(body, dict) or body.get("branch") != BRANCH):
        raise Stop("branch_denied")
    data = None if body is None else json.dumps(body, allow_nan=False).encode()
    context = ssl.create_default_context()
    if not context.check_hostname or context.verify_mode != ssl.CERT_REQUIRED:
        raise Stop("tls_policy")
    conn = http.client.HTTPSConnection(host, timeout=remaining(end), context=context)
    try:
        conn.connect()
        conn.sock.settimeout(remaining(end))
        if op == "chat" and day != today():
            raise Stop("utc_changed")
        conn.request(method, path, data, headers)
        conn.sock.settimeout(remaining(end))
        with conn.getresponse() as response:
            return read_response(response, op, end)
    except TimeoutError:
        raise Stop("deadline") from None
    except (http.client.IncompleteRead, http.client.RemoteDisconnected):
        raise Stop("http_incomplete") from None
    except http.client.HTTPException:
        raise Stop("http_invalid") from None
    finally:
        conn.close()


def worker():
    try:
        op, body, credentials, end, day, approval = parse(sys.stdin.buffer.read())
        raw = exchange(op, body, credentials, end, day, approval=approval)
        remaining(end)
        sys.stdout.buffer.write(b"OK\n" + raw)
    except Stop as exc:
        print(json.dumps([exc.code, exc.retry_after]))
    except ssl.SSLCertVerificationError:
        print('["tls_certificate", null]')
    except TimeoutError:
        print('["deadline", null]')
    except Exception:
        print('["transport_failed", null]')


def worker_error(raw, op):
    """Only trusted fixed diagnostics may cross the child-process boundary."""
    try:
        data = decode(raw)
    except Stop:
        raise Stop("worker_protocol") from None
    if type(data) is not list or len(data) != 2:
        raise Stop("worker_protocol")
    code, seconds = data
    service = "github" if ROUTES[op][0] == GITHUB else "router"
    allowed = {"route_denied", "live_locked", "credential_scope", "credential_invalid",
               "live_flag_required", "canary_locked", "mode_invalid", "review_mismatch",
               "approval_invalid", "approval_missing", "code_symlink", "code_missing",
               "branch_denied", "tls_policy", "utc_changed", "deadline", "response_size",
               "tls_certificate", "transport_failed", "http_invalid", "http_framing",
               "http_incomplete", service+"_429", service+"_redirect"}
    if op == "write":
        allowed.add("cas_conflict")
    if (type(code) is not str or (code not in allowed and not re.fullmatch(service+r"_http_[1-5][0-9]{2}", code))
            or (seconds is not None and (type(seconds) is not int or not 0 <= seconds <= 86400))):
        raise Stop("worker_protocol")
    raise Stop(code, seconds)


def request(op, end, body=None, day=None, *, source=None, approval=None):
    if op not in ROUTES:
        raise Stop("route_denied")
    require_access(approval, end)
    name = ROUTES[op][3]
    if source is None:
        raise Stop("approval_missing")
    remaining(end)
    credentials = {name: credential(name, source.get(name))} if name else {}
    payload = json.dumps([op, body, credentials, end, day, approval], allow_nan=False).encode()
    cmd = [sys.executable, "-I", "-B", "-S", "-c",
           "import sys; sys.path.insert(0,sys.argv[1]); import transport; transport.worker()",
           str(Path(__file__).resolve().parent)]
    raw = bounded(cmd, payload, end)
    remaining(end)
    if not raw.startswith(b"OK\n"):
        worker_error(raw, op)
    result = decode(raw[3:])
    remaining(end)
    return result


if __name__ == "__main__":
    # A CLI worker must share the same Stop class as gate.
    sys.modules["transport"] = sys.modules[__name__]
    worker()
