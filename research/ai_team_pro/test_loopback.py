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
        self.wfile.write(data)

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
    def send(op, end, body=None):
        with patch.object(t, "LIVE_ENABLED", True), patch.object(http.client, "HTTPSConnection", local_connection(port)):
            data = t.exchange(op, body, {"GITHUB_TOKEN":fixture_credentials()["GITHUB_TOKEN"]}, end, None)
        return t.decode(data)
    return l.GitStore(send)


def contender(port, number, ready, queue):
    # Distinct slots, same UTC day and same initial SHA.
    product = "research"
    # 12 research, 8 football, 6 tactic, 6 gol plus eight extra contenders.
    if number < 32:
        product = [k for k, n in CAPS.items() for _ in range(n)][number]
    rid = (date.fromisoformat(DAY)-timedelta(days=number//3)).isoformat()
    try:
        record = l.Ledger(local_store(port), rid, time.monotonic()+60, lambda: DAY)
        ready.wait(timeout=40)
        record.reserve(slot_id(V5_ORDER[number%3], "math" if product == "research" else "shadow", product))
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

    def run_worker(self, op):
        # Real stdin, subprocess and response parser. The child has only test placeholders.
        program = ("import sys,transport as t; from test_loopback import local_connection; "
                   "t.http.client.HTTPSConnection=local_connection(int(sys.argv[1])); "
                   "t.LIVE_ENABLED=True; t.worker()")
        original = t.bounded
        def launch(cmd, payload, end):
            for secret in fixture_credentials().values():
                self.assertNotIn(secret, str(cmd))
            return original([sys.executable, "-B", "-S", "-c", program, str(self.port)], payload, end)
        with patch.object(t, "LIVE_ENABLED", True), patch.object(t, "bounded", launch):
            return t.request(op, time.monotonic()+10, {} if op == "chat" else None, t.today(),
                             source=fixture_credentials())

    def test_hosts(self):
        self.server.fixed = (200, b'{}')
        for op in ('catalog', 'read', 'chat'):
            self.run_worker(op)
        self.assertEqual([q[2] for q in self.server.calls],
                         [None]+["Bearer "+v for v in fixture_credentials().values()])
        with patch.object(t, "LIVE_ENABLED", True), patch.object(http.client, "HTTPSConnection") as conn:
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

    def test_40_processes(self):
        ctx = mp.get_context("spawn")
        ready, q = ctx.Barrier(40), ctx.Queue()
        jobs = [ctx.Process(target=contender, args=(self.port, n, ready, q)) for n in range(40)]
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
        count = l.load_state(self.server.raw)["days"][DAY]
        print("CAS", len(jobs), "processes,", self.server.conflicts, "conflicts,",
              results.count("reserved"), "reserved,", results.count("quota"), "quota, ledger", count)
        data = l.load_state(self.server.raw)
        self.assertEqual({p: l.product_used(data, DAY, p) for p in CAPS}, dict(CAPS))
        self.assertGreater(self.server.conflicts, 0)
        self.assertEqual((results.count("reserved"), results.count("quota"), count, self.server.writes),
                         (32, 8, 32, 32))

    def test_utc_guard_in_worker(self):
        with patch.object(t, "LIVE_ENABLED", True), patch.object(
                http.client, "HTTPSConnection", local_connection(self.port)):
            with self.assertRaisesRegex(t.Stop, "utc_changed"):
                t.exchange("chat", {}, {"OPENROUTER_API_KEY":fixture_credentials()["OPENROUTER_API_KEY"]},
                           time.monotonic()+10, "2000-01-01")
        self.assertFalse(self.server.calls)

    def test_timeout_waiting_for_worker(self):
        with self.assertRaisesRegex(t.Stop, "deadline"):
            t.bounded([sys.executable, "-c", "import time; time.sleep(10)"],
                      b'', time.monotonic()+.10)

    def test_required_headers(self):
        self.server.fixed = (200, b'{}')
        for op in ("read", "catalog", "chat"):
            self.run_worker(op)
        with patch.object(t, "LIVE_ENABLED", True), patch.object(
                http.client, "HTTPSConnection", local_connection(self.port)):
            t.exchange("write", {"branch":"research/ai-team-pro"},
                       {"GITHUB_TOKEN":fixture_credentials()["GITHUB_TOKEN"]}, time.monotonic()+3, None)
        self.assertEqual([c[0] for c in self.server.calls], ["GET", "GET", "POST", "PUT"])
        for i, (_, _, _, headers) in enumerate(self.server.calls):
            self.assertEqual(headers["User-Agent"], "AI-Team-Pro/0.6")
            if i in (0, 3):
                self.assertEqual(headers["Accept"], "application/vnd.github+json")
                self.assertEqual(headers["X-GitHub-Api-Version"], "2026-03-10")
            else:
                self.assertEqual(headers["Accept"], "application/json")
                self.assertIsNone(headers["X-GitHub-Api-Version"])
