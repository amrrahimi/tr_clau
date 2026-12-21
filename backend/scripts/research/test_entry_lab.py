import unittest
from entry_lab import entries, sleeve, WARM

BAR = (100,101,99,100,10)


class EntryTests(unittest.TestCase):
    def test_confirm_waits(self):
        bars = [BAR]*WARM+[(100,103,99,102,10)]
        self.assertEqual(entries(bars,{WARM-1:(1,95,100,98)},"confirm"),{WARM+1:(1,95)})

    def test_retest_invalidation(self):
        bars = [BAR]*WARM+[(100,103,94,102,10)]
        self.assertFalse(entries(bars,{WARM-1:(1,95,100,98)},"retest"))

    def test_short_pullback(self):
        bars = [BAR]*WARM+[(100,102,98,99,10)]
        self.assertEqual(entries(bars,{WARM-1:(-1,104,100,102)},"pullback"),{WARM+1:(-1,104)})

    def test_stop_first(self):
        bars = [BAR]*WARM+[(100,107,97,101,10)]
        self.assertAlmostEqual(sleeve(bars,{WARM:(1,98)},"partial",0)[0][-1],.995)

    def test_partial_both_targets(self):
        bars = [BAR]*WARM+[(100,107,99,101,10)]
        self.assertAlmostEqual(sleeve(bars,{WARM:(1,98)},"partial",0)[0][-1],1.01)

    def test_trail_next_bar_only(self):
        bars = [BAR]*WARM+[(100,104,99,103,10),(102,103,100,100,10)]
        self.assertAlmostEqual(sleeve(bars,{WARM:(1,98)},"trail",0)[0][-1],1.0025)

    def test_roundtrip_cost(self):
        bars = [BAR]*(WARM+1)
        self.assertAlmostEqual(sleeve(bars,{WARM:(1,98)},"fixed",.001)[0][-1],.9995)
