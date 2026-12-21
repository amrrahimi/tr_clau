import unittest
from guardian import WARM, allowed, ceiling, summary
from rotation import weights, simulate

BAR = (100.,101.,99.,100.,1.)


class GuardTests(unittest.TestCase):
    def test_calendar(self):
        self.assertEqual(summary([1.04]*24+[1.]*24)[2],0.)
        self.assertEqual(summary([1.04]*24+[1.]*24)[4],1)

    def test_overlapping_wins(self):
        bars = [BAR]*(WARM+2)+[(100,107,99,106,1)]
        self.assertAlmostEqual(ceiling(bars,{WARM:(1,98),WARM+1:(1,98)}),1.015)

    def test_nonoverlapping(self):
        bars = [BAR]*WARM+[(100,107,99,106,1)]*2
        self.assertAlmostEqual(ceiling(bars,{WARM:(1,98),WARM+1:(1,98)}),1.015**2)

    def test_shadow_previous_only(self):
        bars = {"x":[BAR]*(WARM+337)}
        self.assertFalse(allowed(bars,"x",WARM+336,(1,98),.001,[.9]*336+[2.],"shadow"))

    def test_cash(self):
        self.assertEqual(simulate({"x":[BAR]*(WARM+24)},7,.001)[1],0)

    def test_future_excluded(self):
        bars = [BAR]*WARM
        self.assertEqual(weights({"x":bars+[(100,200,99,200,1)]},WARM,7),{})
