from datetime import date, timedelta
import json
from pathlib import Path
import subprocess
import sys
import time
import unittest
from unittest.mock import patch

import benchmark
import canary
import coordinator as c
from gateway import Gateway
from ledger import Ledger, encode, load_state
from registry import CAPS, MODELS, NEMOTRON, GEMMA, FLINT, slot_id
from tasks import shadow
from test_qualification import DAY, Simulation, Memory, fixture_credentials
from transport import Stop


def ledger(store, day=DAY, rid=DAY):
    return Ledger(store, rid, time.monotonic()+5, lambda: day)


class Slots(unittest.TestCase):
    def test_one_slot(self):
        sim = Simulation()
        for n in range(6):
            summary = sim.run(one_slot=True)
            self.assertEqual(summary["attempts"], 1)
            self.assertEqual(len(sim.posts), n+1)
        self.assertEqual(summary["passed"], list(MODELS))
        summary = sim.run(one_slot=True)
        self.assertEqual(summary["attempts"], 0)
        self.assertEqual(sim.gets, 6)

    def test_retry_is_next_invocation(self):
        sim = Simulation()
        sim.answers = ['{}']*2
        sim.run(one_slot=True)
        self.assertEqual(len(sim.posts), 1)
        sim.run(one_slot=True)
        self.assertEqual(sim.posts[0], sim.posts[1])
        sim.run(one_slot=True)
        self.assertNotEqual(sim.posts[1]["model"], sim.posts[2]["model"])

    def test_reordering(self):
        sim = Simulation()
        sim.run(one_slot=True)
        order = (GEMMA, FLINT, NEMOTRON)
        with patch.object(c, "MODELS", order):
            for _ in range(5):
                summary = sim.run(one_slot=True)
            self.assertEqual(summary["passed"], list(order))
        self.assertEqual([p["model"] for p in sim.posts[:3]], [NEMOTRON, GEMMA, FLINT])
        self.assertTrue(all(key.split("|")[1] in MODELS for key in summary["results"]))

    def test_migrate(self):
        item = dict(day=DAY, status="PENDING", reason="reserved", hits=None)
        old = dict(version=5, days={DAY:1}, runs={DAY:{"1:math":[item]}})
        store = Memory(old)
        state = ledger(store)
        self.assertEqual(state.entries(slot_id(FLINT,"math"))[0]["status"], "PENDING")
        state.reserve(slot_id(GEMMA, "math"))
        new = load_state(store.raw)
        self.assertEqual((new["days"][DAY], new["version"]), (2,7))
        old["runs"][DAY]["3:math"] = [item]
        with self.assertRaisesRegex(Stop,"ledger_invalid"):
            load_state(encode(old))

    def test_resolve_pending(self):
        store = Memory()
        rec = ledger(store)
        key = slot_id(GEMMA, "math")
        rec.reserve(key)
        attempt = rec.entries(key)[0]["id"]
        with self.assertRaisesRegex(Stop, "evidence_required"):
            rec.resolve(key, attempt, "free text", "")
        with self.assertRaisesRegex(Stop, "checkpoint_conflict"):
            rec.resolve(key, "wrong", "confirmed_sent", "a"*64)
        rec.resolve(key, attempt, "abandoned_unknown", "a"*64)
        saved = ledger(store)
        closed = saved.entries(key)[0]
        self.assertEqual(closed["status"], "CLOSED")
        self.assertEqual(closed["resolution"], dict(reason="abandoned_unknown", day=DAY, evidence_sha256="a"*64))
        self.assertEqual(saved.state["days"][DAY], 1)
        with self.assertRaisesRegex(Stop, "already_claimed"):
            saved.reserve(key)
        with self.assertRaisesRegex(Stop, "checkpoint_conflict"):
            rec.resolve(key, attempt, "confirmed_unsent", "a"*64)

    def test_pending_retained(self):
        store = Memory()
        key = slot_id(FLINT, "math")
        ledger(store).reserve(key)
        later = "2031-01-01"
        with self.assertRaisesRegex(Stop, "already_claimed"):
            ledger(store, later, later).reserve(key)
        ledger(store, later, later).reserve(slot_id(GEMMA, "math"))
        old = ledger(store, later)
        self.assertEqual(old.entries(key)[0]["status"], "PENDING")
        self.assertEqual(old.state["days"][DAY], 1)

    def test_receipt_owner(self):
        store = Memory()
        key = slot_id(GEMMA, "math")
        ledger(store).reserve(key)
        with self.assertRaisesRegex(Stop,"checkpoint_conflict"):
            ledger(store).finish(key, dict(status="PASS",hits=5))

    def test_cancel_no_refund(self):
        store = Memory()
        key = slot_id(FLINT, "math")
        rec = ledger(store)
        rec.reserve(key)
        rec.resolve(key,rec.entries(key)[0]["id"],"confirmed_unsent","d"*64)
        self.assertEqual(rec.state["days"][DAY], 1)

    def test_limit_and_caps(self):
        self.assertEqual(dict(CAPS), dict(research=12,football=8,tactic=6,gol=6))
        store = Memory()
        used = 0
        for product in CAPS:
            key = slot_id(NEMOTRON, "math" if product=="research" else "shadow", product)
            for i in range(CAPS[product]+1):
                rid = (date.fromisoformat(DAY)-timedelta(days=i)).isoformat()
                obj = ledger(store, rid=rid)
                if i == CAPS[product]:
                    with self.assertRaisesRegex(Stop, "^quota$" if used==32 else "^product_quota$"):
                        obj.reserve(key)
                else:
                    obj.reserve(key)
                    obj.finish(key, dict(status="PASS", hits=5 if product == "research" else 1, reason="ok"))
                    used += 1
        self.assertEqual(load_state(store.raw)["days"][DAY], 32)

    def test_product_gateway(self):
        sim = Simulation()
        broker = Gateway(ledger(sim.store), sim.send, fixture_credentials())
        broker.prepare([FLINT])
        body = c.body_for(FLINT, 0, [])
        broker.post("football", FLINT, "shadow", body, lambda _: dict(status="PASS", hits=1))
        with self.assertRaisesRegex(Stop,"slot_limit"):
            broker.post("tactic", FLINT, "shadow", body, lambda _: dict(status="PASS", hits=1))
        self.assertEqual(len(sim.posts), 1)
        self.assertIn(slot_id(FLINT,"shadow","football"),ledger(sim.store).state["runs"][DAY])

    def test_no_paid_or_fallback(self):
        sim = Simulation()
        broker = Gateway(ledger(sim.store), sim.send, fixture_credentials())
        body = c.body_for(GEMMA, 0, [])
        for change in [dict(model="unknown"),dict(models=[]),dict(provider={}),dict(plugins=[{}])]:
            with self.assertRaisesRegex(Stop,"routing_policy"):
                broker.post("research", GEMMA, "math", dict(body,**change), None)
        self.assertEqual(sim.store.writes, 0)

    def test_canary_definition(self):
        self.assertFalse(canary.CANARY_ENABLED)
        body = canary.payload(GEMMA)
        self.assertEqual(body["max_tokens"], 64)
        self.assertEqual(len(body["messages"]), 1)
        self.assertEqual(body["provider"]["allow_fallbacks"], False)
        self.assertTrue(body["response_format"]["json_schema"]["strict"])


class Shadow(unittest.TestCase):
    def setUp(self):
        self.data = dict(home=1.6,away=1.1,corners=9.5,cards=3.2,first=1.15,second=1.55)

    def test_three(self):
        raw = json.dumps(self.data)
        result = shadow(raw)
        self.assertEqual(set(result), {"football","tactic","gol"})
        self.assertEqual(json.loads(raw), self.data)
        expected = benchmark.reference()
        self.assertAlmostEqual(result["football"]["goals_over25"], expected["over25"], 14)
        self.assertAlmostEqual(result["football"]["both_score"], expected["btts"]-.088*expected["poisson_00"], 14)
        for product in ("tactic","gol"):
            for k, v in result[product].items():
                self.assertAlmostEqual(v,expected[k],14)

    def test_reject_inputs(self):
        for value in (True, -1, None, "7", float("nan"),float("inf"), 31):
            with self.assertRaises(ValueError):
                shadow(json.dumps(dict(self.data,cards=value)))
        for raw in ("{}","[]",json.dumps(dict(self.data, user_id="private-test"))," "*4097):
            with self.assertRaises(ValueError):
                shadow(raw)

    def test_offline_cli(self):
        here = Path(__file__).resolve().parent
        path = here/"shadow.example.json"
        data = path.read_bytes()
        output = subprocess.check_output([sys.executable,"-B","-S",str(here/"coordinator.py"),
                                          "--shadow", str(path)], timeout=4)
        self.assertEqual(json.loads(output), shadow(data))
        self.assertEqual(path.read_bytes(), data)
