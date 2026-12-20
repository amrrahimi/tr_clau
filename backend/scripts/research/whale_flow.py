"""Exploratory hourly taker divergence study, independent of live snapshots."""
import csv
import sys
from datetime import datetime, timezone
from whale import get, number, ThreadPoolExecutor

END = 1797800400000 - (990*3600000 if "--prior" in sys.argv else 0)
HOUR = 3600000


def fetch(coin):
    rows = get("quote/v1/klines", symbol=coin+"-SWAP-USDT", interval="1h",
               endTime=END, limit=1000)
    return [x for x in rows if int(x[0]) < END][-990:]


def evaluate(rows):
    if len(rows) != 990:
        raise ValueError("insufficient data")
    data = []
    for i,x in enumerate(rows):
        if int(x[0]) != END-(990-i)*HOUR:
            raise ValueError("gap or time mismatch")
        vol, buy = number(x[5]), number(x[9], False)
        if not 0 <= buy <= vol:
            raise ValueError("invalid taker volume")
        data.append((number(x[1]),number(x[4]),vol,2*buy-vol))
    results = []
    i = 6
    while i+6 <= len(data):
        w = data[i-6:i]
        imbalance = sum(x[3] for x in w)/sum(x[2] for x in w)
        move = w[-1][1]/w[0][0]-1
        if abs(imbalance) >= .05 and move*imbalance < 0:
            side = 1 if move > 0 else -1
            ratio = data[i+5][1]/data[i][0]
            results.append((side*(ratio-1),1+ratio))
            i += 6
        else:
            i += 1
    return results


def report(trades, fee):
    net = [g-fee*c for g,c in trades]
    return [len(net),sum(x>0 for x in net),round(10000*sum(net)/len(net),3) if net else None]


if __name__ == "__main__":
    coins = "BTC ETH SOL XRP ADA DOGE LINK".split()
    out = csv.writer(sys.stdout,lineterminator="\n")
    out.writerow("coin fee_bp events wins mean_net_bp".split())
    combined = []
    with ThreadPoolExecutor(max_workers=2) as pool:
        for coin,rows in zip(coins,pool.map(fetch,coins)):
            trades = evaluate(rows)
            combined.extend(trades)
            for fee in (0,10,20):
                out.writerow([coin,fee,*report(trades,fee/10000)])
    for fee in (0,10,20):
        out.writerow(["ALL",fee,*report(combined,fee/10000)])
