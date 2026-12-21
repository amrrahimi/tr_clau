"""Daily spot-style rotation on hourly prices. No live trading."""
import csv
import json
import sys
from pathlib import Path
from statistics import pstdev
from guardian import WARM, FRESH, COINS, load, summary, fetch, ThreadPoolExecutor


def weights(data,i,days):
    scores = {}
    for coin,bars in data.items():
        prices = [bars[t][3] for t in range(i-1-24*days,i,24)]
        vol = pstdev(b/a-1 for a,b in zip(prices,prices[1:]))
        change = prices[-1]/prices[0]-1
        if vol and change > 0:
            scores[coin] = change/vol
    return {k:.5 for k in sorted(scores,key=scores.get,reverse=True)[:2]}


def simulate(data,days,fee):
    cash = 1.
    units = {}
    curve = []
    n = len(next(iter(data.values())))
    for i in range(WARM,n):
        if (i-WARM)%24==0:
            w = weights(data,i,days)
            prices = {k:v[i][0] for k,v in data.items()}
            value = cash+sum(x*prices[k] for k,x in units.items())
            for k,x in list(units.items()):
                sell = max(0.,x-w.get(k,0)*value/prices[k])
                cash += sell*prices[k]*(1-fee)
                units[k] -= sell
            buys = {k:max(0.,a*value-units.get(k,0)*prices[k]) for k,a in w.items()}
            need = sum(buys.values())*(1+fee)
            scale = min(1.,max(0.,cash)/need) if need else 0.
            for k,x in buys.items():
                units[k] = units.get(k,0)+scale*x/prices[k]
            cash -= scale*need
        curve.append(cash+sum(x*data[k][i][3]*(1-fee) for k,x in units.items()))
    return summary(curve)


if __name__=="__main__":
    writer = csv.writer(sys.stdout,lineterminator="\n")
    writer.writerow("period lookback fee days net_pct daily_geo_pct drawdown_pct hits best_day_pct".split())
    for y in [2022,2024,2025,"other2025","Toobit60d"]:
        if y=="Toobit60d":
            if len(sys.argv)>2:
                data=json.loads(Path(sys.argv[2]).read_text())
            else:
                with ThreadPoolExecutor(max_workers=3) as pool:
                    data=dict(zip(COINS,pool.map(fetch,COINS)))
        else:
            data={k:load(Path(sys.argv[1]),k,2025 if y=="other2025" else y)
                  for k in (FRESH if y=="other2025" else COINS)}
        for days in (7,30):
            for fee in (.001,.002):
                writer.writerow([y,days,fee,*simulate(data,days,fee)])
