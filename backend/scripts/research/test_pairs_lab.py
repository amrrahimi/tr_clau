import unittest
import numpy as np
from pairs_lab import select,leg_pair,simulate


class PairTests(unittest.TestCase):
    def setUp(self):
        self.x=np.ones((5,8))
        self.x[:,-1]=0
        self.y=self.x.copy()
        self.x[0,3]=np.exp(.025)

    def play(self,fee=0,fund=False,reverse=False):
        return leg_pair(self.x,self.y,0,.01,1,5,fee,0,fund,reverse)

    def test_roundtrip(self):
        self.assertAlmostEqual(self.play(.001)[0][-1],.998)

    def test_direction(self):
        self.x[2,0]=.98
        self.assertAlmostEqual(self.play()[0][-1],1.01)
        self.assertAlmostEqual(self.play(reverse=True)[0][-1],.99)

    def test_funding(self):
        self.x[1:3,-1]=.01
        self.assertAlmostEqual(self.play(fund=True)[0][-1],1.005)

    def test_no_future_selection(self):
        rng=np.random.default_rng(42)
        common=rng.normal(0,.01,600).cumsum()
        d={k:np.tile(np.exp(common+rng.normal(0,.004,600))[:,None],(1,8)) for k in 'abcdef'}
        picks=select(d,480)
        self.assertTrue(picks)
        self.assertEqual(len({k for p in picks for k in p[:2]}),2*len(picks))
        d['a'][480:]*=20
        self.assertEqual(picks,select(d,480))

    def test_cash(self):
        self.assertEqual(simulate({'x':np.ones((504,8))},[(480,[])],0,0,False)[3],0)
