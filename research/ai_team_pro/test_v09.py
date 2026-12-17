"""V0.9 v3 local regressions. These are not the missing external scenario set."""
from decimal import Decimal, localcontext
from pathlib import Path
from unittest.mock import patch
import json
import math
import os
import socket
import subprocess
import sys
import tempfile
import threading
import unittest

import benchmark as b
import coordinator
import gateway
import offline
import panel
import tasks
import timing
from registry import FLINT, NEMOTRON, MODELS
from test_qualification import Simulation
from transport import Stop

HERE = Path(__file__).resolve().parent


class Arithmetic(unittest.TestCase):
    def test_zero_rate_and_invalid_count(self):
        self.assertEqual((b.poisson(0,0), b.poisson(0,1), b.over(0,.5)), (1,0,0))
        self.assertEqual(tasks.poisson_tail(0,0),1)
        for fn in (b.poisson, tasks.poisson_tail):
            for count in (-1, .5, True, 10001, 10**400):
                with self.subTest(fn=fn,count=count), self.assertRaises(ValueError):
                    fn(0,count)

    def test_rate_bounds(self):
        for fn in (b.poisson, tasks.poisson_tail, b.over):
            for value in (-1,61,1e200,10**400,True,None,float("nan"),float("inf")):
                with self.subTest(fn=fn,value=value), self.assertRaises(ValueError):
                    fn(value,2)
        for line in (-1,10000,10**400,None):
            with self.assertRaises(ValueError):
                b.over(1.2,line)

    def test_large_counts(self):
        try:
            self.assertEqual(b.poisson(1.6,5000),0)
            self.assertGreater(b.poisson(1.5,180),0)
            self.assertGreater(tasks.poisson_tail(1.5,180),0)
            self.assertEqual(b.over(60,9999.5),0)
            self.assertEqual(tasks.poisson_tail(60,10000),0)
            self.assertEqual(b.poisson(60,10000),0)
        except ArithmeticError:
            self.fail("in-range large count must be handled")

    def test_decimal_oracle(self):
        with localcontext() as ctx:
            ctx.prec = 70
            for rate, k in ((1e-7,10),(60,150),(60,151),(60,180),(1.5,180),(2.5,18),(9.5,10)):
                r = Decimal.from_float(float(rate))
                mass = (-r).exp()*r**k/math.factorial(k)
                term = total = mass
                for index in range(k+1,k+201):
                    term = term*r/index
                    total += term
                for got, expected in ((b.poisson(rate,k),mass),(b.over(rate,k-.5),total),
                                      (tasks.poisson_tail(rate,k),total)):
                    self.assertTrue(math.isclose(got,float(expected),rel_tol=5e-13,abs_tol=0))

    def test_timing(self):
        huge = 10**400
        for args in ((2048,0,0),(2048,5e-324,0),(2048,huge,0),(huge,1,0),
                     (True,1,0),(10,1,1e308,1e308),(10,1,0,0,5e-324),
                     (2048,float("nan"),0),(2048,20,0,0,121)):
            with self.subTest(args=args), self.assertRaises(ValueError):
                timing.scenario(*args)
        full = timing.scenario(2048,20,115)
        self.assertIsNone(full["required_rate"])
        self.assertFalse(full["fits"])
        self.assertFalse(timing.scenario(2000,20,15)["fits"])
        json.dumps(timing.report(),allow_nan=False)


class Forecast(unittest.TestCase):
    def setUp(self):
        self.row = json.loads((HERE/"panel.example.json").read_bytes())
        self.a,self.b,self.c = self.row["responses"]

    def decision(self):
        return panel.decide(json.dumps(self.row))

    def reject(self, reason):
        self.assertEqual(self.decision(),{"status":"ABSTAIN","reason":reason})

    def test_contract(self):
        result = dict(usage=dict(cost=0,is_byok=False),
                      choices=[dict(finish_reason="stop",message=dict(content="{}"))])
        for model in MODELS:
            self.assertEqual(gateway.evaluate_contract(dict(result,model=model),model),result["choices"])
        for requested, returned in ((NEMOTRON,FLINT),("other:free","other:free"),
                                    (NEMOTRON,NEMOTRON.upper()),(None,None),
                                    (NEMOTRON,NEMOTRON.removesuffix(":free")),([],[])):
            with self.assertRaisesRegex(Stop,"model_mismatch"):
                gateway.evaluate_contract(dict(result,model=returned),requested)

    def test_valid(self):
        self.row["responses"].reverse()
        result = self.decision()
        self.assertEqual(result["status"],"SHADOW_ONLY")
        self.assertAlmostEqual(result["reference"],.5063755089265379,places=14)
        self.assertEqual(result["sample"],32)
        self.assertEqual(result["worst_brier"],.1015625)
        self.assertAlmostEqual(result["max_abs_error_correlation"],0)
        self.assertFalse({"responses","probability","history","case"} & result.keys())

    def test_products(self):
        self.row["snapshot"] = json.loads((HERE/"exports.example.json").read_bytes())
        values = tasks.shadow(json.dumps(self.row["snapshot"]))
        for product, markets in panel.TARGETS.items():
            for market in markets:
                with self.subTest(product=product,market=market):
                    p = values[product][market]
                    self.row.update(product=product,market=market)
                    for member in self.row["responses"]:
                        member.update(product=product,market=market,probability=p)
                    out = self.decision()
                    self.assertEqual((out["status"],out.get("reference")),("SHADOW_ONLY",p))

    def test_scope(self):
        for field in ("product","market","case"):
            with patch.dict(self.b,{field:"sim-other"}):
                self.reject("scope")
        self.row.update(product="tactic",market="corners_over85")
        self.reject("market_unavailable")

    def test_identity(self):
        for update in (dict(model=FLINT),dict(requested="sim-unknown",model="sim-unknown"),
                       dict(model=self.a["model"]+" ")):
            with patch.dict(self.a,update):
                self.reject("identity")
        self.row["responses"].pop()
        self.reject("incomplete_panel")

    def test_duplicates(self):
        with patch.dict(self.a,response_id=self.c["response_id"]):
            self.reject("duplicate_response")
        with patch.dict(self.b,self.a):
            self.reject("duplicate_model")

    def test_origin(self):
        for key in ("publisher","family"):
            with patch.dict(self.b,{key:self.a[key]}):
                self.reject("origin")
            altered = dict(panel.ORIGINS)
            with patch.dict(self.b,{key:self.a[key]}):
                altered[self.b["model"]] = self.b["publisher"],self.b["family"]
                with patch.object(panel,"ORIGINS",altered):
                    self.reject("shared_origin")

    def test_abstain(self):
        for member in self.row["responses"]:
            with patch.dict(member,confidence=.8):
                self.assertEqual(self.decision()["status"],"SHADOW_ONLY")
            for x in (.4,0,math.nextafter(.8,0)):
                with patch.dict(member,confidence=x):
                    self.reject("low_confidence")

    def test_skill(self):
        history = {o["id"]:.5 for o in self.row["holdout"]}
        with patch.dict(self.c,history=history):
            self.reject("low_skill")
        for i,o in enumerate(self.row["holdout"]):
            o["outcome"] = int(i==0)
            for member in self.row["responses"]:
                member["history"][o["id"]] = .2 if i%2 else .25
        self.reject("low_skill")

    def test_constant(self):
        self.a["history"] = {o["id"]:o["outcome"] for o in self.row["holdout"]}
        self.reject("independence_unknown")

    def test_clones(self):
        self.c["history"] = self.a["history"].copy()
        self.reject("dependent_errors")
        self.c["history"][next(iter(self.c["history"]))] += .01
        self.reject("dependent_errors")
        for o in self.row["holdout"]:
            key,y = o["id"],o["outcome"]
            self.c["history"][key] = (.625 if not y else 1.375) - self.a["history"][key]
        self.reject("dependent_errors")

    def test_disagree(self):
        self.b["probability"] = .58
        self.a["probability"] = .49
        self.reject("disagreement")

    def test_reference(self):
        for member in self.row["responses"]:
            member["probability"] = .63
        self.reject("reference_conflict")

    def test_holdout(self):
        cases = self.row["holdout"]
        with patch.dict(self.row,holdout=cases[:-1]):
            self.reject("small_holdout")
        for invalid in (cases[1]["id"],self.row["case"]):
            with patch.dict(cases[0],id=invalid):
                self.reject("holdout_overlap")
        with patch.dict(cases[0],outcome=True):
            self.reject("outcome")
        with patch.dict(self.a["history"],{"sim-unpaired":.25}):
            self.reject("holdout_mismatch")
        for o in cases:
            o["outcome"] = 0
        self.reject("single_class")

    def test_untrusted(self):
        for raw in (b"\xff",b"{",b'{"case":0,"case":1}',b'{"p":1e999}',b"[]",None,
                    b" "*(panel.MAX_INPUT+1),"\ud800"):
            self.assertEqual(panel.decide(raw)["status"],"ABSTAIN")
        for value in (None,True,-1,2,10**400,".9",float("nan"),float("inf"),[]):
            with patch.dict(self.c,confidence=value):
                self.assertEqual(self.decision()["status"],"ABSTAIN")
        with patch.dict(self.row,synthetic=1):
            self.reject("synthetic_only")
        with patch.dict(self.row["snapshot"],synthetic=False):
            self.reject("invalid_input")
        self.row.update(note="sim-private")
        self.reject("schema")

    def test_cli(self):
        env = {k:os.environ[k] for k in ("PATH","SystemRoot","WINDIR") if k in os.environ}
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder)/"example.json"
            for confidence,reason in ((.9,"synthetic_checks_passed"),(.4,"low_confidence"),
                                      (.9,"dependent_errors")):
                self.b["confidence"] = confidence
                if reason == "dependent_errors":
                    self.c["history"] = self.a["history"]
                path.write_text(json.dumps(self.row),encoding="utf-8")
                proc = subprocess.run([sys.executable,"-B","-S",str(HERE/"coordinator.py"),
                                       "--panel",str(path)],capture_output=True,env=env,
                                      timeout=10,check=True)
                self.assertEqual(proc.stderr,b"")
                output = json.loads(proc.stdout)
                self.assertEqual(output["reason"],reason)
                if confidence < .8 or reason == "dependent_errors":
                    self.assertEqual(output,dict(status="ABSTAIN",reason=reason))


class Isolation(unittest.TestCase):
    def test_guard(self):
        with offline.isolated():
            for name in ("socket.connect","socket.getaddrinfo","socket.sendto","os.system",
                         "os.exec","os.fork","urllib.Request","subprocess.Popen"):
                with self.subTest(name=name), self.assertRaisesRegex(Stop,"offline_io_denied"):
                    sys.audit(name)
        sys.audit("socket.connect")

    def test_real_socket_and_process(self):
        with offline.isolated():
            with self.assertRaisesRegex(Stop,"offline_io_denied"):
                socket.socket()
            with self.assertRaisesRegex(Stop,"offline_io_denied"):
                socket.getaddrinfo("127.0.0.1",80)
            with self.assertRaisesRegex(Stop,"offline_io_denied"):
                subprocess.run([sys.executable,"-B","-S","-c","pass"],timeout=5)

    def test_threads(self):
        result = []
        def check():
            try:
                sys.audit("socket.connect")
            except Stop as exc:
                result.append(exc.code)
        with offline.isolated():
            with offline.isolated():
                check()
            thread = threading.Thread(target=check)
            thread.start()
            thread.join(3)
            self.assertFalse(thread.is_alive())
        check()
        self.assertEqual(result,["offline_io_denied"]*2)

    def test_simulation(self):
        sim = Simulation()
        def bad_send(*args,**kwargs):
            sys.audit("socket.connect")
            return {}
        sim.send = bad_send
        with self.assertRaisesRegex(Stop,"offline_io_denied"):
            sim.run()
        self.assertEqual(sim.store.writes,0)
        sys.audit("socket.connect")

    def test_shadow(self):
        def event(*args):
            sys.audit("socket.connect")
        with patch.object(tasks,"read_row",side_effect=event), self.assertRaisesRegex(Stop,"offline_io_denied"):
            tasks.shadow(b"{}")
        with patch.object(panel,"parse",side_effect=event), self.assertRaisesRegex(Stop,"offline_io_denied"):
            panel.decide(b"{}")

    def test_unc(self):
        for flag in ("--catalog","--shadow","--panel"):
            with patch.object(sys,"argv",["coordinator",flag,r"\\localhost\folder\dump.json"]):
                with self.assertRaisesRegex(Stop,"local_file_required"):
                    coordinator.main()
