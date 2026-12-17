"""Independent audit regressions. Every request is denied or confined to fixtures."""
import http.client
import json
import math
import os
from functools import partial
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

import benchmark
import coordinator as c
import gate
import gateway
import history_scan
import ledger as l
from registry import NEMOTRON, slot_id
import tasks
import timing
import transport as t
from test_qualification import DAY, Simulation, Memory, fixture_credentials
from test_v06 import ledger
from test_v07 import MATH, LATER, fixture, entry

HERE = Path(__file__).resolve().parent


class Gaps(unittest.TestCase):
    def test_res_day_future(self):
        item = entry("CLOSED")
        item["resolution"] = dict(day=LATER,reason="confirmed_unsent",evidence_sha256="c"*64)
        store = Memory(fixture(item))
        with self.assertRaisesRegex(t.Stop,"^run_date$"):
            ledger(store)
        self.assertEqual(store.writes,0)
        self.assertEqual(ledger(store,LATER).entries(MATH),[item])

    def test_canary_blocked(self):
        key = slot_id(NEMOTRON,"canary")
        state = dict(version=6,days={DAY:1},runs={DAY:{key:[entry()]}})
        with self.assertRaisesRegex(t.Stop,"^already_claimed$"):
            c.canary_candidate(l.load_state(l.encode(state)),NEMOTRON)
        self.assertEqual(c.canary_candidate({"runs":{}},NEMOTRON), NEMOTRON)

    def test_force_one_slot(self):
        # Only construct the broker. No call to prepare(), post(), or any network.
        with patch.object(gate,"authorize"), patch.object(c,"Ledger"), \
             patch.object(t,"preflight",return_value=fixture_credentials()), \
             patch.object(t,"request") as request, \
             patch.object(c,"qualify",side_effect=lambda broker,*_:broker.one_slot):
            self.assertIs(c.run(one_slot=False),True)
            request.assert_not_called()

    def test_gate_symlink(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            target = root/"data.txt"
            target.write_text("value=0")
            link = root/"helper.py"
            try:
                link.symlink_to(target)
            except OSError:
                if os.name != "nt":
                    raise
                # Non-admin Windows installations can restrict symlink creation.
                link.write_bytes(target.read_bytes())
                original = Path.is_symlink
                with patch.object(Path,"is_symlink",lambda p:p == link or original(p)):
                    with self.assertRaisesRegex(t.Stop,"^code_symlink$"):
                        gate.fingerprint(root)
            else:
                with self.assertRaisesRegex(t.Stop,"^code_symlink$"):
                    gate.fingerprint(root)

    def test_snapshot_size(self):
        good = (HERE/"shadow.example.json").read_bytes().strip()
        for data in (good, good.decode()):
            self.assertEqual(tasks.shadow(data.ljust(4096)),tasks.shadow(good))
            with self.assertRaisesRegex(ValueError,"^snapshot_size$"):
                tasks.shadow(data.ljust(4097))

    def test_parse_token_len(self):
        # Ordinary finite fractional values isolate the length check from overflow.
        for raw in ("0."+"1"*510, "1"*512):
            self.assertIsNotNone(benchmark.parse(raw))
            with self.assertRaisesRegex(ValueError,"^nonfinite$"):
                benchmark.parse(raw+"1")


class Access(unittest.TestCase):
    def test_reject_overrides(self):
        wrapped = partial(t.request, source=fixture_credentials())
        with patch.object(t,"bounded") as child, patch.object(http.client,"HTTPSConnection") as conn:
            for fn in (wrapped, lambda *args:wrapped(*args), t.request, Simulation().send):
                for live in (False,True):
                    with self.assertRaisesRegex(t.Stop,"^transport_override$"):
                        c.run(send=fn,live=live)
            for option in (dict(store=Memory()), dict(credentials=fixture_credentials()),dict(clock=lambda:DAY)):
                with self.assertRaisesRegex(t.Stop,"^transport_override$"):
                    c.run(**option)
            child.assert_not_called()
            conn.assert_not_called()

    def test_request_guard(self):
        self.assertNotIn("LIVE_ENABLED",vars(t))
        bound = partial(t.request, source=fixture_credentials())
        with patch.object(t,"LIVE_ENABLED",True,create=True), patch.object(gate,"LIVE_ENABLED",True), \
             patch.object(t,"bounded",return_value=b"OK\n{}") as child, \
             patch.object(gate,"authorize",wraps=gate.authorize) as check:
            for op in t.ROUTES:
                for fn in (bound,lambda *args:bound(*args)):
                    with self.assertRaisesRegex(t.Stop,"^live_flag_required$"):
                        fn(op,time.monotonic()+3)
            self.assertEqual(check.call_count,8)
            with self.assertRaisesRegex(t.Stop,"^approval_missing$"):
                bound("catalog",time.monotonic()+3,approval=(True,"one-slot",gate.fingerprint(),None))
            child.assert_not_called()

    def test_exchange_guard(self):
        with patch.object(gate,"LIVE_ENABLED",True), patch.object(http.client,"HTTPSConnection") as conn, \
             patch.object(gate,"authorize",side_effect=t.Stop("approval_missing")) as check:
            with self.assertRaisesRegex(t.Stop,"^approval_missing$"):
                t.exchange("catalog",None,{},time.monotonic()+2,None)
            check.assert_called_once()
            conn.assert_not_called()

    def test_simulator_cannot_launder_transport(self):
        creds = fixture_credentials()
        with patch.object(t,"bounded") as child, self.assertRaisesRegex(t.Stop,"^live_flag_required$"):
            c.simulate(store=Memory(),credentials=creds,send=partial(t.request,source=creds))
        child.assert_not_called()

    def test_forged_worker(self):
        for approval,expected in ((None,"live_flag_required"), (True,"approval_invalid"),
                                  ([True,"one-slot","0"*64,None],"review_mismatch")):
            data = json.dumps(["catalog",None,{},time.monotonic()+10,None,approval]).encode()
            result = subprocess.run([sys.executable,"-B","-S",str(HERE/"transport.py")],
                                    input=data, capture_output=True, timeout=10, check=True)
            self.assertEqual(json.loads(result.stdout),[expected,None])
            self.assertFalse(result.stderr)

    def test_configuration_fingerprint(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for name in (".python-version","requirements.txt","products.example.json"):
                before = gate.fingerprint(root)
                (root/name).write_text("changed")
                self.assertNotEqual(before,gate.fingerprint(root))
            baseline = gate.fingerprint(root)
            (root/"ledger.json").write_text("{}")
            self.assertEqual(baseline,gate.fingerprint(root))


class Policy(unittest.TestCase):
    def test_every_client_error_holds_quota(self):
        for status in (400,401,402,403,404,408,409,422,429):
            sim = Simulation()
            code = "router_429" if status == 429 else "router_http_"+str(status)
            sim.answers = [t.Stop(code)]
            with self.assertRaisesRegex(t.Stop,"^"+code+"$"):
                sim.run()
            self.assertEqual((len(sim.posts),sim.store.writes,sim.gets),(1,1,1))
            for day in (DAY,LATER):
                with self.assertRaisesRegex(t.Stop,"^already_claimed$"):
                    ledger(sim.store,day,day).reserve(MATH)
            self.assertEqual(l.load_state(sim.store.raw)["days"],{DAY:1})

    def test_4xx_manual_resolution(self):
        for reason in ("confirmed_sent","abandoned_unknown","confirmed_unsent"):
            store = Memory(fixture(entry()))
            rec = ledger(store)
            rec.resolve(MATH,entry()["id"],reason,"e"*64)
            self.assertEqual(l.load_state(store.raw)["days"],{DAY:1})
            with self.assertRaisesRegex(t.Stop,"^already_claimed$"):
                ledger(store).reserve(MATH)
            next_run = ledger(store,LATER,LATER)
            if reason == "confirmed_unsent":
                next_run.reserve(MATH)
                self.assertEqual(next_run.state["days"][LATER],1)
            else:
                with self.assertRaisesRegex(t.Stop,"^already_claimed$"):
                    next_run.reserve(MATH)

    def test_legacy_review_is_not_a_missing_pass(self):
        sim = Simulation()
        sim.store = Memory(fixture(entry("NOT_EVALUATED",None,"invalid_choices"),
                                   entry("PASS",5,"ok",serial=2),used=2))
        summary = sim.run(one_slot=True)
        self.assertIn(MATH,summary["historical_review"])
        self.assertNotIn(MATH,summary["blocked"])
        with self.assertRaisesRegex(t.Stop,"already_claimed"):
            ledger(sim.store,LATER,LATER).reserve(MATH)

    def test_only_github_put_409_is_cas(self):
        from unittest.mock import Mock
        for status in (401,403,409,422,429):
            for op in t.ROUTES:
                response = Mock(status=status)
                response.getheader.return_value = None
                service = "github" if op in ("read","write") else "router"
                expected = service+("_429" if status==429 else "_http_"+str(status))
                if op=="write" and status==409:
                    expected = "cas_conflict"
                with self.assertRaisesRegex(t.Stop,"^"+expected+"$"):
                    t.read_response(response,op,time.monotonic()+5)

    def test_generation_budget(self):
        self.assertEqual([c.body_for(NEMOTRON,i,[])["max_tokens"] for i in range(2)],[512,2048])
        self.assertEqual(len(timing.report()["scenarios"]),45)
        self.assertFalse(timing.scenario(8192,80,30)["fits"])
        self.assertTrue(timing.scenario(2048,40,30)["fits"])
        self.assertFalse(timing.scenario(2048,20,30)["fits"])
        self.assertFalse(timing.scenario(2048,32,51)["fits"])  # exactly 120s
        for rate in (0,-1,True,math.inf,math.nan):
            with self.assertRaises(ValueError):
                timing.scenario(2048,rate,30)

    def test_receipt_headroom(self):
        sim = Simulation()
        old = sim.send
        deadlines = {}
        def send(op,end,*args):
            deadlines[op] = end
            return old(op,end,*args)
        with patch.object(sim,"send",send):
            sim.run(one_slot=True)
        self.assertAlmostEqual(deadlines["catalog"]-deadlines["chat"],5,places=4)
        self.assertEqual(sim.store.writes,2)


class Compatibility(unittest.TestCase):
    def test_windows_environment_contract(self):
        root = r"C:\Windows"
        sentinels = dict(SystemRoot=root, WINDIR=root, HOME="private-test", HTTPS_PROXY="private-test",
                         OTHER="private-test", OPENROUTER_API_KEY=fixture_credentials()["OPENROUTER_API_KEY"])
        with patch.dict(os.environ,sentinels,clear=True), patch.object(subprocess,"Popen") as popen:
            child = popen.return_value.__enter__.return_value
            child.communicate.return_value = (b"{}",b"")
            child.returncode = 0
            self.assertEqual(t.bounded(["python"],b"{}",time.monotonic()+1),b"{}")
            self.assertEqual(popen.call_args.kwargs["env"],{"SystemRoot":root,"WINDIR":root})

    def test_windows_no_itimer(self):
        # Simulate a Python signal module without POSIX timers, even on Linux.
        with patch.object(c,"signal",object()):
            sim = Simulation()
            self.assertEqual(sim.run(one_slot=True)["attempts"],1)
            with self.assertRaisesRegex(t.Stop,"deadline"):
                with c.watchdog(time.monotonic()+.01):
                    time.sleep(.03)

    def test_process_and_unicode_path(self):
        with tempfile.TemporaryDirectory(prefix="тест PRO ") as tmp:
            path = Path(tmp,"данные 1.json")
            raw = (HERE/"products.example.json").read_bytes()
            path.write_bytes(raw)
            data = t.bounded([sys.executable,"-B","-S",str(HERE/"coordinator.py"),
                              "--shadow",str(path)],b"",time.monotonic()+8)
            self.assertEqual(json.loads(data),tasks.shadow(raw))
            self.assertEqual(path.read_bytes(),raw)

    def test_python_pins(self):
        text = (HERE.parents[1]/".github/workflows/ai-team-api-test.yml").read_text(encoding="utf-8")
        self.assertEqual((HERE/".python-version").read_text().strip(),"3.13.5")
        self.assertIn("windows-2025\n            python: '3.13.5'",text)
        self.assertIn("ubuntu-24.04\n            python: '3.14.4'",text)
        self.assertNotIn("schedule:",text)
        self.assertNotIn("secrets.",text)
        self.assertNotIn("--live",text)
        self.assertNotIn("--canary",text)

    def test_history_rules(self):
        self.assertIn("sensitive_name",history_scan.inspect(b".env",name=True))
        for kind, sample in (("literal",b'pass'+b'word="fixture-data"'),
                             ("header",b"Bearer "+b"a"*15),
                             ("key",b"ghp_"+b"x"*32),
                             ("private",b"-----BEGIN "+b"PRIVATE KEY-----"),
                             ("private",b"-----BEGIN "+b"PGP PRIVATE KEY BLOCK-----"),
                             ("telegram", b"123456789"+b":"+b"a"*35)):
            labels = history_scan.inspect(sample)
            self.assertIn(kind,labels)
            self.assertNotIn(sample.decode(),str(labels))


class Adapter(unittest.TestCase):
    def setUp(self):
        self.raw = (HERE/"products.example.json").read_bytes()

    def test_numeric_projection(self):
        data = tasks.shadow(self.raw)
        self.assertEqual(data,tasks.shadow((HERE/"shadow.example.json").read_bytes()))
        self.assertAlmostEqual(data["football"]["both_score_dc_rho_minus_005"],
                               benchmark.reference()["btts"],delta=1e-14)
        self.assertNotEqual(data["football"]["both_score"],data["football"]["both_score_dc_rho_minus_005"])
        self.assertNotIn("synthetic",json.dumps(data))

    def test_reject_unsafe_or_invalid(self):
        for path, value in [("schema","shadow.v2"), ("synthetic",1), ("synthetic",False),
                            ("football.home","1.6"), ("tactic.corners.expected",True),
                            ("tactic.cards.expected",-1), ("tactic.cards.p",.55),
                            ("football.name","private-test"), ("gol.first",None),
                            ("gol.second",math.inf), ("gol.second",math.nan), ("gol",[])]:
            obj = json.loads(self.raw)
            parts = path.split(".")
            row = obj
            for k in parts[:-1]:
                row = row[k]
            row[parts[-1]] = value
            with self.subTest(field=path), self.assertRaises(ValueError):
                tasks.shadow(json.dumps(obj))

    def test_rare_poisson_tail(self):
        for rate,k in ((1e-8,3),(1e-4,10),(.02,4),(.99,10)):
            exact = math.fsum(math.exp(-rate)*rate**n/math.factorial(n) for n in range(k,100))
            got = tasks.poisson_tail(rate,k)
            self.assertGreater(got,0)
            self.assertTrue(math.isclose(got,exact,rel_tol=5e-15,abs_tol=0))

    def test_dc_domain_and_signed_zero(self):
        obj = dict(home=-0.,away=1,corners=0,cards=-0.,first=-0.,second=0)
        self.assertNotIn("-0.0",json.dumps(tasks.shadow(json.dumps(obj))))
        data = tasks.shadow(json.dumps(dict(obj,home=21)))
        self.assertIsNone(data["football"]["both_score_dc_rho_minus_005"])
        for value in (-0.01, "-1e-999", "-0.0", -0.0):
            self.assertFalse(gateway.zero(value))


    def test_export_market_alignment(self):
        path = HERE/"exports.example.json"
        raw = path.read_bytes()
        out = tasks.shadow(raw)
        self.assertEqual(path.read_bytes(),raw)
        delta = out["shadow_minus_input"]
        self.assertAlmostEqual(out["tactic"]["corners_over85"],benchmark.over(9.5,8.5),14)
        self.assertAlmostEqual(out["tactic"]["corners_over95"],benchmark.over(9.5,9.5),14)
        self.assertAlmostEqual(delta["corners_over85"],benchmark.over(9.5,8.5)-.60,14)
        self.assertAlmostEqual(delta["cards_over35"],benchmark.over(3.2,3.5)-.4,14)
        self.assertAlmostEqual(delta["goals_over25"],benchmark.over(2.7,2.5)-.50,14)
        self.assertNotIn("corners_over95",delta)
        self.assertNotIn("second_over05",delta)

    def test_export_fails_closed(self):
        raw = (HERE/"exports.example.json").read_bytes()
        for invalid in ({"synthetic":False}, {"fixture_id":42}, {"rates":{}},
                        {"goals":{"p":{"0":.3,"2":True,"3":.1}}},
                        {"corners":{"picks":{"1":[{"expected":9.5,"p":.6}]}}},
                        {"corners":{"picks":{"0":[]}}},
                        {"cards":{"picks":{"1":[{"p":.3,"expected":2.1}]*2}}},
                        {"cards":{"picks":{"1":[{"p":1.1,"expected":2.1}]}}}):
            with self.assertRaises(ValueError):
                tasks.shadow(json.dumps(dict(json.loads(raw),**invalid)))
