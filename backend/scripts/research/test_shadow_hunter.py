import unittest
from shadow_hunter import exit_price, signal, simulate

BASE = [(100,101,99,100,10)]*24
LOW = (99,101,98,100,20)
HIGH = (101,102,99,100,20)


class HunterTests(unittest.TestCase):
    def test_sides(self):
        self.assertEqual(signal(BASE+[LOW]), 1)
        self.assertEqual(signal(BASE+[HIGH]), -1)

    def test_ambiguous_or_quiet(self):
        self.assertEqual(signal(BASE+[(99,102,98,100,20)]), 0)
        self.assertEqual(signal(BASE+[(99,101,98,100,10)]), 0)

    def test_stop_first(self):
        self.assertEqual(exit_price((100,105,97,100,5),1,98,104),98)
        self.assertEqual(exit_price((100,103,95,100,5),-1,102,96),102)

    def test_gap(self):
        self.assertEqual(exit_price((94,97,93,95,5),1,98,104),94)

    def test_next_open_and_fees(self):
        bars = BASE+[LOW,(101,108,100,106,10)]+BASE[:11]
        self.assertEqual(simulate(bars,0)[:3], (1,1,1.0))
        self.assertEqual(simulate(bars,.001)[2], .965)

    def test_timeout(self):
        self.assertEqual(simulate(BASE+[LOW]+BASE[:12],.001)[:3], (1,0,-.05))


if __name__ == "__main__":
    unittest.main()
