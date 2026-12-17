"""Only loopback. Test HTTP replaces HTTPSConnection inside the worker process."""
import base64
import http.client
import json
import multiprocessing as mp
import os
import sys
import threading
import time
import unittest
from datetime import date, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest.mock import patch
import ssl

import ledger as l
import transport as t
from test_qualification import empty, DAY, fixture_credentials
from registry import slot_id, V5_ORDER, CAPS


class Server(ThreadingHTTPServer):
    request_queue_size = 128
    daemon_threads = True


class Fake(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def reply(self, status, data):
        self.send_response(status)
        if status == 429:
            self.send_header("Retry-After", "17")
        if status == 302:
            self.send_header("Location", "/forbidden")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        try:
            self.wfile.write(data)
        except (BrokenPipeError, ConnectionResetError):
            if len(data) <= t.MAX_BYTES:  # over-limit responses are rejected at headers
                raise

    def serve(self):
        server = self.server
        body = self.rfile.read(int(self.headers.get('Content-Length', '0')))
        with server.lock:
            server.calls.append((self.command, self.path, self.headers.get('Authorization'), self.headers))
            if server.fixed:
                status, reply = server.fixed
            elif self.command == "GET":
                status, reply = 200, json.dumps(dict(sha=l.blob(server.raw),
                    content=base64.b64encode(server.raw).decode())).encode()
            else:
                put = json.loads(body)
                if put["branch"] != t.BRANCH or "[skip ci]" not in put["message"]:
                    status, reply = 403, b'{}'
                elif l.blob(server.raw) != put["sha"]:
                    server.conflicts += 1
                    status, reply = 409, b'{}'
                else:
                    server.raw = base64.b64decode(put['content'])
                    server.writes += 1
                    status, reply = 200, json.dumps(dict(content=dict(sha=l.blob(server.raw)),
                                                           commit=dict(sha="1"*40))).encode()
        self.reply(status, reply)

    do_GET = do_POST = do_PUT = serve


def local_connection(port):
    return lambda host, timeout, context: http.client.HTTPConnection("127.0.0.1", port, timeout=timeout)


def local_store(port):
    context = ssl.create_default_context()
    def send(op, end, body=None):
        with patch.object(t, "require_access", return_value=None), patch.object(ssl, "create_default_context", return_value=context), \
                patch.object(http.client, "HTTPSConnection", local_connection(port)):
            data = t.exchange(op, body, {"GITHUB_TOKEN":fixture_credentials()["GITHUB_TOKEN"]}, end, None)
        return t.decode(data)
    return l.GitStore(send)


def contender(port, number, ready, queue, lanes):
    # 40 independent start dates/slots race from one SHA. Queue only tasks
    # sharing the very same product/model until a definitive receipt exists.
    product = "research"
    # 12 research, 8 football, 6 tactic, 6 gol plus eight extra contenders.
    if number < 32:
        product = [k for k, n in CAPS.items() for _ in range(n)][number]
    rid = (date.fromisoformat(DAY)-timedelta(days=number//3)).isoformat()
    try:
        record = l.Ledger(local_store(port), rid, time.monotonic()+60, lambda: DAY)
        ready.wait(timeout=40)
        if not lanes:
            # No interprocess lock. Same request, different run IDs, no receipt.
            record.reserve(slot_id(V5_ORDER[0], "math"))
            queue.put("reserved")
            return
        key = slot_id(V5_ORDER[number%3], "math" if product == "research" else "shadow", product)
        with lanes[product, number%3]:
            record.reserve(key)
            record.finish(key, dict(status="PASS", hits=5 if product == "research" else 1, reason="ok"))
        result = "reserved"
    except t.Stop as exc:
        result = "quota" if exc.code in ("quota", "product_quota") else exc.code
    queue.put(result)


def interrupted(port):
    record = l.Ledger(local_store(port), DAY, time.monotonic()+10, lambda: DAY)
    record.reserve(slot_id(V5_ORDER[0], "math"))
    record.finish(slot_id(V5_ORDER[0], "math"), dict(status="PASS", hits=5))
    record.reserve(slot_id(V5_ORDER[1], "math"))
    os._exit(23)


class Loopback(unittest.TestCase):
    def setUp(self):
        s = self.server = Server(("127.0.0.1", 0), Fake)
        s.fixed = None
        s.calls = []
        s.lock = threading.Lock()
        s.raw = l.encode(empty())
        s.conflicts = s.writes = 0
        self.port = s.server_port
        threading.Thread(target=s.serve_forever, args=(.01,), daemon=True).start()
        self.addCleanup(s.server_close)
        self.addCleanup(s.shutdown)

    def run_worker(self, op, seconds=10):
        # Real stdin, subprocess and response parser. The child has only test placeholders.
        program = ("import sys,transport as t; from test_loopback import local_connection; "
                   "t.http.client.HTTPSConnection=local_connection(int(sys.argv[1])); "
                   "t.require_access=lambda *_:None; t.worker()")
        original = t.bounded
        def launch(cmd, payload, end):
            for secret in fixture_credentials().values():
                self.assertNotIn(secret, str(cmd))
            return original([sys.executable, "-B", "-S", "-c", program, str(self.port)], payload, end)
        with patch.object(t, "require_access", return_value=None), patch.object(t, "bounded", launch):
            return t.request(op, time.monotonic()+seconds, {} if op == "chat" else None, t.today(),
                             source=fixture_credentials())

    def test_hosts(self):
        self.server.fixed = (200, b'{}')
        for op in ('catalog', 'read', 'chat'):
            self.run_worker(op)
        self.assertEqual([q[2] for q in self.server.calls],
                         [None]+["Bearer "+v for v in fixture_credentials().values()])
        with patch.object(t, "require_access", return_value=None), patch.object(http.client, "HTTPSConnection") as conn:
            for op in ("file:///etc/passwd", "https://openrouter.ai.evil", "http://api.github.com", "bad"):
                with self.assertRaisesRegex(t.Stop, 'route_denied'):
                    t.request(op, time.monotonic()+5)
            for op, key in (("chat", "GITHUB_TOKEN"), ("read", "OPENROUTER_API_KEY")):
                with self.assertRaisesRegex(t.Stop, "credential_scope"):
                    t.exchange(op, {}, {key:"test"}, time.monotonic()+5, DAY)
            conn.assert_not_called()

    def test_http_status(self):
        for op, expected in [("catalog", "router_429"), ("read", "github_429")]:
            self.server.fixed = (429, b'{}')
            with self.assertRaisesRegex(t.Stop, expected) as err:
                self.run_worker(op)
            self.assertEqual(err.exception.retry_after, 17)
        self.server.fixed = (302, b'{}')
        with self.assertRaisesRegex(t.Stop, 'router_redirect'):
            self.run_worker('chat')
        self.assertEqual(len(self.server.calls), 3)

    def test_limit_and_invalid_json(self):
        for body in (b'<html>', b'{"a":NaN}', b'{"a":Infinity}', b'{"a":0,"a":1}', b'\xff'):
            self.server.fixed = (200, body)
            with self.assertRaisesRegex(t.Stop, "invalid_json"):
                self.run_worker("chat")
        self.server.fixed = (200, b'x'*(t.MAX_BYTES+1))
        with self.assertRaisesRegex(t.Stop, "response_size"):
            self.run_worker("catalog")

    def test_process_crash(self):
        child = mp.get_context("spawn").Process(target=interrupted, args=(self.port,))
        child.start()
        child.join(15)
        self.assertEqual(child.exitcode, 23)
        ledger = l.Ledger(local_store(self.port), DAY, time.monotonic()+5, lambda: DAY)
        for slot in (slot_id(V5_ORDER[0], "math"), slot_id(V5_ORDER[1], "math")):
            with self.assertRaisesRegex(t.Stop, "already_claimed"):
                ledger.reserve(slot)
        self.assertEqual(ledger.state["days"][DAY], 2)

    def race(self, duplicate=False):
        ctx = mp.get_context("spawn")
        ready, q = ctx.Barrier(40), ctx.Queue()
        lanes = {} if duplicate else {(p,i):ctx.Lock() for p in CAPS for i in range(3)}
        jobs = [ctx.Process(target=contender, args=(self.port, n, ready, q, lanes)) for n in range(40)]
        try:
            for job in jobs:
                job.start()
            results = [q.get(timeout=65) for job in jobs]
            for job in jobs:
                job.join(5)
                self.assertEqual(job.exitcode, 0)
        finally:
            for job in jobs:
                if job.is_alive():
                    job.kill()
                    job.join()
            q.close()
        return results

    def test_40_same_request_no_receipt(self):
        results = self.race(duplicate=True)
        count = l.load_state(self.server.raw)["days"][DAY]
        print("Duplicate race 40 processes,", self.server.conflicts, "conflicts,",
              results.count("reserved"), "reserved,", results.count("already_claimed"), "blocked")
        self.assertEqual((results.count("reserved"), results.count("already_claimed"), count,
                          self.server.writes), (1, 39, 1, 1))
        self.assertGreaterEqual(self.server.conflicts, 39)

    def test_40_processes(self):
        results = self.race()
        count = l.load_state(self.server.raw)["days"][DAY]
        print("CAS", len(results), "processes,", self.server.conflicts, "conflicts,",
              results.count("reserved"), "reserved,", results.count("quota"), "quota, ledger", count)
        data = l.load_state(self.server.raw)
        self.assertEqual({p: l.product_used(data, DAY, p) for p in CAPS}, dict(CAPS))
        self.assertGreater(self.server.conflicts, 0)
        self.assertEqual((results.count("reserved"), results.count("quota"), count, self.server.writes),
                         (32, 8, 32, 64))

    def test_utc_guard_in_worker(self):
        with patch.object(t, "require_access", return_value=None), patch.object(
                http.client, "HTTPSConnection", local_connection(self.port)):
            with self.assertRaisesRegex(t.Stop, "utc_changed"):
                t.exchange("chat", {}, {"OPENROUTER_API_KEY":fixture_credentials()["OPENROUTER_API_KEY"]},
                           time.monotonic()+10, "2000-01-01")
        self.assertFalse(self.server.calls)

    def test_http_errors_no_retry(self):
        for i, (op, status, expected) in enumerate([
                ("chat", 400, "router_http_400"), ("chat", 401, "router_http_401"),
                ("chat", 402, "router_http_402"), ("chat", 408, "router_http_408"),
                ("chat", 409, "router_http_409"), ("chat", 503, "router_http_503"),
                ("chat", 504, "router_http_504"), ("read", 409, "github_http_409"),
                ("read", 403, "github_http_403"), ("catalog", 307, "router_redirect")], 1):
            self.server.fixed = (status, b'private-test')
            with self.assertRaisesRegex(t.Stop, "^"+expected+"$"):
                self.run_worker(op)
            self.assertEqual(len(self.server.calls), i)

    def test_invalid_http_framing(self):
        for headers, data, expected in [
            (b"Connection: close", b"{}", "http_framing"),
            (b"Content-Length: 5", b"{}", "http_incomplete"),
            (b"Content-Length: -1", b"{}", "http_framing"),
            (b"Content-Length: 2\r\nContent-Length: 3", b"{}", "http_framing"),
            (b"Transfer-Encoding: chunked\r\nContent-Length: 2", b"{}", "http_framing"),
            (b"Transfer-Encoding: chunked", b"2\r\n{}\r\n", "http_incomplete")]:
            def truncated(handler):
                handler.wfile.write(b"HTTP/1.1 200 OK\r\n"+headers+b"\r\n\r\n"+data)
            with patch.object(Fake, "do_GET", truncated), self.assertRaisesRegex(t.Stop, expected):
                self.run_worker("read")

    def test_chunked_complete(self):
        def chunked(handler):
            handler.wfile.write(b"HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n\r\n"
                                b"1\r\n{\r\n1\r\n}\r\n0\r\n\r\n")
        with patch.object(Fake, "do_GET", chunked):
            self.assertEqual(self.run_worker("read"), {})

    def test_slow_post_body_no_alarm(self):
        calls = []
        def slow(handler):
            calls.append(handler.command)
            handler.send_response(200)
            handler.send_header("Content-Length", "200")
            handler.end_headers()
            for _ in range(200):
                try:
                    handler.wfile.write(b" ")
                except (BrokenPipeError, ConnectionResetError):
                    return
                time.sleep(.03)
        start = time.monotonic()
        with patch.object(Fake, "do_POST", slow), self.assertRaisesRegex(t.Stop, "^deadline$"):
            self.run_worker("chat", seconds=1.2)
        self.assertLess(time.monotonic()-start, 3)
        self.assertEqual(calls, ["POST"])

    def test_timeout_waiting_for_worker(self):
        with self.assertRaisesRegex(t.Stop, "deadline"):
            t.bounded([sys.executable, "-c", "import time; time.sleep(10)"],
                      b'', time.monotonic()+.10)

    def test_required_headers(self):
        self.server.fixed = (200, b'{}')
        for op in ("read", "catalog", "chat"):
            self.run_worker(op)
        with patch.object(t, "require_access", return_value=None), patch.object(
                http.client, "HTTPSConnection", local_connection(self.port)):
            t.exchange("write", {"branch":"research/ai-team-pro"},
                       {"GITHUB_TOKEN":fixture_credentials()["GITHUB_TOKEN"]}, time.monotonic()+3, None)
        self.assertEqual([c[0] for c in self.server.calls], ["GET", "GET", "POST", "PUT"])
        for i, (_, _, _, headers) in enumerate(self.server.calls):
            self.assertEqual(headers["User-Agent"], "AI-Team-Pro/0.9-v4")
            if i in (0, 3):
                self.assertEqual(headers["Accept"], "application/vnd.github+json")
                self.assertEqual(headers["X-GitHub-Api-Version"], "2026-03-10")
            else:
                self.assertEqual(headers["Accept"], "application/json")
                self.assertIsNone(headers["X-GitHub-Api-Version"])
