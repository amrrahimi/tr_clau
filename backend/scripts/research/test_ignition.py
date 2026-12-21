import unittest
from ignition import signal,sleeve

B=(100,101,99,100,10,0,2000000,.001)


class IgnitionTests(unittest.TestCase):
    def test_settlement_at_entry_excluded(self):
        for d in (1,-1):
            curve,_,n=sleeve([B]*2,[(d,2),None],0,2,0,0,True)
            self.assertEqual(n,1)
            self.assertAlmostEqual(curve[-1],1-d*.00025)

    def test_gap(self):
        bars=[B,(95,97,94,96,10,0,0,0)]
        curve,_,_=sleeve(bars,[(1,2),None],0,2,0,0,False)
        self.assertAlmostEqual(curve[-1],.9875)

    def test_cost(self):
        curve,_,_=sleeve([B],[(1,2)],0,1,.001,0,False)
        self.assertAlmostEqual(curve[-1],.9995)

    def test_flow(self):
        bars=[B]*24+[(100,103,99,102,25,.05,2000000,0)]
        self.assertEqual(signal(bars,[B]*25,25,False),(1,4))
        self.assertIsNone(signal(bars,[B]*25,25,True))

    def test_future(self):
        bars=[B]*24+[(100,103,99,102,25,.3,2000000,0)]
        self.assertEqual(signal(bars+[B],[B]*26,25,True),(1,4))
