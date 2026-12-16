"""One network operation per disposable process. No request data in argv or logs."""
import json
import os
import subprocess
import sys
import time
import urllib.request
from decimal import Decimal
from urllib.error import HTTPError

from benchmark import parse


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def bounded(command, payload, seconds=120):
    if not 0 < seconds <= 120:
        raise ValueError("deadline")
    end = time.monotonic() + seconds
    with subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                          stderr=subprocess.DEVNULL, env={}) as child:
        try:
            data, _ = child.communicate(payload, timeout=max(0, end-time.monotonic()))
        except subprocess.TimeoutExpired:
            child.kill()
            child.wait()
            raise TimeoutError("deadline") from None
        if time.monotonic() >= end:
            raise TimeoutError("deadline")
        if child.returncode:
            raise RuntimeError("transport failure")
        return data


def request(url, token=None, body=None, method=None):
    payload = json.dumps([url, token, body, method], allow_nan=False).encode()
    raw = bounded([sys.executable, os.path.abspath(__file__)], payload)
    code, data = raw.split(b"\n", 1)
    if code != b"200" and code != b"201":
        raise HTTPError(url, int(code), "HTTP failure", {}, None)
    return parse(data, parse_float=Decimal)


if __name__ == "__main__":
    url, token, body, method = json.load(sys.stdin)
    headers = {"Content-Type": "application/json"}
    if token:
        headers["Authorization"] = "Bearer " + token
    data = None if body is None else json.dumps(body, allow_nan=False).encode()
    req = urllib.request.Request(url, data, headers, method=method)
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect())
    try:
        with opener.open(req, timeout=120) as response:
            raw = response.read(16_000_001)
            if len(raw) > 16_000_000:
                raise ValueError("response size")
            sys.stdout.buffer.write(str(response.status).encode() + b"\n" + raw)
    except HTTPError as exc:
        print(exc.code)
