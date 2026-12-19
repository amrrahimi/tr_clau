import unittest
from pressure import setup, run

bar = (100,101,99,100,10)
box = [(100,101,99,100,15)]*6
up = (100,103,100,102,12)
down = (100,100,97,98,12)


class PressureTests(unittest.TestCase):
    def test_long_short(self):
        for last, expected in [(up,(1,99,True)),(down,(-1,101,True))]:
            self.assertEqual(setup([bar]*48+box+[last],[bar]*8), expected)

    def test_no_relative_edge(self):
        self.assertIsNone(setup([bar]*48+box+[up],[bar]*7+[up]))

    def test_filter(self):
        sig = setup([bar]*54+[up],[bar]*8)
        self.assertFalse(sig[-1])
        self.assertEqual(run([bar]*24,{0:sig},0,True)[0],0)

    def test_both_touched(self):
        self.assertEqual(run([(100,103,98,100,10)]*24,{0:(1,99,True)},0,True)[2],-.5)

    def test_fee_and_timeout(self):
        curve = []
        self.assertEqual(run([bar]*24,{0:(1,98,True)},.001,True,curve)[2],-.05)
        self.assertAlmostEqual(curve[0],.9995)

    def test_no_incomplete_trade(self):
        self.assertEqual(run([bar]*23,{0:(1,98,True)},0,True)[0],0)
