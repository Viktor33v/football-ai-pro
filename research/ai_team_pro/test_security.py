"""Regression tests independent of registry and transport constants."""
import http.client
import json
import os
from pathlib import Path
import signal
import socket
import ssl
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from unittest.mock import patch

import coordinator as c
import gate
import ledger
import transport as t
from test_qualification import fixture_credentials, Simulation, DAY


def successful_connection(conn):
    # Mutants bypassing a guard must reach a real assertion, not fail on an
    # incomplete mock of the HTTPResponse context manager.
    response = conn.return_value.getresponse.return_value.__enter__.return_value
    response.status = 200
    response.getheader.side_effect = {"Content-Length":"2"}.get
    response.read.return_value = b"{}"


class Security(unittest.TestCase):
    def test_headers_and_routes(self):
        path = "/repos/Viktor33v/football-ai-pro/contents/research/ai_team_pro/state/ledger.json"
        self.assertEqual(t.ROUTES, {
            "read": ("api.github.com", "GET", path+"?ref=research%2Fai-team-pro", "GITHUB_TOKEN"),
            "write": ("api.github.com", "PUT", path, "GITHUB_TOKEN"),
            "catalog": ("openrouter.ai", "GET", "/api/v1/models", None),
            "chat": ("openrouter.ai", "POST", "/api/v1/chat/completions", "OPENROUTER_API_KEY")})

    def test_branch(self):
        self.assertEqual(t.BRANCH, "research/ai-team-pro")
        with patch.object(t, "require_access", return_value=None), patch.object(http.client, "HTTPSConnection") as conn:
            successful_connection(conn)
            for branch in ("main", "research/ai-team-pro ", "refs/heads/main", None):
                with self.assertRaisesRegex(t.Stop, "branch_denied"):
                    t.exchange("write", {"branch":branch},
                               {"GITHUB_TOKEN":fixture_credentials()["GITHUB_TOKEN"]}, time.monotonic()+1, None)
            conn.assert_not_called()

    def test_git_body(self):
        def wire(op, end, body):
            self.assertEqual(op, "write")
            self.assertEqual(body["branch"], "research/ai-team-pro")
            self.assertEqual(body["sha"], ledger.blob(b"old"))
            self.assertIn("[skip ci]", body["message"])
            self.assertIn("[skip render]", body["message"])
            return {"commit":{"sha":"1"*40}, "content":{"sha":ledger.blob(b"new")}}
        ledger.GitStore(wire).cas(b"old", b"new", time.monotonic()+1)

    def test_separate_tokens(self):
        tokens = fixture_credentials()
        with patch.object(t, "require_access", return_value=None), patch.object(http.client, "HTTPSConnection") as conn:
            successful_connection(conn)
            for op in ("read", "write", "chat", "catalog"):
                with self.assertRaisesRegex(t.Stop, "credential_scope"):
                    t.exchange(op, {}, tokens, time.monotonic()+1, DAY)
            conn.assert_not_called()

    def test_preflight(self):
        for key, val in fixture_credentials().items():
            for bad in [None, "", " ", False, "fake", val+"\r\n", val+" ", val[5:]]:
                sim = Simulation()
                with self.assertRaisesRegex(t.Stop, "credential_invalid"):
                    sim.run(credentials={**fixture_credentials(),key:bad})
                self.assertEqual((sim.store.reads, sim.store.writes, sim.gets, sim.posts), (0,0,0,[]))

    def test_environment_isolation(self):
        command = [sys.executable, "-I", "-B", "-S", "-c",
                   "import json,os;print(json.dumps(list(os.environ)))"]
        sentinels = dict.fromkeys(["GITHUB_TOKEN", "OPENROUTER_API_KEY", "X_SECRET", "SSL_CERT_FILE",
                                   "HTTPS_PROXY", "PYTHONPATH"], "private-test")
        with patch.dict(os.environ, sentinels):
            received = json.loads(t.bounded(command, b"", time.monotonic()+3))
        self.assertFalse(set(received).intersection(sentinels))
        self.assertFalse({v.upper() for v in received}-{"SYSTEMROOT","WINDIR","LC_CTYPE"})

    def test_transport_lock(self):
        with patch.object(t, "bounded") as child, patch.object(http.client,"HTTPSConnection") as conn:
            with self.assertRaisesRegex(t.Stop, "live_flag_required"):
                t.request("read", time.monotonic()+2)
            with self.assertRaisesRegex(t.Stop, "live_flag_required"):
                t.exchange("read", None, {}, time.monotonic()+2, None)
            child.assert_not_called()
            conn.assert_not_called()
        result = subprocess.run([sys.executable,"-B","-S",str(Path(t.__file__))],
                                input=json.dumps(["read",None,{},time.monotonic()+2,None,None]).encode(),
                                capture_output=True, timeout=5)
        self.assertEqual(json.loads(result.stdout)[0], "live_flag_required")

    def test_no_signal_deadline(self):
        def delayed():
            sim = Simulation()
            def worker(*args):
                end = args[1]
                t.bounded([sys.executable, "-c", "import time;time.sleep(5)"], b"", end)
            with patch.object(sim, 'send', worker):
                try:
                    sim.run(seconds=.16, one_slot=True)
                except t.Stop as exc:
                    outcome.append(exc.code)
        outcome = []
        thread = threading.Thread(target=delayed, daemon=True)
        thread.start()
        thread.join(1.5)
        self.assertFalse(thread.is_alive())
        self.assertEqual(outcome, ["deadline"])

    def test_expired_after_catalog(self):
        sim = Simulation()
        original = sim.send
        def slow(*args):
            time.sleep(.06)
            return original(*args)
        with patch.object(sim, "send", slow), patch.object(c, "watchdog",
                __import__("contextlib").nullcontext):
            with self.assertRaisesRegex(t.Stop, "deadline"):
                sim.run(seconds=.03)
        self.assertEqual(sim.store.writes, 0)

    def test_live_permissions(self):
        digest = gate.fingerprint()
        for live, reviewed, expected in [(False, digest, "live_flag_required"),
                                          (True, "0"*64, "review_mismatch"),
                                          (True, digest, "approval_missing")]:
            with self.assertRaisesRegex(t.Stop, expected):
                gate.authorize(live, "one-slot", reviewed, None, time.monotonic()+3)
        self.assertFalse(gate.BUDGET_VERIFIED)
        self.assertFalse(gate.LIVE_ENABLED)

    def test_reviewed_digest(self):
        with tempfile.TemporaryDirectory() as d:
            f = Path(d, "logic.py")
            f.write_text("a=1")
            digest = gate.fingerprint(Path(d))
            f.write_text("a=2")
            self.assertNotEqual(digest, gate.fingerprint(Path(d)))

    def test_clock_limit(self):
        for seconds in (0, -1, 121, float("nan"), float("inf")):
            with self.assertRaisesRegex(t.Stop, "deadline"):
                Simulation().run(seconds=seconds)

    def test_any_byok_or_missing(self):
        result = {"model":c.MODELS[0], "usage":{"cost":0}}
        with self.assertRaisesRegex(t.Stop, "byok_unconfirmed"):
            c.evaluate(result, c.MODELS[0], 0)
        for flag in (True, 0, "false", None):
            result["usage"]["is_byok"] = flag
            with self.assertRaisesRegex(t.Stop, "byok_unconfirmed"):
                c.evaluate(result, c.MODELS[0], 0)


class Tls(unittest.TestCase):
    """Local TLS with ephemeral issuer. Only TCP destination is substituted."""
    @classmethod
    def setUpClass(cls):
        folder = tempfile.TemporaryDirectory()
        cls.addClassCleanup(folder.cleanup)
        cert = Path(folder.name, "test.crt")
        key = Path(folder.name, "test.key")
        subprocess.run(["openssl","req","-x509","-newkey","rsa:2048","-nodes","-days","1",
                        "-subj","/CN=localhost","-addext","subjectAltName=DNS:localhost",
                        "-keyout",str(key),"-out",str(cert)], check=True, capture_output=True, timeout=15)
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        ctx.load_cert_chain(cert,key)
        cls.cert = cert

        class Handler(BaseHTTPRequestHandler):
            def log_message(self,*args):
                pass
            def do_GET(self):
                self.send_response(200)
                self.send_header("Content-Length", "2")
                self.end_headers()
                self.wfile.write(b'{}')

        srv = HTTPServer(("127.0.0.1",0), Handler)
        srv.socket = ctx.wrap_socket(srv.socket, server_side=True)
        cls.port = srv.server_port
        threading.Thread(target=srv.serve_forever, args=(.01,), daemon=True).start()
        cls.addClassCleanup(srv.server_close)
        cls.addClassCleanup(srv.shutdown)

    def call_tls(self, host, trusted):
        original = socket.create_connection
        def connect(addr, *args, **kw):
            self.assertEqual(addr,(host,443))
            return original(("127.0.0.1", self.port), *args, **kw)
        context = ssl.create_default_context(cafile=str(self.cert) if trusted else None)
        with patch.object(t, "require_access", return_value=None), patch.object(socket, "create_connection", connect), \
                patch.dict(t.ROUTES, {"catalog": (host,"GET","/",None)}), \
                patch.object(ssl, "create_default_context", return_value=context):
            return t.exchange("catalog", None, {}, time.monotonic()+3, None)

    def test_valid_certificate(self):
        self.assertEqual(self.call_tls("localhost", True), b'{}')

    def test_wrong_host(self):
        with self.assertRaises(ssl.SSLCertVerificationError) as err:
            self.call_tls("other.invalid", True)
        self.assertEqual(err.exception.verify_code, 62)

    def test_unknown_issuer(self):
        with self.assertRaises(ssl.SSLCertVerificationError):
            self.call_tls("localhost", False)

    def test_insecure_context(self):
        for required in (True, False):
            insecure = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
            insecure.check_hostname = False
            if not required:
                insecure.verify_mode = ssl.CERT_NONE
            with patch.object(ssl, "create_default_context", return_value=insecure), \
                    patch.object(t, "require_access", return_value=None), patch.object(http.client, "HTTPSConnection") as conn:
                successful_connection(conn)
                with self.assertRaisesRegex(t.Stop, "tls_policy"):
                    t.exchange("catalog", None, {}, time.monotonic()+1, None)
                conn.assert_not_called()

class FaultChecks(unittest.TestCase):
    def test_lower_daily_limit(self):
        # Independent of product caps and production constants.
        sim = Simulation()
        sim.store = __import__("test_qualification").Memory(dict(version=6, days={DAY:32}, runs={}))
        with self.assertRaisesRegex(t.Stop, "^quota$"):
            sim.run(one_slot=True)
        self.assertEqual(sim.posts, [])

    def test_nonzero_exponent(self):
        from gateway import zero
        for v in ("-0.01", "1e-9999", "0.00000000001", "0_0", True, "0 "):
            self.assertFalse(zero(v))

    def test_adverse_receipt(self):
        for sha, digest in [("a"*39, ledger.blob(b"new")), ("b"*40, ledger.blob(b"old"))]:
            def send(*args):
                return {"content":{"sha":digest}, "commit":{"sha":sha}}
            with self.assertRaisesRegex(t.Stop, "cas_unconfirmed"):
                ledger.GitStore(send).cas(b"old",b"new",time.monotonic()+1)

    def test_bad_read(self):
        import base64
        def send(*args):
            return dict(content=base64.b64encode(b"x").decode(),sha=ledger.blob(b"y"))
        with self.assertRaisesRegex(t.Stop,"ledger_invalid"):
            ledger.GitStore(send).read(time.monotonic()+2)

    def test_preexisting_limit(self):
        with self.assertRaisesRegex(t.Stop,"deadline"):
            t.remaining(time.monotonic()-1)

    def test_expired_post(self):
        with patch.object(t,"require_access",return_value=None), patch.object(http.client,"HTTPSConnection") as conn:
            successful_connection(conn)
            with self.assertRaisesRegex(t.Stop, "utc_changed"):
                t.exchange("chat", {}, {"OPENROUTER_API_KEY":fixture_credentials()["OPENROUTER_API_KEY"]},
                           time.monotonic()+1, "2000-01-01")
            conn.return_value.request.assert_not_called()

    def test_body_no_injections(self):
        from gateway import Gateway
        from test_v06 import ledger as state
        sim = Simulation()
        broker = Gateway(state(sim.store), sim.send, fixture_credentials())
        model = c.MODELS[0]
        body = c.body_for(model, 0, [])
        with self.assertRaisesRegex(t.Stop, "catalog_required"):
            broker.post("research", model, "math", body, lambda r: {})
        broker.prepare([model])
        for field in ("models", "tools", "plugins", "stream", "transforms", "route"):
            with self.assertRaisesRegex(t.Stop, "routing_policy"):
                broker.post("research", model, "math", dict(body, **{field: [1]}), lambda r: {})
        self.assertEqual(len(sim.posts), 0)

    def test_signed_permission_still_locked(self):
        # Temporary test signer only. No canary, coordinator or network call.
        with tempfile.TemporaryDirectory() as folder:
            key = Path(folder, "test.key")
            sig = Path(folder, "test.sig")
            def openssl(*args, data=None):
                return subprocess.run(["openssl", *args], input=data,
                                      capture_output=True, check=True, timeout=8).stdout
            openssl("genpkey", "-algorithm", "RSA", "-pkeyopt", "rsa_keygen_bits:2048", "-out", str(key))
            public = openssl("pkey", "-in", str(key), "-pubout")
            digest = gate.fingerprint()
            message = json.dumps(["AI_TEAM_PRO_V08",digest,"one-slot",DAY], separators=(",", ":")).encode()
            sig.write_bytes(openssl("dgst", "-sha256", "-sign", str(key), data=message))
            with patch.object(gate, "APPROVER_PEM", public), patch.object(gate,"today",return_value=DAY):
                with self.assertRaisesRegex(t.Stop, "live_locked"):
                    gate.authorize(True, "one-slot", digest, sig, time.monotonic()+5)
                sig.write_bytes(b"invalid")
                with self.assertRaisesRegex(t.Stop, "approval_invalid"):
                    gate.authorize(True, "one-slot", digest, sig, time.monotonic()+5)
