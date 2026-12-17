"""Negative controls in disposable source copies. Never run a live request."""
from pathlib import Path
import os
import subprocess
import sys
import tempfile

SEC = "test_security.Security."
FAULT = "test_security.FaultChecks."
SLOT = "test_v06.Slots."
LOOP = "test_loopback.Loopback."
REPLAY = "test_v07.Replay."
WIRE = "test_v07.Wire."
MIGRATE = "test_v07.Migration."
CASES = (
    ("github-host", "transport", '"api.github.com"', '"wrong.invalid"', SEC+"test_headers_and_routes"),
    ("router-host", "transport", '"openrouter.ai"', '"wrong.invalid"', SEC+"test_headers_and_routes"),
    ("branch", "transport", 'BRANCH = "research/ai-team-pro"', 'BRANCH = "other"', SEC+"test_branch"),
    ("write-guard", "transport", 'if op == "write" and', 'if False and', SEC+"test_branch"),
    ("token-scope", "transport", 'if set(credentials) != {name}:', 'if False:', SEC+"test_separate_tokens"),
    ("child-env", "transport", 'env=env) as child', 'env=None) as child', SEC+"test_environment_isolation"),
    ("hostname", "transport", 'if not context.check_hostname or', 'if False or', "test_security.Tls.test_insecure_context"),
    ("trust", "transport", '    if not context.check_hostname or context.verify_mode != ssl.CERT_REQUIRED:',
     '    context.check_hostname = False\n    context.verify_mode = ssl.CERT_NONE\n    if False:', "test_security.Tls.test_unknown_issuer"),
    ("user-agent", "transport", '"User-Agent"', '"X-Test"', LOOP+"test_required_headers"),
    ("accept", "transport", '"application/vnd.github+json"', '"text/plain"', LOOP+"test_required_headers"),
    ("version", "transport", '"X-GitHub-Api-Version"', '"X-Test"', LOOP+"test_required_headers"),
    ("worker-day", "transport", 'and day != today()', 'and False', FAULT+"test_expired_post"),
    ("deadline", "transport", 'timeout=remaining(end))\n        except', 'timeout=5)\n        except', SEC+"test_no_signal_deadline"),
    ("expired", "transport", 'if not 0 < left <= 120:', 'if left > 120:', FAULT+"test_preexisting_limit"),
    ("read-sha", "ledger", 'if result["sha"] != blob(raw):','if False:', FAULT+"test_bad_read"),
    ("cas-sha", "ledger", 'sha=blob(old)', 'sha=blob(new)', SEC+"test_git_body"),
    ("receipt", "ledger", 'result["content"]["sha"] != blob(new)', 'False', FAULT+"test_adverse_receipt"),
    ("skip-ci", "ledger", '[skip ci]', '[run]', SEC+"test_git_body"),
    ("byok", "gateway", 'usage.get("is_byok")', 'usage.get("is_byok", False)', SEC+"test_any_byok_or_missing"),
    ("cost", "gateway", 'not zero(usage.get("cost"))', 'False', "test_qualification.Qualification.test_unconfirmed"),
    ("preflight", "transport", 'not re.fullmatch(pattern[name], value)', 'False', SEC+"test_preflight"),
    ("slot", "gateway", 'if self.one_slot and self.used:', 'if False:', SLOT+"test_product_gateway"),
    ("cap", "ledger", 'if used >= DAILY:', 'if used > DAILY:', FAULT+"test_lower_daily_limit"),
    ("owner", "ledger", 'or item["id"] != self.claims.get(slot)', '', SLOT+"test_receipt_owner"),
    ("approval", "gate", 'if live is not True:', 'if False:', SEC+"test_live_permissions"),
    ("hash", "gate", 'not hmac.compare_digest(digest, reviewed)', 'False', SEC+"test_live_permissions"),
    ("retry", "coordinator", 'len(history) == 1', 'len(history) == 0', SLOT+"test_retry_is_next_invocation"),
    ("stale-retry", "ledger", 'entries != expected or ', '', REPLAY+"test_stale_caller_cannot_consume_retry"),
    ("cross-run", "ledger", 'or blocked(state, slot)', '', REPLAY+"test_manual_unknown_never_grants_retry"),
    ("ambiguous", "ledger", 'or not retryable(entries[-1])', '', REPLAY+"test_only_definitive_retry"),
    ("legacy-debt", "ledger", 'state["unattributed"].get(day, 0) + sum(', 'sum(',
     MIGRATE+"test_attribution_and_quotas"),
    ("debt-count", "ledger", 'canonical(state["unattributed"]) != canonical(debt)', 'False',
     MIGRATE+"test_attribution_and_quotas"),
    ("product-overrun", "ledger", 'or products[group] > CAPS[product]', '',
     MIGRATE+"test_over_product_limit_rejected_even_if_resigned"),
    ("date-order", "ledger", 'd < earliest', 'd < rid', MIGRATE+"test_backwards_attempt_dates"),
    ("refresh-deadline", "ledger", 'remaining(self.end)\n        raw = self.store.read', 'raw = self.store.read',
     WIRE+"test_no_cas_reread_after_timeout"),
    ("wire-protocol", "transport", 'code not in allowed', 'False', WIRE+"test_bad_worker_protocol"),
    ("short-body", "transport", 'len(raw) != length', 'False', LOOP+"test_invalid_http_framing"),
    ("429-envelope", "gateway", 'provider_error(response)', 'pass', WIRE+"test_catalog_error_priority"),
    ("unicode", "benchmark", 'value.encode("utf-8")', 'pass', WIRE+"test_strict_json"),
    ("underflow", "benchmark", 'value == 0 and precise != 0', 'False', WIRE+"test_price_never_rounds_to_zero"),
)


def run():
    here = Path(__file__).resolve().parent
    with tempfile.TemporaryDirectory(dir=here) as tmp:
        folder = Path(tmp)
        for src in here.glob("*.py"):
            (folder/src.name).write_bytes(src.read_bytes())

        def execute(*tests):
            env = {k: os.environ[k] for k in ("PATH","SystemRoot","WINDIR") if k in os.environ}
            return subprocess.run([sys.executable,"-B","-S","-m","unittest",*tests],
                                  cwd=tmp, env=env, capture_output=True, timeout=30)

        if execute(*sorted({test for *_,test in CASES})).returncode:
            raise RuntimeError("baseline failed")
        missed = []
        for label, file, target, change, test in CASES:
            path = folder/(file+".py")
            original = path.read_text()
            if original.count(target) != 1:
                raise RuntimeError("ambiguous target " + label)
            path.write_text(original.replace(target,change))
            result = execute(test)
            path.write_text(original)
            if (result.returncode != 1 or b"FAIL: test_" not in result.stderr
                    or b"AssertionError" not in result.stderr or b"ERROR:" in result.stderr):
                missed.append(label)
                continue
            print(label, "detected", test)
        if missed:
            raise RuntimeError("no assertion detected " + ", ".join(missed))


if __name__ == "__main__":
    run()
