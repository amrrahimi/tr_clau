"""Offline hourly momentum study. Raw snapshots from ignition_data.py."""
from ignition_data import H, END, COINS, Path, json
from statistics import median, mean
from whale import number
import csv
import sys


def load(k):
    def read(j):
        return json.loads(Path(f"ign_{k}_{j}.json").read_text())
    rows = {}
    for j in (0,1):
        for r in read(j):
            t = int(r[0])
            if not END-1980*H <= t < END-j*990*H or t < END-(j+1)*990*H:
                continue
            o,h,l,c,v = map(number,r[1:6])
            buy = number(r[9],False)
            if t in rows or not (l<=min(o,c)<=max(o,c)<=h and 0<=buy<=v):
                raise ValueError((k,t))
            rows[t] = o,h,l,c,v,2*buy/v-1,number(r[7])
    rates = {}
    for r in read(2):
        t = int(r["settleTime"])
        if END-1980*H <= t < END:
            if r["symbol"] != k+"-SWAP-USDT" or t in rates or r["period"]!="8H":
                raise ValueError((k,t))
            rates[t] = number(r["settleRate"],False)
    times = range(END-1980*H,END,H)
    if set(rates)!={t for t in times if t%(8*H)==0}:
        raise ValueError("funding gap "+k)
    return [(*rows[t],rates.get(t,0.)) for t in times]


def signal(bars,btc,i,flow):
    prev = bars[i-25:i-1]
    o,h,l,c,v,delta,quote,_ = bars[i-1]
    if v < 2*median(x[4] for x in prev) or quote < 1000000:
        return None
    scale = median(x[1]-x[2] for x in prev)
    if scale<=0 or mean(x[1]-x[2] for x in prev[-4:]) > 1.2*scale:
        return None
    d = int(c>max(x[1] for x in prev))-int(c<min(x[2] for x in prev))
    if not d or d*(c/o-btc[i-1][3]/btc[i-1][0]) <= 0:
        return None
    if flow and d*delta < .1:
        return None
    return d,2*scale


def sleeve(bars,signals,start,end,fee,slip,funding):
    equity = 1.
    curve = []
    count = paid = 0
    pos = None
    for i in range(start,end):
        o,h,l,c,_,_,_,rate = bars[i]
        if pos and funding and rate:
            equity -= side*qty*o*rate
            paid += 1
        if not pos and signals[i]:
            side,risk = signals[i]
            entry = o*(1+side*slip)
            qty = min(equity/entry,.005*equity/risk)
            equity -= qty*entry*fee
            stop = entry-side*risk
            pos = True
            first = i
            count += 1
        mark = equity
        if pos:
            hit = side*((l if side==1 else h)-stop)<=0
            px = (o if side*(o-stop)<0 else stop) if hit else c
            fill = px*(1-side*slip)
            mark += qty*(side*(fill-entry)-fee*fill)
            if hit or i-first==23 or i==end-1:
                equity,pos = mark,None
            else:
                stop = side*max(side*stop,side*c-risk)
        curve.append(mark)
    return curve,count,paid


def run(data):
    for flow in (False,True):
        sig = {k:{i:signal(data[k],data["BTC"],i,flow) for i in range(60,1980)}
               for k in COINS[1:]}
        for start,end in ((60,1020),(1020,1980),(60,1980)):
            for fee,slip,fund in [(0,0,False),(.001,0,False),(.001,.0005,False),
                                  (.001,.0005,True),(.002,.001,True)]:
                runs = [sleeve(data[k],sig[k],start,end,fee,slip,fund) for k in sig]
                peak = last = 1.
                dd = 0.
                daily = []
                for i,row in enumerate(zip(*(a[0] for a in runs),strict=True),1):
                    x = mean(row)
                    peak = max(peak,x)
                    dd = max(dd,1-x/peak)
                    if i%24==0:
                        daily.append(x/last-1)
                        last=x
                yield [start,end,int(flow),fee,slip,int(fund),sum(a[1] for a in runs),
                       sum(a[2] for a in runs),round(100*(last-1),5),round(100*dd,4),
                       round(100*(last**(1/len(daily))-1),6),round(100*max(daily),4),
                       sum(x>=.03 for x in daily)]


if __name__=="__main__":
    data={k:load(k) for k in COINS}
    writer=csv.writer(sys.stdout,lineterminator="\n")
    writer.writerow("start end flow fee slip funding trades settlements net_pct dd_pct daily_geo_pct best_day_pct hits".split())
    writer.writerows(run(data))
