"""Locally authored v4 checks. No dependency on an external DQ or adaptive bundle."""
from copy import deepcopy
from decimal import Decimal, localcontext
from itertools import permutations
import json
import math
import os
from pathlib import Path
import subprocess
import sys
import unittest
from unittest.mock import patch

import benchmark
import ensemble as e
import panel
import quality as q
import registry
from transport import Stop

HERE = Path(__file__).resolve().parent
FIXTURE = HERE / "outcomes.example.json"


def vec(h, d, a):
    return {"1":h, "X":d, "2":a}


def decide(row):
    return panel.decide(json.dumps(row))


def oracle(rows, weights):
    """Compute weighted arithmetic means and direct geometric products in Decimal."""
    with localcontext() as ctx:
        ctx.prec = 65
        result, product = {}, {}
        exact = [Decimal(str(w)) for w in weights]
        scaled = [w/sum(exact) for w in exact]
        for k in ("1","X","2"):
            col = [Decimal(str(r[k])) for r in rows]
            result[k] = sum(p*w for p,w in zip(col,scaled))
            product[k] = math.prod(p**w for p,w in zip(col,scaled))
        return result, {k:v/sum(product.values()) for k,v in product.items()}


class Pool(unittest.TestCase):
    def setUp(self):
        self.ps = [vec(.3,.2,.5), vec(.6,.2,.2), vec(.2,.4,.4)]
        self.methods = (e.linear_pool_multiclass,e.log_opinion_pool_multiclass)

    def test_r20_permutations(self):
        for weights in ((1/3,)*3,(.5,.2,.3)):
            reference = oracle(self.ps,weights)
            for indices in permutations(range(3)):
                for fn, expected in zip(self.methods,reference):
                    got = fn([self.ps[i] for i in indices], [weights[i] for i in indices])
                    self.assertEqual(set(got),set(expected))
                    self.assertAlmostEqual(sum(got.values()),1,places=14)
                    for k in expected:
                        self.assertLess(abs(float(expected[k]) - got[k]),1e-12)

    def test_log_support(self):
        a, b = vec(.9,.1,0),vec(0,.1,.9)
        self.assertEqual(e.log_opinion_pool_multiclass([a,b],[.5,.5]),vec(0,1,0))
        self.assertAlmostEqual(e.log_opinion_pool_multiclass([a,b],[1,0])["1"],.9)
        with self.assertRaisesRegex(q.Reject,"disjoint_support"):
            e.log_opinion_pool_multiclass([vec(0,1,0),vec(0,0,1)],[.5,.5])

    def test_tiny_probabilities(self):
        got = e.log_opinion_pool_multiclass([vec(1e-290,.6,.4),vec(.2,.5,.3)],[.5,.5])
        self.assertTrue(0 < got["1"] < 1e-140)
        self.assertAlmostEqual(sum(got.values()),1)

    def test_weights(self):
        for bad in ([],[1],[0,0,0],[.5,.5,.1],[.1,.1,.1],[-.1,.1,1],[True,0,0],
                    [math.nan,0,1],[math.inf,1,0],[10**400,1,1],None):
            for fn in self.methods:
                with self.subTest(bad=bad), self.assertRaises(ValueError):
                    fn(self.ps,bad)

    def test_probabilities(self):
        for bad in (vec(0,0,0),vec(.2,.4,.39),vec(-.01,.01,1),vec(False,0,1),vec(1,.1,0),
                    vec(1e200,.2,.4),vec(math.nan,.5,.5),{},{"1":.3,"x":.2,"2":.5},None):
            for fn in self.methods:
                with self.assertRaises(ValueError):
                    fn([bad],[1])
        for fn in self.methods:
            with self.assertRaises(ValueError):
                fn([],[])

    def test_reference(self):
        result = q.score_reference(1.6,1.1)
        expected = benchmark.reference()
        for k,name in zip(q.LABELS,("home","draw","away")):
            self.assertAlmostEqual(result[k],expected[name],places=14)
        self.assertEqual(q.score_reference(0,0),vec(0,1,0))
        for rate in (1e-9,5,20):
            p = q.score_reference(rate,rate)
            self.assertAlmostEqual(p["1"],p["2"],places=14)
        for bad in (None,True,-1,20.1,10**400,math.nan):
            with self.assertRaises(ValueError):
                q.score_reference(bad,1.1)

    def test_decay(self):
        self.assertEqual(e.decay_weights([1000,1],1001,1),[1.,0.])
        self.assertEqual(e.decay_weights([1,1000],1001,0),[1.,1.])
        self.assertEqual(e.decay_weights([1,1000],1001,1e308),[0.,1.])
        for rate in (-1,None,math.nan,math.inf,True,10**400):
            with self.assertRaises(ValueError):
                e.decay_weights([1],2,rate)
        for rate in (0,1):
            with self.assertRaisesRegex(q.Reject,"future_result"):
                e.decay_weights([1,4],4,rate)
        with self.assertRaises(ValueError):
            e.decay_weights([],1)


class Fixture(unittest.TestCase):
    def setUp(self):
        self.row = json.loads(FIXTURE.read_bytes())
        self.members = self.row["responses"]
        self.a, self.b, self.c = self.members
        self.case = self.row["holdout"][0]
        self.snapshot = self.row["snapshot"]
        self.markets = self.snapshot["markets"]
        self.when = self.row["decision_ts"]

    def reject(self,reason):
        self.assertEqual(decide(self.row),dict(status="ABSTAIN",reason=reason))

    def orders(self,reason):
        for order in permutations(self.members):
            result = decide(dict(self.row,responses=order))
            self.assertEqual(result,dict(status="ABSTAIN",reason=reason))


class Identity(Fixture):
    def test_registered(self):
        self.assertEqual(set(registry.SYNTHETIC_SOURCES),set(registry.MODELS))
        with self.assertRaises(TypeError):
            registry.SYNTHETIC_SOURCES[self.a["model"]] = "invented"
        self.a["source_id"] = self.b["source_id"]
        self.orders("untrusted_source")

    def test_identity_mismatch(self):
        for key in ("model","requested","verified_model_id"):
            with patch.dict(self.b,{key:self.c["model"]}):
                self.reject("identity")
        self.b.update(model="unknown",requested="unknown",verified_model_id="unknown")
        self.reject("identity")

    def test_r11_aliases(self):
        base = decide(self.row)
        self.members.extend([dict(self.a,model_name="Alias"),dict(self.a,model_name="Clone")])
        out = decide(self.row)
        self.assertEqual(out,dict(base,duplicates_count=2))
        self.assertEqual(out["unique_count"],3)
        self.members.remove(self.b)
        self.reject("incomplete_panel")

    def test_r12_equal_forecasts(self):
        for r in self.members:
            r["probabilities"] = vec(.48,.26,.26)
        out = decide(self.row)
        self.assertEqual(out["unique_count"],3)
        self.assertEqual(out["duplicates_count"],0)
        for k,p in self.a["probabilities"].items():
            self.assertAlmostEqual(out["linear"][k],p,places=14)
            self.assertAlmostEqual(out["logarithmic"][k],p,places=14)

    def test_r13_trace_request(self):
        for k in ("origin_trace","request_id"):
            other = dict(self.a)
            other[k] = "sim-alternate"
            with patch.dict(self.row,responses=self.members+[other]):
                self.assertEqual(decide(self.row)["duplicates_count"],1)
            with patch.dict(self.b,{k:" "+self.a[k].upper()+" "}):
                self.orders("provenance_conflict")

    def test_r14_verified_model(self):
        self.members.append(dict(self.b,request_id="sim-news",origin_trace="sim-else"))
        self.assertEqual(decide(self.row)["duplicates_count"],1)
        # A link carried by a duplicate cannot be reused by a third identity.
        self.c["request_id"]="sim-news"
        self.reject("provenance_conflict")

    def test_r15_metadata(self):
        for key in ("source_id","origin_trace","request_id","verified_model_id"):
            for invalid in (" ",None,False,0,[],"sim-β"):
                with patch.dict(self.a,{key:invalid}):
                    self.assertEqual(decide(self.row)["status"],"ABSTAIN")
            with patch.dict(self.a):
                del self.a[key]
                self.reject("schema")

    def test_r16_replay(self):
        replay = dict(self.a,predicted_ts=self.when-25,available_ts=self.when-20,
                      origin_trace="sim-aaa",model_name="earlier name")
        self.members.append(replay)
        self.assertEqual(decide(self.row)["duplicates_count"],1)
        self.case["result_available_ts"] = self.a["predicted_ts"]
        self.reject("future_result")

    def test_r17_conflicting_payload(self):
        self.members.append(dict(self.a,probabilities=vec(.48,.25,.27)))
        self.orders("conflicting_replay")

    def test_r18_normalization(self):
        expected = decide(self.row)
        for k in ("source_id","origin_trace","request_id","verified_model_id"):
            self.b[k] = " "+self.b[k].upper()+" "
        self.assertEqual(decide(self.row),expected)
        self.b["model"] = self.b["model"].upper()
        self.reject("identity")

    def test_r19_empty(self):
        self.members.clear()
        self.reject("incomplete_panel")

    def test_multi_fault(self):
        self.a["confidence"]=.2
        self.b["model"]="alias"
        self.orders("identity")
        self.a["source_id"]="sim-other"
        results=[decide(dict(self.row,responses=seq)) for seq in permutations(self.members)]
        self.assertTrue(all(x==results[0] and x["status"]=="ABSTAIN" for x in results))

    def test_legacy_multi_fault(self):
        self.row=json.loads((HERE/"panel.example.json").read_bytes())
        self.members = self.row["responses"]
        self.members[0]["confidence"]=.4
        self.members[1]["model"]="alias"
        self.orders("identity")
        self.members[1]["model"]=self.members[1]["requested"]
        self.members[2]["history"]={}
        results=[decide(dict(self.row,responses=p)) for p in permutations(self.members)]
        self.assertEqual(len({r["reason"] for r in results}),1)
        self.assertTrue(all(r["status"]=="ABSTAIN" for r in results))


class DataQuality(Fixture):
    def test_clock_types(self):
        for bad in (True,None,"1900000000",1900000000.,-1,0,2**53+1,10**400,1900000000000):
            with patch.dict(self.row,decision_ts=bad):
                self.reject("timestamp")
        with patch.dict(self.row,kickoff_ts=self.when):
            self.reject("not_prematch")
        self.row["synthetic"] = 1
        self.reject("synthetic_only")

    def test_future_snapshot(self):
        for offset in (0,1):
            with patch.dict(self.snapshot,available_ts=self.when+offset):
                self.reject("future_data")
        self.snapshot["available_ts"]=self.when-1200
        self.reject("time_order")

    def test_snapshot_ttl(self):
        self.snapshot["observed_ts"]=self.when-3600
        self.assertEqual(decide(self.row)["status"],"SHADOW_ONLY")
        self.snapshot["observed_ts"]-=1
        self.reject("stale")

    def test_future_prediction(self):
        for offset in (0,1,1000):
            with patch.dict(self.b,available_ts=self.when+offset):
                self.reject("future_data")
        self.c["predicted_ts"]=self.when-1000
        self.reject("prediction_before_snapshot")

    def test_prediction_ttl(self):
        self.a["predicted_ts"]=self.when-3601
        self.reject("stale")
        self.a["predicted_ts"]=self.a["available_ts"]+1
        self.reject("time_order")

    def test_prevent_future_result(self):
        for t in (self.a["predicted_ts"], self.b["predicted_ts"], self.when, self.when+1):
            with patch.dict(self.case,result_available_ts=t):
                self.reject("future_result")

    def test_results_clock(self):
        for key, bad in (("finish_ts",self.case["kickoff_ts"]),
                         ("result_available_ts",self.case["finish_ts"]-1)):
            with patch.dict(self.case,{key:bad}):
                self.reject("result_order")
        self.case["result_available_ts"]=self.case["finish_ts"]
        self.assertEqual(decide(self.row)["status"],"SHADOW_ONLY")

    def test_old_prediction_before_kickoff(self):
        item = self.c["history"][self.case["id"]]
        item["available_ts"]=self.case["kickoff_ts"]
        self.reject("future_data")
        item["available_ts"]-=1
        item["predicted_ts"]=item["available_ts"]-3600
        self.reject("stale")

    def test_scope(self):
        for row,key,reason in ((self.snapshot,"case","scope"),(self.a,"case","scope"),
                               (self.case,"league","holdout_scope"),(self.case,"market","holdout_scope"),
                               (self.a,"market","scope")):
            with patch.dict(row,{key:"sim-invalid"}):
                self.reject(reason)
        self.case["id"]=self.row["case"]
        self.reject("holdout_overlap")

    def test_holdout_ids(self):
        with patch.dict(self.case,id=self.row["holdout"][1]["id"]):
            self.reject("holdout_overlap")
        self.b["history"].pop(self.case["id"])
        self.reject("holdout_mismatch")

    def test_score(self):
        for v in (2.0,-1,True,"1",100):
            with patch.dict(self.case,home_goals=v):
                self.reject("result_score")
        for obs in self.row["holdout"]:
            obs.update(home_goals=1,away_goals=1)
        self.reject("missing_class")

    def test_market_identities(self):
        for key in ("1X","X2","12","dnb_push","u25","no_btts"):
            with self.subTest(key=key),patch.dict(self.markets,{key:self.markets[key]+.01}):
                self.reject("market_identity")

    def test_unit_mass(self):
        self.markets["1X2"]["2"] += .001
        self.reject("probability_mass")
        self.markets["1X2"]["2"] = -1
        self.reject("probability")

    def test_totals(self):
        for key,value in (("o05",.6),("o15",.4),("o35",.6),("corners_o95",.7),("cards_o45",.5)):
            with self.subTest(key=key),patch.dict(self.markets,{key:value}):
                self.reject("market_bound")

    def test_btts_bounds(self):
        # Isolate the two-goal lower bound even under the tighter draw constraints.
        with patch.dict(self.markets, o15=.65, btts=.66, no_btts=.34):
            self.reject("market_bound")
        for btts in (.05,.76,.9):
            with patch.dict(self.markets,btts=btts,no_btts=1-btts):
                self.reject("market_bound")
        self.markets.update(btts=.8,no_btts=.2,o15=.82)
        self.reject("market_bound")

    def test_halves(self):
        for f,s in ((.1,.1),(.94,.6),(.9,.9)):
            with patch.dict(self.markets,first_o05=f,second_o05=s):
                self.reject("market_bound")

    def test_reference(self):
        self.snapshot.update(home=1,away=3)
        self.reject("market_reference")
        self.snapshot["home"]=True
        self.reject("goal_rate")

    def test_invalid_syntax_and_leaks(self):
        raw = FIXTURE.read_bytes()
        for bad in (raw.rstrip()[:-1],b"\xff",b'{"p":NaN}',b'{"x":0,"x":1}',b" "*(panel.MAX_INPUT+1)):
            self.assertEqual(panel.decide(bad)["status"],"ABSTAIN")
        self.row["unexpected_private_field"]="sensitive"
        self.reject("schema")

    def test_size_and_legacy(self):
        small = (HERE / "panel.example.json").read_bytes()
        self.assertEqual(panel.decide(small.ljust(32769)),dict(status="ABSTAIN",reason="size"))
        self.assertEqual(panel.decide(FIXTURE.read_bytes().ljust(262145)),
                         dict(status="ABSTAIN",reason="size"))


class Integration(Fixture):
    def test_decision(self):
        out=decide(self.row)
        self.assertEqual(out["status"],"SHADOW_ONLY")
        self.assertEqual(out["sample"],48)
        self.assertAlmostEqual(out["effective_sample"],43.6202529524864,places=10)
        self.assertEqual(out["unique_count"],3)
        self.assertEqual(out["duplicates_count"],0)
        self.assertTrue(all(.15 < w < .58 for w in out["weights"].values()))
        self.assertAlmostEqual(sum(out["weights"].values()),1)
        self.assertFalse({"responses","history","case","source_id"} & out.keys())
        for order in permutations(self.members):
            self.assertEqual(decide(dict(self.row,responses=order)),out)
        self.row["holdout"].reverse()
        self.assertEqual(decide(self.row),out)

    def test_end_to_end_decimal(self):
        # Second implementation of multiclass skill and both pools on the fixture.
        with localcontext() as ctx:
            ctx.prec=55
            samples=self.row["holdout"]
            times=[o["result_available_ts"] for o in samples]
            relative=[Decimal(2)**(Decimal(t-self.when)/(30*86400)) for t in times]
            z=sum(relative)
            winners=["X" if h==a else "1" if h>a else "2"
                     for h,a in [(s["home_goals"],s["away_goals"]) for s in samples]]
            freq={k:sum(w for w,y in zip(relative,winners) if k==y)/z for k in ("1","X","2")}
            ref=1-sum(v*v for v in freq.values())
            merits=[]
            for member in self.members:
                cost=Decimal(0)
                for item,truth,w in zip(samples,winners,relative):
                    vector=member["history"][item["id"]]["probabilities"]
                    cost+=w*sum((Decimal(str(value))-int(k==truth))**2 for k,value in vector.items())
                merits.append((1-cost/z/ref).exp())
            weights=[w/sum(merits) for w in merits]
            expected=oracle([m["probabilities"] for m in self.members],weights)
            out=decide(self.row)
            for w,member in zip(weights,self.members):
                self.assertLess(abs(out["weights"][member["model"]]-float(w)),1e-12)
            for name,reference in zip(("linear","logarithmic"),expected):
                for key,v in reference.items():
                    self.assertLess(abs(out[name][key]-float(v)),1e-12)

    def test_low_confidence(self):
        self.c["confidence"]=.4
        self.orders("low_confidence")

    def test_small_sample(self):
        self.row["holdout"]=self.row["holdout"][:31]
        self.reject("small_holdout")

    def test_low_effective_sample(self):
        self.row["holdout"]=self.row["holdout"][:32]
        self.reject("insufficient_effective_history")

    def test_clone(self):
        self.b["history"]=deepcopy(self.c["history"])
        self.reject("dependent_errors")

    def test_no_skill(self):
        for item in self.b["history"].values():
            item["probabilities"]=vec(.9,.05,.05)
        self.reject("low_skill")

    def test_disagreement(self):
        self.c["probabilities"]=vec(.55,.21,.24)
        self.reject("disagreement")

    def test_unanimous_wrong(self):
        for m in self.members:
            m["probabilities"]=vec(.70,.15,.15)
        self.reject("reference_conflict")

    def test_isolated(self):
        def attempted_io(*args):
            sys.audit("socket.connect")
        with patch.object(e,"snapshot",side_effect=attempted_io):
            with self.assertRaisesRegex(Stop,"offline_io_denied"):
                decide(self.row)

    def test_cli(self):
        env = {k:os.environ[k] for k in ("PATH","SystemRoot","WINDIR") if k in os.environ}
        proc = subprocess.run([sys.executable,"-B","-S",str(HERE/"coordinator.py"),
                               "--panel",str(FIXTURE)],env=env,capture_output=True,timeout=10,check=True)
        self.assertEqual(proc.stderr,b"")
        self.assertEqual(json.loads(proc.stdout),decide(self.row))
