import json
import transport
import time
import unittest

from unittest.mock import patch

import benchmark as b
import coordinator as c
import ledger as l
from transport import Stop
from registry import slot_id, CAPS
from datetime import date, timedelta

DAY = "2030-01-02"


def fixture_credentials():
    return dict(zip(("GITHUB_TOKEN", "OPENROUTER_API_KEY"),
                    ("github_"+"pat_"+"g"*80, "sk-"+"or-v1-"+"a"*64)))


def empty():
    return dict(version=6, days={}, runs={})


class Memory:
    def __init__(self, state=None):
        self.raw = l.encode(empty() if state is None else state)
        self.writes = self.reads = 0

    def read(self, end):
        self.reads += 1
        return self.raw

    def cas(self, old, new, end):
        if old != self.raw:
            raise Stop("cas_conflict")
        self.writes += 1
        self.raw = new


class Simulation:
    def __init__(self):
        self.rows = [dict(id=m, pricing=dict(prompt="0", completion=0),
                          supported_parameters=["structured_outputs", "response_format", "seed", "reasoning"])
                     for m in c.MODELS]
        self.posts = []
        self.gets = 0
        self.answers = []
        self.store = Memory()
        self.day = DAY

    def send(self, op, end, body=None, day=None):
        if op == "catalog":
            self.gets += 1
            return dict(data=self.rows)
        assert op == "chat" and day == self.day
        self.posts.append(body)
        name = body['response_format']['json_schema']['name']
        raw = json.dumps(dict((s, fields) for s, _, fields in b.STAGES)[name])
        if self.answers:
            ans = self.answers.pop(0)
            if isinstance(ans, BaseException):
                raise ans
            if ans is not None:
                raw = ans
        return dict(model=body['model'], usage=dict(cost="0", is_byok=False),
                    choices=[dict(finish_reason="stop", message=dict(content=raw))])

    def run(self, **kw):
        kw.setdefault("one_slot", False)  # retain batch regression checks using the simulator only
        kw.setdefault("credentials", fixture_credentials())
        return c.simulate(store=self.store, clock=lambda: self.day, send=self.send, **kw)


class Qualification(unittest.TestCase):
    def test_success_and_resume(self):
        sim = Simulation()
        summary = sim.run()
        self.assertEqual(summary['passed'], list(c.MODELS))
        self.assertEqual([p['model'] for p in sim.posts], list(c.MODELS)*2)
        self.assertEqual(sim.gets, 1)
        self.assertEqual(sim.store.reads, 1)
        self.assertEqual(sim.store.writes, 12)
        self.assertEqual(l.load_state(sim.store.raw)['days'], {DAY: 6})
        self.assertEqual(sim.run()['passed'], summary['passed'])
        self.assertEqual((len(sim.posts), sim.gets), (6, 1))

    def test_prompt_and_route(self):
        sim = Simulation()
        sim.run()
        for i, post in enumerate(sim.posts):
            stage = i//3
            self.assertEqual(post['messages'], [dict(role='user', content=b.STAGES[stage][1])])
            self.assertEqual(post['response_format'], b.schema(stage))
            self.assertEqual(post['temperature'], 0)
            self.assertEqual(post['seed'], 42)
            self.assertEqual(post['reasoning']['effort'], 'low')
            self.assertEqual(post['provider'], dict(require_parameters=True, allow_fallbacks=False,
                             max_price=dict(prompt="0", completion="0", request="0")))
            self.assertNotIn('models', post)
        self.assertGreater(sim.posts[3]['max_tokens'], sim.posts[0]['max_tokens'])
        for v in b.reference().values():
            self.assertNotIn(str(v), b.PROMPT)
        for k in ("seed", "reasoning"):
            self.assertNotIn(k, c.body_for(c.MODELS[0], 0, []))

    def test_one_repeat_only(self):
        sim = Simulation()
        sim.answers = ["{}", None]*6
        self.assertEqual(sim.run()['passed'], list(c.MODELS))
        sim.run()
        self.assertEqual(len(sim.posts), 12)
        self.assertEqual(l.load_state(sim.store.raw)['days'][DAY], 12)

    def test_no_vote_or_arithmetic_retry(self):
        sim = Simulation()
        bad = json.dumps(dict(b.STAGES[0][2], product=0))
        sim.answers = [bad, bad, None, None]
        self.assertEqual(sim.run()['passed'], [c.MODELS[2]])
        self.assertEqual(len(sim.posts), 4)

    def test_not_evaluated(self):
        sim = Simulation()
        sim.answers = ["{}"]*6
        self.assertEqual(sim.run()['passed'], [])
        sim.run()
        self.assertEqual(len(sim.posts), 6)
        self.assertEqual(sim.gets, 1)

    def test_429(self):
        sim = Simulation()
        sim.answers = [Stop("router_429", 90)]
        with self.assertRaisesRegex(Stop, "router_429") as err:
            sim.run()
        self.assertEqual(err.exception.retry_after, 90)
        self.assertEqual((len(sim.posts), sim.gets, sim.store.writes), (1, 1, 1))

    def test_catalog_429(self):
        sim = Simulation()
        with patch.object(sim, "send", side_effect=Stop("router_429")) as send:
            with self.assertRaisesRegex(Stop, "router_429"):
                sim.run()
            self.assertEqual((send.call_count, sim.store.writes), (1, 0))

    def test_unconfirmed(self):
        for response, reason in [
            ({}, "cost_unconfirmed"),
            (dict(usage=dict(cost=.00001)), "cost_unconfirmed"),
            (dict(usage=dict(cost=0, is_byok=False), model="wrong"), "model_mismatch"),
            (dict(usage=dict(cost=0, is_byok=True)), "byok_unconfirmed"),
            (dict(error=dict(code=429)), "router_429")]:
            with self.assertRaisesRegex(Stop, reason):
                c.evaluate(response, c.MODELS[0], 0)

    def test_unknown_blocks_posts(self):
        sim = Simulation()
        for row in sim.rows:
            del row['supported_parameters']
        self.assertEqual(len(sim.run()['diagnostics']), 3)
        self.assertEqual((sim.gets, len(sim.posts), sim.store.writes), (1, 0, 0))

    def test_all_prices_before_first_post(self):
        for price in ["0.01", False, "1e-400", "NaN", "Infinity", -1, None]:
            sim = Simulation()
            sim.rows[-1]["pricing"]["internal_reasoning"] = price
            with self.assertRaisesRegex(Stop, "price_unconfirmed"):
                sim.run()
            self.assertEqual((len(sim.posts), sim.store.writes), (0, 0))

    def test_crash_resume(self):
        sim = Simulation()
        sim.answers = [None, SystemExit("interrupted")]
        with self.assertRaises(SystemExit):
            sim.run()
        self.assertEqual(len(sim.posts), 2)
        sim.rows[1]['pricing']['completion'] = "1"
        result = sim.run()
        self.assertEqual(result['passed'], [c.MODELS[0], c.MODELS[2]])
        self.assertEqual(result['results'][slot_id(c.MODELS[1], "math")][0]['status'], "PENDING")
        self.assertEqual(len(sim.posts), 5)

    def test_resume_after_not_evaluated(self):
        sim = Simulation()
        old = sim.store.cas
        def interrupt(old_raw, new, end):
            old(old_raw, new, end)
            if sim.store.writes == 2:
                raise SystemExit
        sim.answers = ['{}']
        with patch.object(sim.store, 'cas', interrupt), self.assertRaises(SystemExit):
            sim.run()
        sim.run()
        self.assertEqual(len(sim.posts), 7)

    def test_deadline_includes_every_operation(self):
        sim = Simulation()
        send = sim.send
        def slow(*a):
            time.sleep(.03)
            return send(*a)
        start = time.monotonic()
        with patch.object(sim, 'send', slow), self.assertRaisesRegex(Stop, "deadline"):
            sim.run(seconds=.08)
        self.assertLess(time.monotonic()-start, .6)
        self.assertLessEqual(len(sim.posts), 2)
        with self.assertRaisesRegex(Stop, "deadline"):
            sim.run(seconds=121)

    def test_midnight(self):
        sim = Simulation()
        old = sim.store.cas
        def midnight(*a):
            old(*a)
            sim.day = "2030-01-03"
        with patch.object(sim.store, 'cas', midnight), self.assertRaisesRegex(Stop, "utc_changed"):
            sim.run()
        self.assertFalse(sim.posts)
        sim.run(run_id=DAY)
        self.assertEqual(l.load_state(sim.store.raw)['days'], {DAY: 1, sim.day: 4})


class LedgerTests(unittest.TestCase):
    def test_bad_counter(self):
        for used in (False, -1, 33, '0', None):
            with self.assertRaisesRegex(Stop, 'ledger_invalid'):
                l.load_state(l.encode(dict(version=6, days={DAY: used}, runs={})))
        for raw in (b'{}', b'null', b'{', b'{"version":5,"version":5,"days":{},"runs":{}}',
                    b'{"version":5,"days":{},"runs":{"2030-01-02":{slot_id(c.MODELS[0], "math"):[{}]}}}'):
            with self.assertRaisesRegex(Stop, "ledger_invalid"):
                l.load_state(raw)

    def test_quota_at_30(self):
        sim = Simulation()
        # 30 attributed receipts leave exactly two research attempts.
        for product, cap in CAPS.items():
            research = product == "research"
            for n in range(cap-2 if research else cap):
                rid = (date.fromisoformat(DAY)-timedelta(days=n+1)).isoformat()
                key = slot_id(c.MODELS[0], "math" if research else "shadow", product)
                rec = l.Ledger(sim.store, rid, time.monotonic()+5, lambda: DAY)
                rec.reserve(key)
                rec.finish(key, dict(status="PASS", hits=5 if research else 1, reason="ok"))
        self.assertEqual(l.load_state(sim.store.raw)['days'][DAY], 30)
        with self.assertRaisesRegex(Stop, '^quota$'):
            sim.run()
        self.assertEqual(len(sim.posts), 2)
        self.assertEqual(l.load_state(sim.store.raw)['days'][DAY], 32)

    def test_rotation(self):
        sim = Simulation()
        sim.store = Memory(dict(version=6, days={"2000-01-01": 32}, runs={}))
        sim.run()
        self.assertEqual(l.load_state(sim.store.raw)["days"], {DAY:6})
        with self.assertRaisesRegex(Stop, "run_date"):
            sim.run(run_id="2000-01-01")

    def test_stale_conflicts(self):
        store = Memory()
        end = time.monotonic()+5
        first = l.Ledger(store, DAY, end, lambda: DAY)
        second = l.Ledger(store, DAY, end, lambda: DAY)
        stale = store.raw
        first.reserve(slot_id(c.MODELS[0], "math"))
        with patch.object(store, 'read', side_effect=[stale, store.raw]):
            second.reserve(slot_id(c.MODELS[1], "math"))
        self.assertEqual(l.load_state(store.raw)["days"][DAY], 2)
        with self.assertRaisesRegex(Stop, 'already_claimed'):
            second.reserve(slot_id(c.MODELS[0], "math"))

    def test_cas_deadline(self):
        store = Memory()
        with patch.object(store, 'cas', side_effect=Stop("cas_conflict")):
            with self.assertRaisesRegex(Stop, "deadline"):
                c.simulate(store=store, send=Simulation().send, seconds=.03, clock=lambda: DAY, credentials=fixture_credentials())

    def test_cas_receipt(self):
        for result in (None, {}, {"content":{"sha":"bad"}, "commit":{"sha":"0"*40}}):
            with self.assertRaisesRegex(Stop, "cas_unconfirmed"):
                l.GitStore(lambda *a: result).cas(b'old', b'new', time.monotonic()+1)

    def test_checksum_and_structure(self):
        state = dict(version=6, days={DAY:12}, runs={})
        with self.assertRaisesRegex(Stop, "ledger_invalid"):
            l.load_state(l.encode(state).replace(b':12', b':11'))
        for broken in ([{}], [{"day":DAY, "status":"PASS", "hits":4, "reason":"ok"}]):
            with self.assertRaisesRegex(Stop, "ledger_invalid"):
                l.load_state(l.encode(dict(state, runs={DAY:{slot_id(c.MODELS[0], "math"):broken}})))

    def test_stale_body_sha(self):
        with self.assertRaisesRegex(Stop, "ledger_invalid"):
            l.GitStore(lambda *a: dict(content="e30=", sha="0"*40)).read(time.monotonic()+1)

    def test_ambiguous_commit_no_retry(self):
        sim = Simulation()
        old = sim.store.cas
        def crash(*args):
            old(*args)
            raise Stop("transport_failed")
        with patch.object(sim.store, 'cas', crash), self.assertRaisesRegex(Stop, "transport_failed"):
            sim.run()
        self.assertFalse(sim.posts)
        self.assertEqual(sim.run()["results"][slot_id(c.MODELS[0], "math")][-1]["status"], "PENDING")
        self.assertNotIn(c.MODELS[0], [p['model'] for p in sim.posts])

    def test_no_live(self):
        with self.assertRaisesRegex(Stop, "live_flag_required"):
            c.run()


class Secrets(unittest.TestCase):
    def test_scanner(self):
        from secret_scan import scan
        for fixture in ["sk-or-"+"v1-"+"a"*64, "ghp_"+"0"*30, "Bearer "+"b"*12,
                        "pass"+"word"+"=" + repr("example"), "-----BEGIN "+"PRIVATE KEY-----"]:
            self.assertTrue(scan("log.txt", fixture.encode()))
        self.assertTrue(scan(".env", b""))
        self.assertFalse(scan("test.py", b'os.environ["OPENROUTER_API_KEY"]'))

    def test_safe_error(self):
        with self.assertRaisesRegex(Stop, '^model_mismatch$'):
            c.evaluate(dict(model="private-test", usage={"cost":0, "is_byok":False}), c.MODELS[0], 0)
        with self.assertRaisesRegex(Stop, '^invalid_json$'):
            transport.decode(b'private-test')

    def test_unexpected_error_redacted(self):
        def broken(*args):
            raise ValueError("private-test")
        with self.assertRaisesRegex(Stop, "^internal_error$") as caught:
            c.simulate(send=broken, credentials=fixture_credentials())
        self.assertTrue(caught.exception.__suppress_context__)
