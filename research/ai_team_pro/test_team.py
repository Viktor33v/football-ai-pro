import json
import math
import unittest

import benchmark as b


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
                    json.dumps(dict(p, dnb_push=p['draw']+1e-6)),
                    json.dumps({k:v for k,v in p.items() if k != 'away'})):
            with self.assertRaises(ValueError):
                b.validate(raw)



    def test_tolerance(self):
        base = b.reference()
        for field in base:
            for sign in [-1, 1]:
                with self.subTest(field=field, sign=sign):
                    bad = dict(base)
                    bad[field] += sign*5.01e-7
                    raw = json.dumps(bad)
                    with self.assertRaises(ValueError):
                        b.validate(raw)
                    self.assertEqual(b.score(raw, True)['status'], 'FAIL')
        for delta in [1e-9, 4.99e-7]:
            for field in ('dnb_push', 'home_minus1_loss', 'cards_over35'):
                good = dict(base)
                good[field] += delta
                raw = json.dumps(good)
                b.validate(raw)
                self.assertEqual(b.score(raw, True)['status'], 'PASS')

    def test_inconsistent_inside_tolerance(self):
        p = b.reference()
        p['draw'] += 3e-7
        p['dnb_push'] -= 3e-7
        result = b.score(json.dumps(p), True)
        self.assertEqual((result['hits'], result['status'], result['identities']), (20, 'FAIL', 7))

    def test_scores(self):
        p = b.reference()
        result = b.score(json.dumps(p), True)
        self.assertEqual((20, 8, True), (result['hits'], result['identities'], result['format_ok']))
        p['home'] = .6
        result = b.score(json.dumps(p), True)
        self.assertEqual(result['hits'], 19)
        self.assertLess(result['identities'], 8)
        self.assertFalse(b.score('{"a": NaN}', True)['format_ok'])
