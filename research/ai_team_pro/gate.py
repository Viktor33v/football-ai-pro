"""No signing key, funding assurance or permission is provisioned in V0.7."""
import hashlib
import hmac
import json
from pathlib import Path
import re
import subprocess
import os

from transport import LIVE_ENABLED, Stop, remaining, today

ROOT = Path(__file__).resolve().parent
APPROVER_PEM = b""
BUDGET_VERIFIED = False


def fingerprint(root=ROOT):
    h = hashlib.sha256()
    for path in sorted(root.glob("*.py")):
        if path.is_symlink():
            raise Stop("code_symlink")
        h.update(path.name.encode() + b"\0" + hashlib.sha256(path.read_bytes()).digest())
    return h.hexdigest()


def authorize(live, mode, reviewed, signature, end):
    if live is not True:
        raise Stop("live_flag_required")
    digest = fingerprint()
    if not reviewed or not re.fullmatch("[0-9a-f]{64}", reviewed) or not hmac.compare_digest(digest, reviewed):
        raise Stop("review_mismatch")
    if mode not in ("one-slot", "canary") or not signature or not APPROVER_PEM:
        raise Stop("approval_missing")
    # A separate reviewer must sign the code identity, mode and UTC date.
    statement = json.dumps(["AI_TEAM_PRO_V07", digest, mode, today()], separators=(",", ":")).encode()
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
    if not BUDGET_VERIFIED or not LIVE_ENABLED:
        raise Stop("live_locked")
    remaining(end)
