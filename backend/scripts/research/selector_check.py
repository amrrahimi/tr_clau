"""Frozen Toobit window, 90 days warmup followed by 30 days evaluation."""
from concurrent.futures import ThreadPoolExecutor
import csv
import sys
from whale import get, number
from selector import COINS, compare

END = 1797800400000
HOUR = 3600000


def fetch(coin):
    bars = []
    for offset in (2880,1920,960):
        end = END-(offset-960)*HOUR
        raw = get("quote/v1/klines", symbol=coin+"-SWAP-USDT", interval="1h",
                  endTime=end, limit=1000)
        rows = [r for r in raw if int(r[0]) < end][-960:]
        if len(rows)!=960:
            raise ValueError(coin)
        for i,r in enumerate(rows):
            if int(r[0]) != end-(960-i)*HOUR:
                raise ValueError("gap: "+coin)
            o,h,l,c,v = map(number,r[1:6])
            if not l <= min(o,c) <= max(o,c) <= h:
                raise ValueError("bad bar")
            bars.append((o,h,l,c,v))
    return bars


if __name__ == "__main__":
    with ThreadPoolExecutor(max_workers=3) as pool:
        data = dict(zip(["BTC",*COINS],pool.map(fetch,["BTC",*COINS])))
    writer = csv.writer(sys.stdout,lineterminator="\n")
    writer.writerow("window fee_pct mode trades wins net_pct max_dd_pct days_up_3 flat_decision_days".split())
    for fee in (.1,.2):
        writer.writerows(compare(None,"Toobit30d",fee,data))
