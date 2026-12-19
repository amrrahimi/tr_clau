import unittest
import resilience as r


class SimulationTests(unittest.TestCase):
    def setUp(self):
        self.p = {k: [100.] * 150 for k in r.COINS}

    def run_model(self, mode, fee=0):
        return r.simulate(self.p, r.DATES[110], r.DATES[124], mode, fee)

    def test_round_trip_fee(self):
        self.assertEqual(self.run_model("hold", .001)[3], round(100*(.999/1.001-1), 2))

    def test_jump_on_execution_day_cannot_trigger_own_purchase(self):
        self.p["btc"][110:] = [200.] * 40
        self.assertEqual(self.run_model("trend")[3], 0)

    def test_drawdown_from_peak(self):
        self.p["btc"][115] = 200
        self.assertEqual(self.run_model("hold")[4], 50)

    def test_cash_on_flat_tape(self):
        for mode in ["resilience", "trend", "scaled"]:
            self.assertEqual(self.run_model(mode, .001)[3:5], [0, 0])

    def test_hold_return(self):
        self.p["btc"][124] = 120
        self.assertEqual(self.run_model("hold")[3], 20)


if __name__ == "__main__":
    unittest.main()
