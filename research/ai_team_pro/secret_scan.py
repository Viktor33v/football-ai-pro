"""Offline static checks. Emit rule names and counts, never matched values."""
from pathlib import Path
import re
import sys

RULES = {
    "service_key": r"(?i)\b(?:sk-(?:or-v1-|ant-|proj-)?[a-z0-9_-]{16,}|gh[pours]_[a-z0-9_]{16,}|github_pat_[a-z0-9_]{16,}|AKIA[A-Z0-9]{16}|xox[baprs]-[a-z0-9-]{10,}|\d{6,12}:[\w-]{30,})",
    "jwt": r"\beyJ[\w-]+\.[\w-]+\.[\w-]+",
    "authorization": r"(?i)\b(?:bearer|basic)\s+[a-z0-9._~+/-]{8,}",
    "private_key": r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----",
    "url": r"(?i)(?:[a-z]+://[^/\s]+:[^/\s]+@|[?&](?:token|key|password|api_key)=[^\s&]{4,})",
    "literal": r"""(?i)\b[\w-]*(?:api[_-]?key|token|passw(?:or)?d|secret|credential)["']?\s*[:=]\s*["'][^"'\n]+["']""",
}


def scan(name, data):
    if re.search(r"(?i)(?:^|/)(?:\.env(?:\..*)?|\.netrc|id_rsa|.*\.(?:key|pem|pfx|p12)|credentials\.json)$", name):
        return ["credential_file"]
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        return ["binary"]
    return [label for label, rule in RULES.items() if re.search(rule, text)]


if __name__ == "__main__":
    here = Path(__file__).resolve().parent
    workflow = here.parents[1]/".github/workflows/ai-team-api-test.yml"
    paths = [p for p in here.rglob("*") if p.is_file()
             and not {"__pycache__", ".venv", ".git"} & set(p.parts)]
    paths.append(workflow)
    issues = [rule for p in paths for rule in scan(p.as_posix(), p.read_bytes())]
    print(len(paths), "files checked,", len(issues), "findings", sorted(set(issues)))
    sys.exit(bool(issues))
