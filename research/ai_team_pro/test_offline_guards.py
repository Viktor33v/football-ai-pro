"""Regression tests for V0.5 audit blockers; no external connections."""
import json
import os
import time
import unittest
from unittest.mock import MagicMock, patch

import coordinator as c
import ledger as l
import transport as t
from test_qualification import DAY, Memory, Simulation


class OfflineGuards(unittest.TestCase):
    def test_github_headers_and_scope(self):
        connection = MagicMock()
        response = connection.getresponse.return_value
        response.status = 200
        response.read.return_value = b"{}"
        with patch.object(t, "LIVE_ENABLED", True), patch.object(
                t.http.client, "HTTPSConnection", return_value=connection) as https:
            for op, body in (("read", None), ("write", {"branch": t.BRANCH})):
                t.exchange(op, body, dict.fromkeys(["GITHUB_TOKEN"], "unit-g"), time.monotonic()+10, DAY)
                self.assertEqual(https.call_args.args[0], t.GITHUB)
                method, path, payload, headers = connection.request.call_args.args
                self.assertEqual(method, t.ROUTES[op][1])
                self.assertEqual(path, t.ROUTES[op][2])
                self.assertEqual(headers["User-Agent"], "AI-TEAM-PRO-research/0.5")
                self.assertEqual(headers["Accept"], "application/vnd.github+json")
                self.assertEqual(headers["X-GitHub-Api-Version"], "2022-11-28")
            t.exchange("catalog", None, {}, time.monotonic()+10, DAY)
            headers = connection.request.call_args.args[3]
            self.assertNotIn("Authorization", headers)
            self.assertNotIn("X-GitHub-Api-Version", headers)
            self.assertEqual(headers["Accept"], "application/json")

    def test_missing_key_cannot_reserve(self):
        for missing in ("GITHUB_TOKEN", "OPENROUTER_API_KEY"):
            for invalid in ("", "  ", "unit\nvalue", "unit value"):
                with self.subTest(missing=missing, invalid=repr(invalid)):
                    store = Memory()
                    sim = Simulation()
                    env = dict(zip(("GITHUB_TOKEN", "OPENROUTER_API_KEY"), ("unit-g", "unit-r")))
                    env[missing] = invalid
                    def worker(cmd, payload, end):
                        op, body, credentials, deadline, day = json.loads(payload)
                        if op == "catalog":
                            return b"OK\n" + json.dumps({"data": sim.rows}).encode()
                        raise t.Stop("credential_scope")
                    with patch.dict(os.environ, env, clear=True), patch.object(t, "LIVE_ENABLED", True), patch.object(t, "bounded", side_effect=worker) as launch:
                        with self.assertRaisesRegex(t.Stop, "^credential_scope$"):
                            c.run(store=store, clock=lambda: DAY)
                    self.assertEqual((store.reads, store.writes, launch.call_count), (0, 0, 0))
                    self.assertEqual(l.load_state(store.raw)["days"], {})

    def test_one_post_and_resume(self):
        sim = Simulation()
        for n in range(1, 7):
            summary = sim.run(post_limit=1)
            self.assertEqual(len(sim.posts), n)
            self.assertEqual(l.load_state(sim.store.raw)["days"][DAY], n)
        self.assertEqual(summary["passed"], list(c.MODELS))
        sim.run(post_limit=1)
        self.assertEqual((len(sim.posts), sim.gets), (6, 6))

    def test_retry_consumes_next_run(self):
        sim = Simulation()
        sim.answers = ["{}", None]
        first = sim.run(post_limit=1)
        self.assertEqual(len(sim.posts), 1)
        self.assertEqual(first["results"]["0:math"][0]["status"], "NOT_EVALUATED")
        second = sim.run(post_limit=1)
        self.assertEqual(len(sim.posts), 2)
        self.assertEqual([e["status"] for e in second["results"]["0:math"]],
                         ["NOT_EVALUATED", "PASS"])

    def test_invalid_post_limits(self):
        for invalid in (True, 0, -1, 13, 1.5, "1"):
            sim = Simulation()
            with self.assertRaisesRegex(t.Stop, "^post_limit$"):
                sim.run(post_limit=invalid)
            self.assertEqual((sim.store.reads, sim.store.writes, sim.gets), (0, 0, 0))

    def test_real_transport_short_deadline_before_reservation(self):
        sim = Simulation()
        env = dict(zip(("GITHUB_TOKEN", "OPENROUTER_API_KEY"), ("unit-g", "unit-r")))
        def worker(cmd, payload, end):
            op = json.loads(payload)[0]
            self.assertEqual(op, "catalog")
            return b"OK\n" + json.dumps({"data": sim.rows}).encode()
        with patch.dict(os.environ, env, clear=True), patch.object(t, "LIVE_ENABLED", True), patch.object(t, "bounded", side_effect=worker):
            with self.assertRaisesRegex(t.Stop, "^insufficient_time$"):
                c.run(store=sim.store, seconds=10, clock=lambda: DAY)
        self.assertEqual(sim.store.writes, 0)

    def test_default_transport_one_post_per_run(self):
        sim = Simulation()
        env = dict(zip(("GITHUB_TOKEN", "OPENROUTER_API_KEY"), ("unit-g", "unit-r")))
        def worker(cmd, payload, end):
            op, body, credentials, deadline, day = json.loads(payload)
            reply = sim.send(op, end, body, day)
            return b"OK\n" + json.dumps(reply).encode()
        with patch.dict(os.environ, env, clear=True), patch.object(t, "LIVE_ENABLED", True), patch.object(t, "bounded", side_effect=worker):
            with self.assertRaisesRegex(t.Stop, "^post_limit$"):
                c.run(store=sim.store, clock=lambda: DAY, post_limit=2)
            self.assertFalse(sim.posts)
            for count in range(1, 7):
                result = c.run(store=sim.store, clock=lambda: DAY)
                self.assertEqual(len(sim.posts), count)
                self.assertEqual(l.load_state(sim.store.raw)["days"][DAY], count)
        self.assertEqual(result["passed"], list(c.MODELS))

    def test_key_removed_after_catalog(self):
        sim = Simulation()
        env = dict(zip(("GITHUB_TOKEN", "OPENROUTER_API_KEY"), ("unit-g", "unit-r")))
        def worker(cmd, payload, end):
            self.assertEqual(json.loads(payload)[0], "catalog")
            os.environ.pop("OPENROUTER_API_KEY")
            return b"OK\n" + json.dumps({"data": sim.rows}).encode()
        with patch.dict(os.environ, env, clear=True), patch.object(t, "LIVE_ENABLED", True), patch.object(t, "bounded", side_effect=worker):
            with self.assertRaisesRegex(t.Stop, "^credential_scope$"):
                c.run(store=sim.store, clock=lambda: DAY)
        self.assertEqual(sim.store.writes, 0)

    def test_direct_request_blocks_invalid_credential(self):
        with patch.dict(os.environ, dict(zip(("GITHUB_TOKEN", "OPENROUTER_API_KEY"), (" ", ""))), clear=True), patch.object(t, "LIVE_ENABLED", True), patch.object(t, "bounded") as launch:
            for op in ("read", "chat"):
                with self.assertRaisesRegex(t.Stop, "^credential_scope$"):
                    t.request(op, time.monotonic()+5)
            launch.assert_not_called()

    def test_gate_remains_locked(self):
        self.assertFalse(t.LIVE_ENABLED)
        with self.assertRaisesRegex(t.Stop, "^live_locked$"):
            c.run()
