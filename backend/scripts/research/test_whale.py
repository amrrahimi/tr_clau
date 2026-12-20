import unittest
from whale import features, study
from whale_flow import evaluate, END, HOUR


class Radar(unittest.TestCase):
    def setUp(self):
        self.raw = dict(symbol="BTC",start=0,end=1000,
                        book=dict(t=900,b=[[99,3]],a=[[100,1]]),
                        trades=[dict(t=900,ibm=True,p=99,q=1)]*10,
                        oi=dict(openInterestList=[dict(symbol="BTC",size=5)]),
                        fund=[dict(symbol="BTC",rate=0,nextFundingTime=999999)])

    def test_seller(self):
        f = features(self.raw)
        self.assertEqual((f["delta"],f["depth"]),(-10,.5))

    def test_bad_direction(self):
        self.raw["trades"][0]["ibm"]="false"
        self.assertRaises(ValueError,features,self.raw)

    def test_slow(self):
        self.raw["end"]=20000
        self.assertRaises(ValueError,features,self.raw)

    def test_entry_delay_and_funding(self):
        rows = [dict(t=i*30000,bid=100,ask=100.01,flow=.5,depth=.5,oi=i+1,
                     settlement=999999) for i in range(13)]
        rows[-1]["bid"]=101
        self.assertEqual(study(rows)["wins"],1)
        rows[2]["settlement"]=320000
        self.assertEqual(study(rows)["events"],0)

    def test_missing_hour(self):
        self.assertRaises(ValueError,evaluate,[[0]*10]*990)

    def test_flow(self):
        rows = [[END-(990-i)*HOUR,100,0,0,101,100,0,0,0,40] for i in range(990)]
        self.assertEqual(len(evaluate(rows)),164)
        rows[0][9]=101
        self.assertRaises(ValueError,evaluate,rows)
