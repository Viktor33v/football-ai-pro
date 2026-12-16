import base64
import json
import math
import unittest
from unittest.mock import patch
from urllib.error import HTTPError

import benchmark as b
import coordinator as c


class Math(unittest.TestCase):
    def test_markets(self):
        # Independent values via total goals and conditional binomial allocation.
        p = b.reference()
        delta = .05*1.6*1.1*math.exp(-2.7)
        home = draw = by_one = 0
        mass = math.exp(-2.7)
        for n in range(50):
            for h in range(n+1):
                weight = mass*math.comb(n, h)*(16/27)**h*(11/27)**(n-h)
                home += weight*(2*h > n)
                draw += weight*(2*h == n)
                by_one += weight*(2*h == n+1)
            mass *= 2.7/(n+1)
        self.assertAlmostEqual(p['home'], home-delta, 13)
        self.assertAlmostEqual(p['draw'], draw+2*delta, 13)
        self.assertAlmostEqual(p['home_minus1_push'], by_one-delta, 13)
        self.assertAlmostEqual(p['btts'], (1-math.exp(-1.6))*(1-math.exp(-1.1))+delta, 13)
        self.assertAlmostEqual(p['over25'], b.over(2.7, 2.5), 13)
        self.assertAlmostEqual(p['over2_push'], b.poisson(2.7, 2)+delta, 13)
        self.assertAlmostEqual(p['dnb_ev'], .131326164497605, 13)
        self.assertAlmostEqual(p['dnb_fair'], 1.52847390048422, 13)
        for key, value in zip(('first_over05','second_over05','corners_over95','cards_over35'),
                              (.683363230621,.787752026173,.478173977763,.397480275594)):
            self.assertAlmostEqual(p[key], value, 11)
        b.validate(json.dumps({k: round(v, 9) for k, v in p.items()}))

    def test_invalid(self):
        p = b.reference()
        for value in (True, None, '0.48', [], {}, math.nan, math.inf, -math.inf, 10**350, .4):
            with self.assertRaises(ValueError):
                b.validate(json.dumps(dict(p, home=value)))
        for raw in ('{}', '[]', 'print(42)', '{"x":1,"x":2}', json.dumps(dict(p, extra=0)),
                    json.dumps(dict(p, dnb_push=p['draw']+1e-8)),
                    json.dumps({k:v for k,v in p.items() if k != 'away'})):
            with self.assertRaises(ValueError):
                b.validate(raw)


class Runner(unittest.TestCase):
    def setUp(self):
        self.state = {}
        self.enterContext(patch("builtins.print"))
        self.calls = []
        self.cost = '0'
        self.price = '0'
        self.answers = [json.dumps(fields) for _, _, fields in b.STAGES for _ in c.MODELS]*5
        self.enterContext(patch.dict(c.os.environ, OPENROUTER_API_KEY='fake', GITHUB_TOKEN='test'))
        self.enterContext(patch.object(c, 'request', self.fake))

    def fake(self, url, token=None, body=None, method=None):
        if url.startswith(c.LEDGER):
            if method == 'PUT':
                self.assertEqual(body['branch'], c.BRANCH)
                self.state = json.loads(base64.b64decode(body['content']))
                return dict(commit=dict(sha='new'), content=dict(sha='changed'))
            return dict(content=base64.b64encode(json.dumps(self.state).encode()), sha='old')
        self.calls.append(url)
        if body is None:
            self.assertIsNone(token)
            return dict(data=[dict(id=m, supported_parameters=["response_format","structured_outputs"], pricing=dict(prompt=0, completion='0', request=self.price))
                              for m in c.MODELS])
        self.assertIs(body['provider']['allow_fallbacks'], False)
        self.assertEqual(set(body['provider']['max_price'].values()), {0})
        answer = self.answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return dict(model=body['model'], usage=dict(cost=self.cost),
                    choices=[dict(finish_reason='stop', message=dict(content=answer))])

    def test_persistence(self):
        self.assertTrue(c.run())
        self.state[c.today()] = 31
        with self.assertRaises(RuntimeError):
            c.run()
        self.assertEqual(len(self.calls), 19)
        self.assertEqual(self.state[c.today()], 32)
        with patch.object(c, 'today', return_value='2099-01-02'):
            self.assertTrue(c.run())
        self.assertEqual(self.state['2099-01-02'], 18)

    def test_429(self):
        self.answers[0] = HTTPError('', 429, '', {}, None)
        with self.assertRaises(HTTPError):
            c.run()
        self.assertEqual(len(self.calls), 2)
        self.assertEqual(self.state[c.today()], 2)

    def test_no_vote(self):
        self.answers[:3] = ['{}']*3
        self.assertFalse(c.run())
        self.assertEqual(len(self.calls), 6)

    def test_paid(self):
        for self.price in ('0.001', False, '1e-400', 'NaN'):
            with self.assertRaises(ValueError):
                c.run()
        self.assertEqual(len(self.calls), 4)
        self.price = 0
        self.cost = '0.01'
        with self.assertRaises(ValueError):
            c.run()
        self.assertEqual(len(self.calls), 6)

    def test_conflict(self):
        with patch.object(c, 'request', side_effect=[
                dict(content=b'e30=', sha='old'), HTTPError('', 409, '', {}, None)]) as req:
            with self.assertRaises(HTTPError):
                c.run()
            self.assertEqual(req.call_count, 2)

    def test_bad_counter(self):
        for used in (False, -1, 32, '0', None):
            self.state = {c.today(): used}
            with self.assertRaises(RuntimeError):
                c.run()
        self.assertFalse(self.calls)

    def test_all_prices_before_first_post(self):
        rows = [dict(id=m, pricing=dict(prompt='0', completion='0')) for m in c.MODELS]
        rows[-1]['pricing']['internal_reasoning'] = '0.002'
        with patch.object(c, 'reserve'), patch.object(c, 'request', return_value=dict(data=rows)) as req:
            with self.assertRaises(ValueError):
                c.run()
            req.assert_called_once_with(c.API + '/models')

    def test_same_task(self):
        with patch.object(c, 'request', wraps=self.fake) as req:
            self.assertTrue(c.run())
            posts = [call.args[2] for call in req.call_args_list if call.args[0].endswith('/chat/completions')]
            self.assertEqual(tuple(p['model'] for p in posts), c.MODELS*3)
            for i, body in enumerate(posts):
                self.assertEqual(body["response_format"], b.schema(i//3))
                self.assertTrue(body["provider"]["require_parameters"])
                self.assertEqual(body['messages'], [dict(role='user', content=b.STAGES[i//3][1])])
                self.assertNotIn('models', body)
                for value in b.reference().values():
                    self.assertNotIn(str(value), b.PROMPT)

    def test_scores(self):
        p = b.reference()
        result = b.score(json.dumps(p), True)
        self.assertEqual((20, 8, True), (result['hits'], result['identities'], result['format_ok']))
        p['home'] = .6
        result = b.score(json.dumps(p), True)
        self.assertEqual(result['hits'], 19)
        self.assertLess(result['identities'], 8)
        self.assertFalse(b.score('{"a": NaN}', True)['format_ok'])

    def test_catalog_429(self):
        with patch.object(c, 'reserve'), patch.object(c, 'request', side_effect=HTTPError('',429,'',{},None)) as req:
            with self.assertRaises(HTTPError):
                c.run()
            self.assertEqual(req.call_count, 1)

    def test_gates(self):
        # First model fails shape, second fails arithmetic. Only the third reaches full.
        shape, math, full = [json.dumps(fields) for _, _, fields in b.STAGES]
        bad = json.dumps(dict(b.STAGES[1][2], product=0))
        self.answers = ['{}', shape, shape, bad, math, full]
        with patch.object(c, 'request', wraps=self.fake) as req:
            self.assertFalse(c.run())
            posts = [call.args[2] for call in req.call_args_list
                     if call.args[0].endswith('/chat/completions')]
            self.assertEqual([p['model'] for p in posts], list(c.MODELS+c.MODELS[1:]+c.MODELS[2:]))
            self.assertEqual([len(p['response_format']['json_schema']['schema']['required'])
                              for p in posts], [3, 3, 3, 5, 5, 20])
