"""Replay, quota, migration and wire regressions. No external IO."""
from decimal import Decimal
import time
import unittest
from unittest.mock import patch

import benchmark
import coordinator
import gateway
import ledger as l
from registry import NEMOTRON, FLINT, GEMMA, slot_id
from test_qualification import DAY, Memory, Simulation, fixture_credentials
from test_v06 import ledger
import transport as t

MATH = slot_id(NEMOTRON, "math")
LATER = "2030-04-01"


def entry(status="PENDING", hits=None, reason="reserved", day=DAY, serial=1):
    return dict(day=day, status=status, hits=hits, reason=reason, id=f"{serial:032x}")


def fixture(*history, used=1):
    return dict(version=6, days={DAY:used}, runs={DAY:{MATH:list(history)}})


class Replay(unittest.TestCase):
    def assert_quarantined(self, code, **change):
        sim = Simulation()
        old = sim.send
        if not change:
            sim.answers = [t.Stop(code)]

        def send(*args):
            got = old(*args)
            return dict(got, **change) if args[0] == "chat" else got

        with patch.object(sim, "send", send), self.assertRaisesRegex(t.Stop, "^"+code+"$"):
            sim.run()
        self.assertEqual((len(sim.posts), sim.store.writes), (1, 1))
        self.assertEqual(l.load_state(sim.store.raw)["runs"][DAY][MATH][0]["status"], "PENDING")
        for now in (DAY, LATER):
            sim.day = now
            report = sim.run()
            self.assertIn(MATH, report["blocked"])
            self.assertEqual([p['model'] for p in sim.posts].count(NEMOTRON), 1)
        self.assertIn(DAY, l.load_state(sim.store.raw)["days"])

    def test_bad_envelopes_stay_pending(self):
        for choices, code in [(None,"invalid_choices"), ([],"invalid_choices"),
                              ([None],"invalid_choices"), ([{},{}],"invalid_choices"),
                              ([{}],"missing_message"),
                              ([dict(error=dict(code="429"))],"router_429"),
                              ([dict(message=dict(error={}))],"provider_error"),
                              ([dict(message=dict(content="{}"),finish_reason="error")],"unfinished"),
                              ([dict(message=dict(content="{}"))],"unfinished"),
                              ([dict(message={}, finish_reason="stop")],"empty_content"),
                              ([dict(message=dict(content=" "),finish_reason="stop")],"empty_content")]:
            with self.subTest(code=code):
                self.assert_quarantined(code,choices=choices)

    def test_transport_stops(self):
        for code in ("router_429", "router_http_409", "router_http_402", "router_http_500", "router_redirect",
                     "invalid_json", "deadline", "transport_failed", "http_incomplete", "worker_protocol"):
            with self.subTest(code=code):
                self.assert_quarantined(code)

    def test_cost_or_identity_uncertain(self):
        self.assert_quarantined("cost_unconfirmed", usage={})
        self.assert_quarantined("byok_unconfirmed", usage={"cost":0})
        self.assert_quarantined("model_mismatch", model=FLINT)
        self.assert_quarantined("router_429", error={"code":429})

    def test_only_definitive_retry(self):
        for raw in ('{"a":', '{"x":1,"x":2}', '{"x":NaN}', chr(96)*3+'json', '{"a":1e999}'):
            sim = Simulation()
            sim.answers = [raw]
            first = sim.run(one_slot=True)["diagnostics"][0]
            self.assertEqual((first["status"],first["hits"]), ("NOT_EVALUATED",None))
            with self.assertRaisesRegex(t.Stop,"already_claimed"):
                ledger(sim.store).reserve(MATH)
            sim.run(one_slot=True)
            self.assertEqual([p["model"] for p in sim.posts], [NEMOTRON, FLINT])

    def test_stale_caller_cannot_consume_retry(self):
        store = Memory()
        winner, stale = ledger(store), ledger(store)
        winner.reserve(MATH)
        winner.finish(MATH, dict(status="NOT_EVALUATED",hits=None,reason="field_set"))
        with self.assertRaisesRegex(t.Stop, "already_claimed"):
            stale.reserve(MATH)
        self.assertEqual(store.writes, 2)
        ledger(store).reserve(MATH)
        self.assertEqual(l.load_state(store.raw)["days"], {DAY:2})

    def test_lost_finish_ack(self):
        for committed in (True, False):
            sim = Simulation()
            old = sim.store.cas
            def cas(*args):
                if sim.store.writes == 1:
                    if committed:
                        old(*args)
                    raise t.Stop("cas_unconfirmed")
                old(*args)
            with patch.object(sim.store, "cas", cas), self.assertRaisesRegex(t.Stop,"cas_unconfirmed"):
                sim.run()
            self.assertEqual(len(sim.posts), 1)
            sim.run()
            self.assertEqual(sum(p["model"] == NEMOTRON and
                                 p["response_format"]["json_schema"]["name"] == "math"
                                 for p in sim.posts), 1)
            self.assertEqual(l.load_state(sim.store.raw)["runs"][DAY][MATH][0]["status"],
                             "PASS" if committed else "PENDING")

    def test_manual_unknown_never_grants_retry(self):
        store = Memory(fixture(entry()))
        ledger(store).resolve(MATH, entry()["id"], "abandoned_unknown", "b"*64)
        with self.assertRaisesRegex(t.Stop, "already_claimed"):
            ledger(store, LATER, LATER).reserve(MATH)
        self.assertEqual(l.load_state(store.raw)["days"], {DAY:1})

    def test_truncated_json_never_replayed_on_new_date(self):
        sim = Simulation()
        sim.answers = ['{"sum":']
        first = sim.run(one_slot=True)
        self.assertEqual(first["diagnostics"][0]["reason"],"truncated_json")
        sim.day = LATER
        self.assertIn(MATH, sim.run()["blocked"])
        self.assertEqual([p["model"] for p in sim.posts].count(NEMOTRON),1)

    def test_timeout_after_dispatch(self):
        sim = Simulation()
        sim.answers = [TimeoutError("private-test")]
        with self.assertRaisesRegex(t.Stop,"^deadline$"):
            sim.run()
        sim.day = LATER
        self.assertIn(MATH, sim.run()["blocked"])
        self.assertEqual([p["model"] for p in sim.posts].count(NEMOTRON),1)

    def test_expired_after_reservation(self):
        sim = Simulation()
        before = sim.store.cas
        def cas(*a):
            before(*a)
            time.sleep(.04)
        with patch.object(sim.store,"cas",cas), patch.object(
                coordinator, "watchdog", __import__("contextlib").nullcontext), \
                self.assertRaisesRegex(t.Stop,"deadline"):
            sim.run(seconds=.02)
        self.assertFalse(sim.posts)
        self.assertEqual(sim.store.writes, 1)
        sim.day = LATER
        self.assertIn(MATH,sim.run()["blocked"])
        self.assertFalse(any(p["model"] == NEMOTRON for p in sim.posts))


class Migration(unittest.TestCase):
    def test_migrate_only_on_commit(self):
        item = entry()
        del item["id"]
        store = Memory(dict(version=5, days={DAY:3}, runs={DAY:{"0:math":[item]}}))
        before = store.raw
        initial = ledger(store)
        original_id = initial.entries(MATH)[0]["id"]
        self.assertEqual(ledger(store).entries(MATH)[0]["id"], original_id)
        with self.assertRaisesRegex(t.Stop, "already_claimed"):
            initial.reserve(MATH)
        self.assertEqual((store.raw,store.writes), (before,0))
        initial.reserve(slot_id(FLINT,"math"))
        data = l.load_state(store.raw)
        self.assertEqual((data["version"],data["days"],data["unattributed"]), (7,{DAY:4},{DAY:2}))
        self.assertEqual(data["runs"][DAY][MATH], [dict(item,id=original_id)])
        self.assertEqual(l.encode(data),store.raw)

    def test_v6_ambiguous_kept(self):
        for reason in ("invalid_choices", "missing_content", "unfinished", "unknown"):
            old = entry("NOT_EVALUATED", None, reason)
            store = Memory(fixture(old))
            record = ledger(store, LATER, LATER)
            with self.assertRaisesRegex(t.Stop, "already_claimed"):
                record.reserve(MATH)
            record.reserve(slot_id(FLINT,"math"))
            self.assertEqual(l.load_state(store.raw)["runs"][DAY][MATH], [old])

    def test_two_legacy_attempts_resolved_by_id(self):
        first = entry("NOT_EVALUATED",None,"invalid_choices")
        second = entry("PASS",5,"ok",serial=2)
        store = Memory(fixture(first, second, used=2))
        rec = ledger(store)
        self.assertTrue(l.blocked(rec.state,MATH))
        rec.resolve(MATH,first["id"],"confirmed_sent","c"*64)
        data = l.load_state(store.raw)
        self.assertFalse(l.blocked(data,MATH))
        self.assertEqual(data["days"],{DAY:2})
        old, newer = data["runs"][DAY][MATH]
        self.assertEqual((old["reason"],old["status"],newer),("invalid_choices","CLOSED",second))

    def test_malformed_legacy(self):
        item = entry()
        del item["id"]
        for key, data in [("01:math",[item]), ("0:shape",[item]), ("3:math",[item]),
                          ("0:math",{}), ("0:math",[entry()]), ("0:math",[]),
                          ("1:full",[item]), ("1:math",[dict(item,status="CLOSED")])]:
            store = Memory(dict(version=5, days={DAY:1},runs={DAY:{key:data}}))
            with self.assertRaisesRegex(t.Stop,"ledger_invalid"):
                ledger(store)
            self.assertEqual(store.writes,0)

    def test_checksum_before_migration(self):
        old = Memory(fixture(entry(), used=12))
        old.raw = old.raw.replace(b":12", b":11")
        with self.assertRaisesRegex(t.Stop,"ledger_invalid"):
            ledger(old)
        self.assertEqual(old.writes,0)

    def test_corrupt_history(self):
        for bad in [entry("PASS",5,"values"), entry("FAIL",5,"values"),
                    entry("NOT_EVALUATED",None,"ok"),entry("PASS",True,"ok"),
                    entry("FAIL",4,"inconsistent"), entry("PENDING",1)]:
            with self.assertRaisesRegex(t.Stop,"ledger_invalid"):
                l.load_state(l.encode(fixture(bad)))
        dup = fixture(entry(), used=2)
        dup["runs"][DAY][slot_id(GEMMA,"math")] = [entry()]
        with self.assertRaisesRegex(t.Stop,"ledger_invalid"):
            l.load_state(l.encode(dup))

    def test_backwards_attempt_dates(self):
        first = entry("NOT_EVALUATED",None,"field_set",day=LATER)
        second = entry(serial=2)
        for state in (fixture(first,second), fixture(entry("PASS",5,"ok",day=LATER))):
            state["days"][LATER] = 1
            if len(state["runs"][DAY][MATH]) == 1:
                state["runs"][DAY][slot_id(NEMOTRON,"full")] = [second]
            with self.assertRaisesRegex(t.Stop,"ledger_invalid"):
                l.load_state(l.encode(state))

    def test_attribution_and_quotas(self):
        state = l.load_state(l.encode(fixture(entry(), used=12)))
        self.assertEqual(l.product_used(state, DAY,"research"),12)
        for invalid in ({}, {DAY:True}, {DAY:11.0}, {DAY:12}, {"other":11}):
            with self.assertRaisesRegex(t.Stop,"ledger_invalid"):
                l.load_state(l.encode(dict(state, unattributed=invalid)))
        sim = Simulation()
        sim.store = Memory(state)
        with self.assertRaisesRegex(t.Stop,"product_quota"):
            sim.run()
        self.assertEqual((sim.store.writes,sim.gets,len(sim.posts)),(0,0,0))

    def test_over_product_limit_rejected_even_if_resigned(self):
        rows = {f"2030-01-{i:02}":{slot_id(GEMMA,"shadow","gol"):[
            entry("PASS",1,"ok", day="2030-01-07",serial=i)]} for i in range(1,8)}
        with self.assertRaisesRegex(t.Stop,"ledger_invalid"):
            l.load_state(l.encode(dict(version=6,days={"2030-01-07":7},runs=rows)))

    def test_retention_does_not_reset_debt(self):
        state = fixture(entry(),used=3)
        state["runs"]["2030-01-01"] = {MATH:[entry("PASS",5,"ok",serial=2)]}
        store = Memory(state)
        ledger(store,LATER,LATER).reserve(slot_id(GEMMA,"math"))
        state = l.load_state(store.raw)
        self.assertEqual(state["days"][DAY],3)
        self.assertEqual(state["unattributed"],{DAY:2})
        self.assertEqual(state["runs"][DAY][MATH],[entry()])

    def test_mutation_of_view_does_not_refund(self):
        store = Memory(dict(version=6,days={DAY:32},runs={}))
        record = ledger(store)
        record.state["days"].clear()
        record.state["unattributed"].clear()
        with self.assertRaisesRegex(t.Stop,"^quota$"):
            record.reserve(MATH)
        self.assertEqual(store.writes,0)


class Wire(unittest.TestCase):
    def test_strict_json(self):
        for raw in (b'\xff', b'"\xed\xa0\x80"', b'"\\ud800"', b'{"\\udfff":0}', b'{"a":1e999}',
                    b'{"x":{"a":1,"\\u0061":0}}', b'{"a":0}{}', b'["a",NaN]',
                    b'1e99999999999999999999999999999', b'1'*513, b'['*70+b']'*70,
                    b'['*2000+b']'*2000, b'\xff\xfe{\x00}\x00'):
            with self.subTest(length=len(raw)), self.assertRaisesRegex(t.Stop,"^invalid_json$"):
                t.decode(raw)
        self.assertEqual(t.decode(b'"\\ud834\\udd1e"'), "\U0001d11e")

    def test_price_never_rounds_to_zero(self):
        cost = t.decode(b'{"cost":1e-400}')["cost"]
        self.assertEqual(cost,Decimal("1e-400"))
        self.assertFalse(gateway.zero(cost))
        with self.assertRaises(ValueError):
            benchmark.parse("1e-400")

    def test_bad_worker_protocol(self):
        for data in (b"", b"{}", b"null", b'["cas_conflict",null]', b'["private-test",0]',
                     b'["router_429",true]', b'["router_429",-1]', b'["github_429",null]'):
            with self.assertRaisesRegex(t.Stop,"^worker_protocol$"):
                t.worker_error(data,"chat")
        with self.assertRaisesRegex(t.Stop,"^cas_conflict$"):
            t.worker_error(b'["cas_conflict",null]',"write")

    def test_no_cas_reread_after_timeout(self):
        store = Memory()
        record = ledger(store)
        with patch.object(store, "cas", side_effect=t.Stop("cas_conflict")), \
                patch.object(l.random, "uniform", return_value=.001), \
                patch.object(l.time,"sleep",side_effect=lambda _:setattr(record,"end",time.monotonic()-1)), \
                self.assertRaisesRegex(t.Stop,"deadline"):
            record.reserve(MATH)
        self.assertEqual(store.reads,1)

    def test_no_read_after_deadline(self):
        store = Memory()
        with self.assertRaisesRegex(t.Stop,"deadline"):
            l.Ledger(store, DAY, time.monotonic()-1, lambda: DAY)
        self.assertEqual(store.reads,0)

    def test_invalid_timeout_types(self):
        for value in (True, "120", None, [], 10**400):
            with self.assertRaisesRegex(t.Stop,"deadline"):
                Simulation().run(seconds=value)

    def test_catalog_error_priority(self):
        sim = Simulation()
        with patch.object(sim,"send",return_value=dict(error={"code":429},data=sim.rows)), \
                self.assertRaisesRegex(t.Stop,"router_429"):
            sim.run()
        self.assertEqual(sim.store.writes,0)

    def test_nested_429_without_usage(self):
        with self.assertRaisesRegex(t.Stop,"^router_429$"):
            gateway.evaluate_contract({"choices":[{"error":{"code":429}}]},NEMOTRON)

    def test_unserializable_body_before_debit(self):
        sim = Simulation()
        broker = gateway.Gateway(ledger(sim.store), sim.send, fixture_credentials())
        broker.prepare([NEMOTRON])
        body = coordinator.body_for(NEMOTRON,0,[])
        for key,flag in (("require_parameters",1),("allow_fallbacks",0)):
            invalid = dict(body, provider=dict(body["provider"], **{key:flag}))
            with self.assertRaisesRegex(t.Stop,"routing_policy"):
                broker.post("research",NEMOTRON,"math",invalid,None)
        with self.assertRaisesRegex(t.Stop,"payload_invalid"):
            broker.post("research",NEMOTRON,"math",dict(body,temperature=float("nan")),None)
        self.assertEqual((sim.store.writes,len(sim.posts)), (0,0))
