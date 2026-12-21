import unittest
import numpy as np
from early_trend import features,simulate,stats,WARM


class TrendTests(unittest.TestCase):
    def test_prefix(self):
        x=np.random.default_rng(42).uniform(1,2,(600,5))
        a=features(x,x)
        x[520:]*=2
        b=features(x,x)
        for left,right in zip(a,b):
            if isinstance(left,dict):
                for key in left:
                    np.testing.assert_equal(left[key][:41],right[key][:41])
            else:
                np.testing.assert_equal(left[:41],right[:41])

    def test_cash(self):
        x=np.ones((WARM+48,5))
        path,n=simulate(x,features(x,x),(20,6,12,3),.001,.0005)
        self.assertEqual(n,0)
        self.assertEqual(stats(path),[2,0,0,0,0,0])

    def test_calendar(self):
        self.assertEqual(stats(np.repeat([1.04,1.],24))[2:5],[0.,3.8462,1])
