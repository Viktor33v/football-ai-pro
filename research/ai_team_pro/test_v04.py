import json
import sys
import time
import unittest
from ledger import load_state
from pathlib import Path

import benchmark as b
import coordinator as c
import crosscheck
import transport


class Diagnostics(unittest.TestCase):
    def inspect(self, raw, reason="stop"):
        return b.diagnose(dict(message=dict(content=raw, reasoning="private-test"),
                               finish_reason=reason))

    def test_unscorable(self):
        for value, reason in [
            (None, 'empty_content'), ('  ', 'empty_content'), ([], 'content_type'),
            ('{"x":', 'truncated_json'), ('{"x":"text', 'truncated_json'),
            ('```json\n{}\n```', 'markdown'), ('{"x":1,"x":2}', 'duplicate_key'),
            ('[]', 'not_object'), ('{"a":NaN}', 'nonfinite'), ('{}', 'field_set'),
            (json.dumps(dict(b.reference(), home=True)), 'wrong_type_home'),
            ('{"a":Infinity}', 'nonfinite')]:
            with self.subTest(reason=reason):
                d = self.inspect(value)
                self.assertEqual((d['reason'], d['status'], d['hits'], d['identities']),
                                 (reason, 'NOT_EVALUATED', None, None))

    def test_missing(self):
        d = b.diagnose(dict(message=dict(reasoning_details=[{}])))
        self.assertFalse(d['has_content'])
        self.assertTrue(d['has_reasoning'])
        self.assertEqual(d['category'], 'EMPTY')

    def test_safe_metadata(self):
        raw = '{"private-test":"private-test"}'
        d = self.inspect(raw)
        self.assertEqual((d['chars'], d['field_count'], d['unexpected_count']), (len(raw), 1, 1))
        self.assertTrue(d['has_reasoning'])
        self.assertNotIn('private-test', json.dumps(d))
        self.assertNotIn('private-test', json.dumps(self.inspect(raw, 'private-test')))

    def test_length_takes_precedence(self):
        for raw in ('', '{"a":', json.dumps(b.reference())):
            d = self.inspect(raw, 'length')
            self.assertEqual((d['category'], d['hits']), ('LIMIT', None))

    def test_arithmetic(self):
        d = self.inspect(json.dumps(dict(b.reference(), dnb_ev=.9)))
        self.assertEqual((d['category'], d['hits'], d['wrong']), ('ARITHMETIC', 19, ['dnb_ev']))
        self.assertEqual(self.inspect(json.dumps(dict.fromkeys(b.reference(), 0)))['hits'], 0)

    def test_five(self):
        x = dict(sum=42, product=56, ratio=.375, fair=1.6, ev=.06)
        d = b.diagnose(dict(message=dict(content=json.dumps(x)), finish_reason='stop'), 0)
        self.assertEqual((d['hits'], d['status']), (5, 'PASS'))


class Reliability(unittest.TestCase):
    def test_two_oracles(self):
        base = b.reference()
        self.assertEqual(len(base), 20)
        for oracle in (crosscheck.conditional, crosscheck.difference):
            values = oracle()
            self.assertEqual(values.keys(), base.keys())
            for k in base:
                self.assertAlmostEqual(float(values[k]), base[k], delta=1e-14, msg=k)

    def test_deadline_stream(self):
        cmd = [sys.executable, '-c',
               'import time\nfor i in range(500): print(i, flush=True); time.sleep(.01)']
        start = time.monotonic()
        with self.assertRaisesRegex(c.Stop, "deadline"):
            transport.bounded(cmd, b'', start+.15)
        self.assertLess(time.monotonic()-start, 2)
        with self.assertRaisesRegex(c.Stop, "deadline"):
            transport.bounded(cmd, b'', time.monotonic()+121)

    def test_capabilities(self):
        a, f, g = c.MODELS
        snapshot = [dict(id=a, supported_parameters=['response_format', 'structured_outputs']),
                    dict(id=f, supported_parameters=['response_format'])]
        r = c.capabilities(snapshot)
        self.assertTrue(all(r[a].values()))
        self.assertFalse(r[f]['structured_outputs'])
        self.assertIsNone(r[g]['response_format'])
        self.assertFalse(any(c.capabilities(snapshot+snapshot)[a].values()))

    def test_persisted_ledger(self):
        state = load_state(Path(__file__).with_name("state").joinpath("ledger.json").read_bytes())
        self.assertTrue(all(0 <= v <= 32 for v in state["days"].values()))

    def test_route(self):
        rows = [dict(id=m, pricing=dict(prompt='0', completion='0')) for m in c.MODELS]
        for invalid in (rows[:-1], rows+rows, [dict(rows[0], pricing={})]+rows[1:]):
            with self.assertRaises(c.Stop):
                c.check_prices(invalid)
