"""Synthetic, offline integration. No provider, bot snapshot or external V5 code."""
from concurrent.futures import ThreadPoolExecutor
from decimal import Inexact, localcontext
from hashlib import sha256
from itertools import permutations
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

import football_adapter
import gol_adapter
import prematch
import shadow_integration as integration
from shadow_integration import ShadowRun
from shadow_probes import CASES, FEEDS, HERE, OK, PANEL, PRODUCTS, compare, encode, panel_for
import shadow_study
import tactic_adapter
from quality import Reject
from transport import Stop


class Control(unittest.TestCase):
    def test_frozen_control(self):
        raw = (HERE/"CONTROL_V4.json").read_bytes().replace(b"\r\n", b"\n")
        self.assertEqual(sha256(raw).hexdigest(), "0dc4e01ef1cc558a2ca08189f888b20228e384328dc78a5f31af4e2c6c651ff2")
        frozen = json.loads(raw)
        self.assertEqual(frozen["commit"], "0ddf1f92a3ec23aa3d3aa0dc30a485f013fcb6f5")
        self.assertEqual(len(frozen["sha256"]), 65)
        fingerprint = sha256()
        for name, digest in sorted(frozen["sha256"].items()):
            path = HERE.parents[1]/name
            self.assertFalse(path.is_symlink())
            data = path.read_bytes().replace(b"\r\n", b"\n")
            self.assertEqual(sha256(data).hexdigest(), digest, name)
            if name.startswith(".github/") or name.endswith((".py",".example.json",
                                                               "/requirements.txt","/.python-version")):
                label = name if name.startswith(".github/") else path.name
                fingerprint.update(label.encode()+b"\0"+sha256(data).digest())
        self.assertEqual(fingerprint.hexdigest(), frozen["code_fingerprint"])

    def test_manifest_tamper(self):
        with patch.object(Path, "read_bytes", return_value=b"{}"):
            self.assertEqual(ShadowRun().evaluate(PANEL,*PRODUCTS),
                             {"status":"ABSTAIN","reason":"study_checksum"})

    def test_shared_upstream(self):
        study = shadow_study.load_study()
        left,right,_ = study["sources"].values()
        right["upstream"] = left["upstream"]
        with patch.object(shadow_study, "load_study", return_value=study):
            self.assertEqual(ShadowRun().evaluate(PANEL,*PRODUCTS),
                             {"status":"ABSTAIN","reason":"shared_upstream"})


class Differential(unittest.TestCase):
    pass


def probe_test(name):
    def test(self):
        control, new = compare(name)
        self.assertEqual((control["reason"], new["reason"]), CASES[name], name)
        for output, reason in zip((control,new), CASES[name]):
            if reason == OK:
                self.assertEqual(output["status"], "SHADOW_ONLY")
                self.assertEqual(output["unique_count"], 3)
            else:
                self.assertEqual(output, {"status":"ABSTAIN","reason":reason})
        if new["status"] == "SHADOW_ONLY":
            self.assertEqual(new, control)
    return test


for challenge in CASES:
    setattr(Differential, "test_"+challenge, probe_test(challenge))


class Adapters(unittest.TestCase):
    def setUp(self):
        self.rows = [json.loads(p) for p in PRODUCTS]

    def result(self):
        return ShadowRun().evaluate(PANEL, *map(encode,self.rows))

    def reject(self, reason):
        self.assertEqual(self.result(), {"status":"ABSTAIN","reason":reason})

    def test_football(self):
        _,feed = football_adapter.adapt(PRODUCTS[0])
        self.assertEqual(feed, json.loads(FEEDS)["football"])

    def test_tactic(self):
        _,feed = tactic_adapter.adapt(PRODUCTS[1])
        self.assertEqual(feed, json.loads(FEEDS)["tactic"])

    def test_gol(self):
        _,feed = gol_adapter.adapt(PRODUCTS[2])
        self.assertEqual(feed, json.loads(FEEDS)["gol"])

    def test_complete_and_exact(self):
        _,raw = integration._assemble(*PRODUCTS)
        self.assertEqual(json.loads(raw),json.loads(FEEDS))
        self.assertEqual(self.result(),prematch.audit(PANEL,FEEDS))

    def test_wrong_or_missing_product(self):
        for seq in permutations(PRODUCTS):
            if seq != PRODUCTS:
                self.assertEqual(ShadowRun().evaluate(PANEL,*seq),
                                 {"status":"ABSTAIN","reason":"adapter_source"})
        for i in range(3):
            for invalid in (b"{}", None, b'[1]', b'{"x":0,"x":1}', b'{"x":NaN}', b'\xff'):
                bad = list(PRODUCTS)
                bad[i] = invalid
                result = ShadowRun().evaluate(PANEL,*bad)
                self.assertEqual(set(result),{"status","reason"})
                self.assertEqual(result["status"],"ABSTAIN")

    def test_schema_and_synthetic(self):
        for row in self.rows:
            for marker in (1, False, "true"):
                with patch.dict(row, synthetic=marker):
                    self.reject("adapter_source")
            with patch.dict(row, score_after_match=1):
                self.reject("schema")
            with patch.dict(row["values"], unexpected="do-not-echo"):
                self.reject("schema")

    def test_adapter_limits(self):
        for i,raw in enumerate(PRODUCTS):
            inputs = list(PRODUCTS)
            inputs[i] = raw.ljust(4096)
            self.assertEqual(ShadowRun().evaluate(PANEL,*inputs)["status"],"SHADOW_ONLY")
            inputs[i] += b" "
            self.assertEqual(ShadowRun().evaluate(PANEL,*inputs),
                             dict(status="ABSTAIN",reason="adapter_size"))

    def test_rates_and_probabilities(self):
        for target,key in ((self.rows[0]["values"],"both_score"),
                           (self.rows[1]["values"]["cards"],"p"),
                           (self.rows[2]["values"],"first_over05")):
            for invalid in (False, 1.01, -1, "0.5", 10**400, None):
                with patch.dict(target,{key:invalid}):
                    self.reject("adapter_number")
        self.rows[0]["values"]["home_rate"] = 21
        self.reject("adapter_number")

    def test_precision(self):
        raw = PRODUCTS[0].replace(b'"both_score": 0.53',b'"both_score": 0.5300000000000000001')
        self.assertNotEqual(raw, PRODUCTS[0])
        result = ShadowRun().evaluate(PANEL,raw,*PRODUCTS[1:])
        self.assertEqual(result,dict(status="ABSTAIN",reason="adapter_precision"))

    def test_tactic_line(self):
        for name,value in (("cards",4.5),("corners",9.5)):
            with patch.dict(self.rows[1]["values"][name],line=value):
                self.reject("adapter_line")

    def test_product_checks_do_not_bypass_v4(self):
        with patch.dict(self.rows[0]["values"],home_rate=1.5):
            self.reject("unregistered_adapter")
        with patch.dict(self.rows[2]["values"],second_rate=1.45):
            self.reject("unregistered_adapter")
        with patch.dict(self.rows[1]["values"]["corners"],p=.42):
            self.reject("unregistered_adapter")

    def test_wrong_scope(self):
        for row in self.rows:
            fixture = row["fixture"]
            for field,value in (("case","sim-wrong"),("league","sim-other"),
                                ("kickoff_ts",fixture["kickoff_ts"]+1),("home_id","sim-other")):
                with patch.dict(fixture,{field:value}):
                    self.reject("unregistered_adapter")
            with patch.dict(fixture,home_id=fixture["away_id"]):
                self.reject("same_team")

    def test_all_swapped(self):
        for row in self.rows:
            row["fixture"].update(home_id="sim-blue",away_id="sim-red")
        self.reject("unregistered_adapter")

    def test_future_feature(self):
        for row in self.rows:
            for offset in (0,1,100):
                with patch.dict(row,feature_cutoff_ts=row["observed_ts"]+offset):
                    self.reject("adapter_clock")

    def test_late_correction(self):
        cutoff = json.loads(PANEL)["snapshot"]["observed_ts"]
        for row in self.rows:
            with patch.dict(row,available_ts=cutoff-1):
                self.reject("unregistered_adapter")
            with patch.dict(row,available_ts=cutoff):
                self.reject("unregistered_adapter")
            with patch.dict(row,available_ts=row["observed_ts"]-1):
                self.reject("adapter_clock")

    def test_times_and_staleness(self):
        decision = json.loads(PANEL)["decision_ts"]
        for row in self.rows:
            for key in ("feature_cutoff_ts","observed_ts","available_ts"):
                for value in (True, decision*1000, 1.5):
                    with patch.dict(row,{key:value}):
                        self.reject("timestamp")
            with patch.dict(row,feature_cutoff_ts=decision-4000,observed_ts=decision-3601):
                self.reject("unregistered_adapter")
            with patch.dict(row,feature_cutoff_ts=decision-5001,observed_ts=decision-5000):
                self.reject("adapter_stale")

    def test_decimal_context(self):
        expected = self.result()
        with localcontext() as ctx:
            ctx.traps[Inexact] = True
            ctx.prec = 2
            self.assertEqual(self.result(), expected)


class Accounting(unittest.TestCase):
    def test_single_count(self):
        accepted = ShadowRun()
        self.assertEqual(accepted.evaluate(PANEL,*PRODUCTS)["status"], "SHADOW_ONLY")
        for case in ("control","alias","reordered","different_sources_same_current"):
            self.assertEqual(accepted.evaluate(encode(panel_for(case)),*PRODUCTS),
                             {"status":"ABSTAIN","reason":"fixture_already_counted"})
        self.assertEqual(len(accepted.receipts()),1)

    def test_resume(self):
        run = ShadowRun()
        run.evaluate(PANEL,*PRODUCTS)
        restored = ShadowRun(json.loads(json.dumps(run.receipts())))
        self.assertEqual(restored.evaluate(PANEL,*PRODUCTS),
                         {"status":"ABSTAIN","reason":"fixture_already_counted"})
        for bad in (None, "untrusted", [False], ["g"*64]):
            with self.assertRaises(Reject):
                ShadowRun(bad)

    def test_no_reservation_for_bad_data(self):
        run = ShadowRun()
        for name in ("padded_holdout","late_prediction","near_clone","new_delivery_id"):
            self.assertEqual(run.evaluate(encode(panel_for(name)),*PRODUCTS)["status"],"ABSTAIN")
            self.assertFalse(run.receipts())
        self.assertEqual(run.evaluate(PANEL,*PRODUCTS)["status"],"SHADOW_ONLY")

    def test_race(self):
        run = ShadowRun()
        with ThreadPoolExecutor(max_workers=6) as pool:
            outcomes = list(pool.map(lambda _: run.evaluate(PANEL,*PRODUCTS)["reason"],range(12)))
        self.assertEqual(outcomes.count(OK),1)
        self.assertEqual(outcomes.count("fixture_already_counted"),11)
        self.assertEqual(len(run.receipts()),1)

    def test_alias_does_not_change_weights(self):
        expected = compare("control")[1]
        new = compare("alias")[1]
        self.assertEqual(new["duplicates_count"],1)
        self.assertEqual({**new,"duplicates_count":0},expected)

    def test_close_histories_do_not_establish_independence(self):
        v4, current = compare("near_clone")
        self.assertLess(v4["max_abs_brier_correlation"],1e-12)
        self.assertEqual(current,dict(status="ABSTAIN",reason="unregistered_history"))

    def test_no_name_as_proof(self):
        raw = panel_for("control")
        for member in raw["responses"]:
            member["model_name"] = "same name"
        self.assertEqual(ShadowRun().evaluate(encode(raw),*PRODUCTS)["unique_count"],3)

    def test_permutations(self):
        for name in ("near_clone","trial_splice","padded_holdout","different_sources_same_current"):
            row = panel_for(name)
            for seq in permutations(row["responses"]):
                result = ShadowRun().evaluate(encode(dict(row,responses=seq)),*PRODUCTS)
                self.assertEqual(result["reason"], CASES[name][1])


class Isolation(unittest.TestCase):
    def test_no_network(self):
        import socket
        with patch.object(football_adapter,"adapt",side_effect=lambda _:socket.socket()):
            with self.assertRaisesRegex(Stop,"offline_io_denied"):
                ShadowRun().evaluate(PANEL,*PRODUCTS)

    def test_cli(self):
        files = ["outcomes.example.json"] + [n+".snapshot.example.json" for n in ("football","tactic","gol")]
        with tempfile.TemporaryDirectory() as tmp:
            invalid = Path(tmp)/"invalid.json"
            invalid.write_bytes(b'{"sensitive":"do-not-echo"}')
            for panel_path,status in ((files[0],"SHADOW_ONLY"),(str(invalid),"ABSTAIN"),
                                      (str(Path(tmp)/"missing"),"ABSTAIN")):
                proc = subprocess.run([sys.executable,"-B","-S","shadow_integration.py",
                                       panel_path,*files[1:]], cwd=HERE, timeout=12,
                                      capture_output=True,check=True)
                self.assertEqual(proc.stderr,b"")
                result = json.loads(proc.stdout)
                self.assertEqual(result["status"],status)
                if status == "ABSTAIN":
                    self.assertEqual(set(result),{"status","reason"})
                    self.assertNotIn(b"do-not-echo",proc.stdout)
