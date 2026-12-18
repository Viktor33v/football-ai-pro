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
GAP = "test_v08.Gaps."
AUTH = "test_v08.Access."
V4_ID = "test_v09_v4.Identity."
V4_DATA = "test_v09_v4.DataQuality."
V4_POOL = "test_v09_v4.Pool."
V4_RUN = "test_v09_v4.Integration."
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
    ("res-day-future", "ledger", 'e.get("resolution", {}).get("day", "") > day', 'False',
     GAP+"test_res_day_future"),
    ("canary-blocked", "coordinator", "if blocked(state, key):", "if False:", GAP+"test_canary_blocked"),
    ("force-one-slot", "coordinator", "    one_slot = True", "    one_slot = False", GAP+"test_force_one_slot"),
    ("gate-symlink", "gate", "if path.is_symlink():", "if False:", GAP+"test_gate_symlink"),
    ("snapshot-size", "tasks", "len(raw) > 4096", "len(raw) > 4097", GAP+"test_snapshot_size"),
    ("parse-token-len", "benchmark", "len(token) > 512", "len(token) > 513", GAP+"test_parse_token_len"),
    ("request-gate", "transport", "require_access(approval, end)\n    name =", "name =", AUTH+"test_request_guard"),
    ("exchange-gate", "transport", "require_access(approval, end)\n    host,", "host,", AUTH+"test_exchange_guard"),
    ("override", "coordinator", "if overrides:", "if False:", AUTH+"test_reject_overrides"),
    ("sent-replay", "ledger", '== "confirmed_sent"', '== "never"', "test_v08.Policy.test_4xx_manual_resolution"),
    ("receipt-time", "gateway", "end - min(5.0, remaining(end)*.05)", "end", "test_v08.Policy.test_receipt_headroom"),
    ("model-equality", "registry", "and requested == returned", "and True", "test_v09.Forecast.test_contract"),
    ("duplicate-model", "panel", "requested not in models", "True", "test_v09.Forecast.test_duplicates"),
    ("duplicate-response", "panel", "response not in responses", "True", "test_v09.Forecast.test_duplicates"),
    ("common-family", "panel", "and family not in families", "and True", "test_v09.Forecast.test_origin"),
    ("panel-confidence", "panel", 'probability(member["confidence"]) >= MIN_CONFIDENCE', "True",
     "test_v09.Forecast.test_abstain"),
    ("panel-skill", "panel", "brier < baseline", "brier <= .25", "test_v09.Forecast.test_skill"),
    ("panel-dependence", "panel", "correlation < MAX_CORRELATION", "True", "test_v09.Forecast.test_clones"),
    ("panel-spread", "panel", "within(MAX_SPREAD, *predictions)", "True",
     "test_readiness.Boundaries.test_inner_spread"),
    ("panel-reference", "panel", "within(MAX_DEVIATION, p, reference)", "True",
     "test_readiness.Boundaries.test_inner_reference"),
    ("offline-audit", "offline", "if _depth and event.startswith(_FORBIDDEN):", "if False:",
     "test_v09.Isolation.test_guard"),
    ("offline-simulation", "coordinator", "@isolated()", "", "test_v09.Isolation.test_simulation"),
    ("count-bound", "numeric", "count <= 10000", "count <= 10001", "test_v09.Arithmetic.test_zero_rate_and_invalid_count"),
    ("large-mass", "benchmark", "if k > 150:", "if False:", "test_v09.Arithmetic.test_large_counts"),
    ("time-underflow", "timing", 'finite(size/rate,"timing_range")', "min(size/rate,1e308)",
     "test_v09.Arithmetic.test_timing"),
    ("legacy-order", "panel", "members = ordered_rows(members)", "members = list(members)",
     V4_ID+"test_legacy_multi_fault"),
    ("v4-order", "ensemble", "rows = ordered_rows(rows)", "rows = list(rows)", V4_ID+"test_multi_fault"),
    ("trusted-source", "ensemble", "SYNTHETIC_SOURCES.get(mid) == source", "True",
     V4_ID+"test_registered"),
    ("verified-id", "ensemble", 'and mid == r["model"]', "and True",
     V4_ID+"test_identity_mismatch"),
    ("trace-collision", "ensemble", '("trace", trace)', '("trace", mid)', V4_ID+"test_r13_trace_request"),
    ("request-collision", "ensemble", '("request", request)', '("request", mid)', V4_ID+"test_r14_verified_model"),
    ("conflicting-replay", "ensemble", "original is None or payload == original", "True",
     V4_ID+"test_r17_conflicting_payload"),
    ("freshness", "quality", "cutoff - created <= MAX_AGE", "True", V4_DATA+"test_snapshot_ttl"),
    ("cutoff", "quality", "available < cutoff", "available <= cutoff", V4_DATA+"test_future_snapshot"),
    ("history-cutoff", "ensemble", 'cutoff = min(m["time"]', 'cutoff = max(m["time"]',
     V4_DATA+"test_prevent_future_result"),
    ("after-finish", "ensemble", "start < end <= available", "start < end", V4_DATA+"test_results_clock"),
    ("double-chance", "quality", "same(m[pair] + result[excluded], 1)", "pass",
     V4_DATA+"test_market_identities"),
    ("halves-union", "quality", 'le(m["o05"], first + second)', "pass", V4_DATA+"test_halves"),
    ("btts-bound", "quality", 'le(m["btts"], m["o15"])', "pass", V4_DATA+"test_btts_bounds"),
    ("log-weights", "ensemble", "w*math.log(p[k])", "math.log(p[k])", V4_POOL+"test_r20_permutations"),
    ("linear-weights", "ensemble", "w*p[k] for p,w in items", "p[k]/len(items) for p,w in items",
     V4_POOL+"test_r20_permutations"),
    ("skill-weighting", "ensemble", "math.exp(skill - best)", "1.0", V4_RUN+"test_end_to_end_decimal"),
    ("effective-size", "ensemble", "ess >= MIN_SAMPLE", "True", V4_RUN+"test_low_effective_sample"),
    ("v4-clones", "ensemble", "dependence < MAX_CORRELATION", "True", V4_RUN+"test_clone"),
    ("v4-low-confidence", "ensemble", 'm["confidence"] >= MIN_CONFIDENCE', 'True',
     V4_RUN+"test_low_confidence"),
)


# Only the three bcfcaac findings. No changes to the previous mutation set.
OUTPUT = "test_consistency.Output."
MATH = "test_consistency.Mathematics."
BOUNDARY = "test_consistency.NumericBoundary."
CONSISTENCY = (
    ("half-output", "prematch", 'check_halves(reference, "half_reference_conflict", 0)',
     "pass", OUTPUT+"test_no_partial_output_for_half_failure"),
    ("half-ceiling", "quality", 'le(max(first, second), m["o05"])',
     "pass", MATH+"test_half_intersection"),
    ("half-intersection", "quality", 'le(first + second - m["o05"], m["o15"])',
     "pass", MATH+"test_half_intersection"),
    ("dc-full", "prematch", "-math.expm1(-total) - delta",
     "-math.expm1(-total)", MATH+"test_half_probabilities"),
    ("linear-join", "quality", 'check_draw(markets, linear["X"], "linear_market_conflict")',
     "pass", OUTPUT+"test_linear_alone"),
    ("log-join", "quality", 'check_draw(markets, logarithmic["X"], "log_market_conflict")',
     "pass", OUTPUT+"test_log_alone"),
    ("snapshot-join", "ensemble", 'check_pools(row["snapshot"]["markets"], linear, log)',
     "pass", OUTPUT+"test_log_alone"),
    ("reference-join", "prematch", 'check_pools(reference, result["linear"], result["logarithmic"])',
     "pass", OUTPUT+"test_reference_only"),
    ("supplied-join", "prematch", 'check_pools(merged, result["linear"], result["logarithmic"])',
     "pass", OUTPUT+"test_feed_only"),
    ("draw-parity", "quality", 'le(scoring_draw, m["o15"] - m["o25"] + m["o35"])',
     "pass", MATH+"test_draw_upper_bound"),
    ("wire-market", "prematch", "parse(raw_panel, parse_float=Decimal)",
     "parse(raw_panel)", BOUNDARY+"test_wire_gap"),
    ("wire-feed", "prematch", "parse(raw_feeds, parse_float=Decimal)",
     "parse(raw_feeds)", BOUNDARY+"test_wire_gap"),
    ("strict-span", "quality", "min(numbers) <= exact(limit)",
     "min(numbers) < exact(limit)", BOUNDARY+"test_ulp"),
    ("wide-span", "quality", "min(numbers) <= exact(limit)",
     'min(numbers) <= exact(limit) + exact(1e-12)', BOUNDARY+"test_ulp"),
    ("binary-span", "quality", "max(numbers) - min(numbers) <= exact(limit)",
     "float(max(numbers)) - float(min(numbers)) <= limit", BOUNDARY+"test_ulp"),
    ("half-rate-span", "prematch", "within(TOLERANCE, *totals)",
     "True", BOUNDARY+"test_rates_on_both_sides"),
    ("panel-wire", "panel", "        _check_wire_limits(raw, result)",
     "        pass", "test_readiness.Boundaries.test_panel_wire"),
    ("context-leak", "crosscheck", "with decimal_scope(55):",
     "with __import__('decimal').localcontext(prec=55):", "test_readiness.Context.test_independent_reference"),
    ("partial-abstain", "prematch", 'dict(status="ABSTAIN", reason=exc.args[0])',
     'dict(status="ABSTAIN", reason=exc.args[0], linear={})',
     "test_readiness.Channels.test_rejection_never_returns_a_partial_prediction"),
)


def run(cases=CASES + CONSISTENCY):
    here = Path(__file__).resolve().parent
    with tempfile.TemporaryDirectory(dir=here) as tmp:
        folder = Path(tmp)/"research"/"ai_team_pro"
        folder.mkdir(parents=True)
        workflow = Path(".github/workflows/ai-team-api-test.yml")
        (Path(tmp)/workflow.parent).mkdir(parents=True)
        (Path(tmp)/workflow).write_bytes((here.parents[1]/workflow).read_bytes())
        for src in [*here.glob("*.example.json"),here/"audit59.json",
                    here/"requirements.txt", here/".python-version"]:
            (folder/src.name).write_bytes(src.read_bytes())
        for src in here.glob("*.py"):
            (folder/src.name).write_bytes(src.read_bytes())

        def execute(*tests):
            env = {k: os.environ[k] for k in ("PATH","SystemRoot","WINDIR") if k in os.environ}
            return subprocess.run([sys.executable,"-B","-S","-m","unittest",*tests],
                                  cwd=folder, env=env, capture_output=True, timeout=30)

        controls = sorted({test for *_,test in cases})
        original = execute(*controls)
        if (original.returncode or f"Ran {len(controls)} tests".encode() not in original.stderr
                or b"OK" not in original.stderr or b"skipped" in original.stderr):
            raise RuntimeError("baseline failed")
        print("baseline", len(controls), "targets OK", flush=True)
        missed = []
        for label, file, target, change, test in cases:
            path = folder/(file+".py")
            original = path.read_text(encoding="utf-8")
            if original.count(target) != 1:
                raise RuntimeError("ambiguous target " + label)
            path.write_text(original.replace(target,change), encoding="utf-8", newline="\n")
            result = execute(test)
            path.write_text(original, encoding="utf-8", newline="\n")
            if (result.returncode != 1 or ("FAIL: " + test.split(".")[-1]).encode() not in result.stderr
                    or b"AssertionError" not in result.stderr or b"ERROR:" in result.stderr):
                missed.append(label)
                continue
            print(label, "detected", test)
        if missed:
            raise RuntimeError("no assertion detected " + ", ".join(missed))


if __name__ == "__main__":
    run()
