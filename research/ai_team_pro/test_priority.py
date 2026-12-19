import json
import unittest
from dataclasses import replace
from unittest.mock import patch

import football_adapter
import gol_adapter
import tactic_adapter
import selective as s
import selective_data as d
from quality import Reject
from shadow_integration import ShadowRun
from shadow_probes import PANEL, PRODUCTS, encode
from shadow_study import digest


class Priority(unittest.TestCase):
    def test_complete_snapshot(self):
        for index, module in enumerate((football_adapter, tactic_adapter, gol_adapter)):
            for field in ("feature_cutoff_ts", "observed_ts", "available_ts", "values"):
                with self.subTest(index=index, field=field):
                    row = json.loads(PRODUCTS[index])
                    if field == "values":
                        values = row[field]
                        if index == 1:
                            values["cards"]["p"] += .001
                        else:
                            values[next(iter(values))] += .001
                    else:
                        row[field] -= 1
                    raw = encode(row)
                    with self.assertRaises(Reject):
                        module.adapt(raw)
                    inputs = list(PRODUCTS)
                    inputs[index] = raw
                    run = ShadowRun()
                    self.assertEqual(run.evaluate(PANEL, *inputs)["status"], "ABSTAIN")
                    self.assertEqual(run.receipts(), ())

    def test_old_receipt(self):
        f = json.loads(PRODUCTS[0])["fixture"]
        old = digest([f["league"], f["kickoff_ts"], f["home_id"], f["away_id"], "1X2"])
        self.assertEqual(ShadowRun([old]).evaluate(PANEL, *PRODUCTS)["reason"],
                         "fixture_already_counted")

    def test_reschedule_and_relabel(self):
        rows = tuple(map(d.forecast, d.indices("holdout")))
        for changed in (replace(rows[0], kickoff=rows[0].kickoff+1),
                        replace(rows[0], case="sim-new")):
            with self.assertRaisesRegex(Reject, "duplicate_fixture"):
                d.verify_forecasts("holdout", (rows[0], changed)+rows[2:])

    def test_holdout_windows(self):
        seen = set()
        for phase in d.WINDOWS:
            ids = set(d.indices(phase))
            self.assertTrue(seen.isdisjoint(ids))
            seen.update(ids)
        rows = tuple(map(d.forecast, d.indices("holdout")))
        labels = tuple(map(d.result, d.indices("holdout")))
        with self.assertRaisesRegex(Reject, "unsealed_forecast"):
            d.verified_results("holdout", (replace(rows[0], kickoff=rows[0].kickoff+1),)+rows[1:], labels)

    def test_spread_boundary(self):
        policy = s.Policy(((.5,.25,.25),), (), (1.,)*4, ())
        for amount, expected in ((.58, None), (.5800000000000001, "disagreement")):
            row = replace(d.forecast(0), laws=((.5,.25,.25), (.5,.25,.25), (amount,.21,.21)))
            with patch.object(s, "project", lambda law: (law,)):
                self.assertEqual(s.agreement(policy, row, (.54,.23,.23)), expected)
