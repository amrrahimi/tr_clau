import unittest
from selector import choose, regime, streams, WARM


class SelectionTests(unittest.TestCase):
    def test_future_and_unfinished(self):
        day = WARM+100
        h = {"a":[(200,201,1,1)]*8, "b":[(200,day,1,50)]*8}
        self.assertEqual(choose(h,day,1),"a")
        self.assertEqual(choose(h,day+1,1),"b")

    def test_no_edge(self):
        self.assertIsNone(choose({"a":[(500,501,0,-1)]*20},WARM,0))

    def test_regime_and_minimum(self):
        self.assertIsNone(choose({"a":[(500,501,1,1)]*7},WARM,1))
        self.assertIsNone(choose({"a":[(500,501,1,1)]*8},WARM,-1))

    def test_prior_only(self):
        bars = [(100,101,99,100,10)]*168
        self.assertEqual(regime(bars+[(100,201,99,200,10)],168),0)

    def test_prefix(self):
        import random
        rng = random.Random(54)
        bars = []
        p = 100
        for i in range(1500):
            q = p*(1+rng.uniform(-.02,.02))
            bars.append((p,max(p,q)*1.002,min(p,q)*.998,q,rng.random()*100))
            p = q
        def closed(data):
            return [(k,t) for k,t in streams(data,.1) if t["exitTime"]<999]
        expected = closed(bars[:1000])
        self.assertTrue(expected)
        self.assertEqual(expected, closed(bars))
