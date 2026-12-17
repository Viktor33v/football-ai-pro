"""Read-only local audit of one complete Git ancestry. Never print values or paths."""
from collections import Counter
import json
from pathlib import Path
import re
import subprocess
import sys

# Separate from the working-tree scanner. Scan binary content as bytes too.
PATTERNS = {
    "key": rb"(?:sk-(?:or-v1-|ant-|proj-)?[a-zA-Z0-9_-]{16,}|gh[pousr]_[a-zA-Z0-9_]{16,}|github_pat_[a-zA-Z0-9_]{16,}|glpat-[\w-]{12,}|(?:AKIA|ASIA)[A-Z0-9]{16}|AIza[\w-]{30,}|xox[baprs]-[\w-]{10,}|sk_live_[a-zA-Z0-9]{12,})",
    "telegram": rb"\b[0-9]{6,12}:[\w-]{30,}",
    "jwt": rb"eyJ[\w-]{6,}\.[\w-]+\.[\w-]{8,}",
    "private": rb"-----BEGIN (?:[A-Z0-9 ]+ )?PRIVATE KEY(?:-----| BLOCK)",
    "header": rb"(?i:\b(?:bearer|basic)\s+[a-z0-9._~+/-]{8,})",
    "embedded": rb"(?i:(?:https?|ssh|postgres(?:ql)?|mysql|redis)://[^/\s:@]{1,128}:[^/\s@]{1,256}@|[?&](?:token|password|api_key|access_token|signature)=[^\s&]{6,})",
    "literal": rb"""(?i:(?:api[_-]?key|token|passw(?:or)?d|secret|credential|access_key|auth_key)["']?\s*[:=]\s*["'][^"'\r\n]{6,}["'])""",
    "sensitive_name": rb"(?:^|/)(?:\.env(?:\..*)?|\.netrc|credentials\.json|id_rsa|[^/]*\.(?:pem|pfx|p12|key))$",
}
RULES = {k:re.compile(v) for k,v in PATTERNS.items()}


def inspect(data, name=False):
    return [k for k, rule in RULES.items() if (k != "sensitive_name" or name) and rule.search(data)]


def scan(repo, revision):
    git = ["git", "--no-replace-objects", "-C", str(Path(repo).resolve())]
    def read(*args):
        return subprocess.check_output(git+list(args), stderr=subprocess.DEVNULL).strip()

    if read("rev-parse", "--is-shallow-repository") != b"false":
        raise ValueError("shallow")
    if not re.fullmatch("[0-9a-f]{40}", revision):
        raise ValueError("revision")
    ids = read("rev-list", "--objects", "--no-object-names", revision).splitlines()
    totals, findings = Counter(), Counter()
    size = 0
    with subprocess.Popen(git+["cat-file","--batch"], stdin=subprocess.PIPE,
                          stdout=subprocess.PIPE, stderr=subprocess.DEVNULL) as proc:
        for oid in ids:
            proc.stdin.write(oid+b"\n")
            proc.stdin.flush()
            digest, kind, length = proc.stdout.readline().split()
            if digest != oid or kind not in (b"blob", b"tree", b"commit"):
                raise ValueError("object")
            data = proc.stdout.read(int(length))
            if len(data) != int(length) or proc.stdout.read(1) != b"\n":
                raise ValueError("truncated")
            totals[kind.decode()] += 1
            if kind == b"tree":
                offset = 0
                while offset < len(data):
                    end = data.index(b"\0", offset)
                    name = data[offset:end].split(b" ",1)[1]
                    findings.update(inspect(name, name=True))
                    offset = end + 21
            else:
                size += len(data)
                findings.update(inspect(data))
        proc.stdin.close()
        if proc.wait() or totals["commit"] != int(read("rev-list","--count",revision)):
            raise ValueError("incomplete")
    return dict(tip=revision, counts=dict(totals), bytes_scanned=size, flags=dict(findings))


if __name__ == "__main__":
    try:
        result = scan(*sys.argv[1:])
    except Exception:
        raise SystemExit("history_scan_incomplete") from None
    print(json.dumps(result, sort_keys=True))
    sys.exit(bool(result["flags"]))
