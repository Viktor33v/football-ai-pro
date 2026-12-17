"""One authority for both the parent and the isolated HTTPS worker."""
import hashlib
import hmac
import json
from pathlib import Path
import re
import subprocess
import os

from transport import Stop, remaining, today

ROOT = Path(__file__).resolve().parent
APPROVER_PEM = b""
BUDGET_VERIFIED = False
LIVE_ENABLED = False


def fingerprint(root=ROOT):
    h = hashlib.sha256()
    if root.is_symlink():
        raise Stop("code_symlink")
    files = {p.name:p for pattern in ("*.py", "*.example.json", "requirements.txt", ".python-version")
             for p in root.glob(pattern)}
    if root == ROOT:
        files[".github/workflows/ai-team-api-test.yml"] = root.parents[1]/".github/workflows/ai-team-api-test.yml"
    for name, path in sorted(files.items()):
        if path.is_symlink():
            raise Stop("code_symlink")
        if not path.is_file():
            raise Stop("code_missing")
        h.update(name.encode() + b"\0" + hashlib.sha256(path.read_bytes()).digest())
    return h.hexdigest()


def authorize(live, mode, reviewed, signature, end):
    if live is not True:
        raise Stop("live_flag_required")
    remaining(end)
    if mode == "canary":
        raise Stop("canary_locked")
    if mode != "one-slot":
        raise Stop("mode_invalid")
    digest = fingerprint()
    if type(reviewed) is not str or not re.fullmatch("[0-9a-f]{64}", reviewed) or not hmac.compare_digest(digest, reviewed):
        raise Stop("review_mismatch")
    if not signature or not APPROVER_PEM:
        raise Stop("approval_missing")
    path = Path(signature)
    if path.is_symlink() or not path.is_file() or not 0 < path.stat().st_size <= 8192:
        raise Stop("approval_invalid")
    # A separate reviewer must sign the code identity, mode and UTC date.
    day = today()
    statement = json.dumps(["AI_TEAM_PRO_V09_V3", digest, mode, day], separators=(",", ":")).encode()
    import tempfile
    with tempfile.TemporaryDirectory() as folder:
        key = Path(folder, "reviewer.pem")
        key.write_bytes(APPROVER_PEM)
        try:
            result = subprocess.run(["openssl", "dgst", "-sha256", "-verify", str(key),
                                     "-signature", str(signature)], input=statement, capture_output=True,
                                    env={k:os.environ[k] for k in ("PATH","SystemRoot","WINDIR") if k in os.environ},
                                    timeout=remaining(end))
        except subprocess.TimeoutExpired:
            raise Stop("deadline") from None
        except OSError:
            raise Stop("approval_invalid") from None
        if result.returncode:
            raise Stop("approval_invalid")
    if BUDGET_VERIFIED is not True or LIVE_ENABLED is not True or day != today():
        raise Stop("live_locked")
    remaining(end)
