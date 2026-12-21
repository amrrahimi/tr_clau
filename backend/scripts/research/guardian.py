"""Research only. Fixed rules and a deliberately impossible hindsight bound."""
import csv
import json
import sys
from pathlib import Path
from statistics import correlation, mean
from entry_lab import COINS, WARM, signals, entries, sleeve, load, fetch, ThreadPoolExecutor

FRESH = "BNB LTC BCH DOT AVAX UNI".split()


def efficient(bars,i):
    closes = [x[3] for x in bars[i-49:i]]
    path = sum(abs(x-y) for x,y in zip(closes,closes[1:]))
    return path > 0 and abs(closes[-1]-closes[0]) >= .2*path


def allowed(data,k,i,order,fee,shadow,mode):
    side,stop = order
    bars = data[k]
    if mode in ("trend","combined"):
        if not efficient(bars,i):
            return False
        if sum(side*(v[i-1][3]-v[i-24][0])>0 for v in data.values()) < 4:
            return False
    if mode in ("cost","combined"):
        price = bars[i][0]
        if side*(price-stop) < 8*price*fee:
            return False
    if mode in ("shadow","combined") and i-WARM >= 24*14:
        prior = shadow[i-WARM-337] if i-WARM>336 else 1.
        if shadow[i-WARM-1] <= prior:
            return False
    if mode in ("crowding","combined"):
        returns = {coin:[b[3]/b[0]-1 for b in v[i-72:i]] for coin,v in data.items()}
        if any(max(x)==min(x) for x in returns.values()):
            return False
        if sum(correlation(returns[k],x)>.8 for coin,x in returns.items() if coin!=k)>=3:
            return False
    return True


def ceiling(bars,orders):
    # Dynamic programming: skip any trade or collect a costless maximum
    # win if the target is ever touched, ignoring all adverse moves.
    best = [1.]*(len(bars)+1)
    for i in range(WARM,len(bars)):
        best[i+1] = max(best[i+1],best[i])
        if i not in orders:
            continue
        d,stop = orders[i]
        p = bars[i][0]
        risk = d*(p-stop)
        if risk<=0:
            continue
        for j in range(i,len(bars)):
            if d*(bars[j][1 if d==1 else 2]-p)>=3*risk:
                best[j+1] = max(best[j+1],best[i]*1.015)
                break
        else:
            # Even a final partial gain gets credit for a full win.
            best[-1] = max(best[-1],best[i]*1.015)
    return best[-1]


def summary(curve):
    peak = last = 1.
    dd = 0.
    daily = []
    for i,x in enumerate(curve,1):
        peak = max(x,peak)
        dd = max(dd,1-x/peak)
        if i%24==0:
            daily.append(x/last-1)
            last = x
    assert len(curve)==24*len(daily)
    return [len(daily),round(100*(last-1),4),round(100*(last**(1/len(daily))-1),5),
            round(100*dd,4),sum(x>=.03 for x in daily),round(100*max(daily),4)]


def study(name,data):
    orders = {k:entries(v,signals(v),"direct") for k,v in data.items()}
    days = (len(next(iter(data.values())))-WARM)//24
    bound = mean(ceiling(v,orders[k]) for k,v in data.items())
    for fee in (.001,.002):
        base = {k:sleeve(v,orders[k],"fixed",fee) for k,v in data.items()}
        shadow = list(map(mean,zip(*(r[0] for r in base.values()),strict=True)))
        for mode in ("base","trend","cost","shadow","crowding","combined"):
            results = []
            for k,v in data.items():
                selected = {i:o for i,o in orders[k].items() if i<len(v) and
                            allowed(data,k,i,o,fee,shadow,mode)}
                results.append(sleeve(v,selected,"fixed",fee))
            curve = list(map(mean,zip(*(r[0] for r in results),strict=True)))
            yield [name,fee,mode,sum(x[1] for x in results),*summary(curve),
                   round(100*(bound**(1/days)-1),5)]


if __name__=="__main__":
    writer = csv.writer(sys.stdout,lineterminator="\n")
    writer.writerow("period fee mode trades days net_pct daily_geo_pct drawdown_pct hits best_day_pct upper_daily_pct".split())
    for year in (2022,2024,2025):
        writer.writerows(study(year,{k:load(Path(sys.argv[1]),k,year) for k in COINS}))
    writer.writerows(study("other2025",{k:load(Path(sys.argv[1]),k,2025) for k in FRESH}))
    if len(sys.argv)>2:
        data=json.loads(Path(sys.argv[2]).read_text())
    else:
        with ThreadPoolExecutor(max_workers=3) as pool:
            data=dict(zip(COINS,pool.map(fetch,COINS)))
    writer.writerows(study("Toobit60d",data))
