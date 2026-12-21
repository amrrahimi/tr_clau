"""Offline volume breakout execution experiment."""
import csv
import sys
from pathlib import Path
from selector import COINS, st, load
WARM = 60*24
from selector_check import fetch, ThreadPoolExecutor, END, HOUR

ENTRIES = ("direct","confirm","pullback","retest")
EXITS = ("fixed","trail","partial")


def signals(bars):
    data = st.Candles(*map(list,zip(*bars)))
    p = st.parse_params("volume_breakout",{"reward":3.})
    atr = st.ind.atr(data.highs,data.lows,data.closes,p["length"])
    result = {}
    for sig in st.STRATEGIES["volume_breakout"].signals(data,p):
        i = sig.index
        d = 1 if sig.side == st.LONG else -1
        edge = sig.stop_price + d*p["kc_mult"]*atr[i]
        result[i] = (d,sig.stop_price,data.closes[i],edge)
    return result


def entries(bars, candidates, mode):
    orders = {}
    for i,(side,stop,close,edge) in candidates.items():
        if i < WARM-1:
            continue
        if mode=="direct":
            orders[i+1] = side,stop
            continue
        level = close + .25*(stop-close) if mode=="pullback" else edge
        for j in range(i+1,min(len(bars),i+(2 if mode=="confirm" else 7))):
            _,h,l,c,_ = bars[j]
            extreme = l if side==1 else h
            if side*(extreme-stop)<=0:
                break
            ok = side*(c-close)>0 if mode=="confirm" else side*(extreme-level)<=0<side*(c-level)
            if ok:
                orders[j+1] = side,stop
                break
    return orders


def sleeve(bars, orders, style, fee):
    equity = 1.
    curve = []
    pos = None
    count = wins = 0
    for i in range(WARM,len(bars)):
        o,h,l,c,_ = bars[i]
        if pos is None and i in orders:
            side,stop = orders[i]
            risk = side*(o-stop)
            if risk > 0 and o+side*3*risk>0:
                entry = o
                qty = min(equity/o,.005*equity/risk)
                pos = (entry,qty)
                initial = equity
                equity -= qty*entry*fee
        if pos is not None:
            bad,good = (l,h) if side==1 else (h,l)
            fill = None
            if side*(bad-stop)<=0:
                fill = o if side*(o-stop)<0 else stop
            else:
                if style=="partial" and qty==pos[1] and side*(good-entry)>=risk:
                    half = entry+side*risk
                    qty *= .5
                    equity += qty*(risk-half*fee)
                if side*(good-entry)>=3*risk:
                    fill = entry+side*3*risk
                elif style=="trail":
                    stop = side*max(side*stop,side*c-risk)
                if fill is None and i==len(bars)-1:
                    fill = c
            if fill is not None:
                equity += qty*(side*(fill-entry)-fill*fee)
                pos = None
                count += 1
                wins += equity>initial
        curve.append(equity if pos is None else equity+qty*(side*(c-entry)-c*fee))
    return curve,count,wins


def compare(name,data):
    raw = {k:signals(v) for k,v in data.items()}
    for mode in ENTRIES:
        orders = {k:entries(v,raw[k],mode) for k,v in data.items()}
        for style in EXITS:
            for fee in (.001,.002):
                runs = [sleeve(v,orders[k],style,fee) for k,v in data.items()]
                peak = prior = 1.
                dd = hits = 0
                for i,row in enumerate(zip(*(r[0] for r in runs),strict=True),1):
                    value = sum(row)/len(row)
                    peak = max(peak,value)
                    dd = max(dd,1-value/peak)
                    if i%24==0:
                        hits += value>=prior*1.03
                        prior = value
                yield [name,mode,style,fee,sum(r[1] for r in runs),sum(r[2] for r in runs),
                       round(100*(value-1),4),round(100*dd,4),hits]


if __name__=="__main__":
    writer = csv.writer(sys.stdout,lineterminator="\n")
    writer.writerow("period entry exit fee trades wins net_pct max_dd_pct days_up_3".split())
    for year in (2022,2024,2025):
        writer.writerows(compare(year,{k:load(Path(sys.argv[1]),k,year) for k in COINS}))
    with ThreadPoolExecutor(max_workers=3) as pool:
        data = dict(zip(COINS,pool.map(fetch,COINS)))
        writer.writerows(compare("Toobit30d",{k:v[720:] for k,v in data.items()}))
        writer.writerows(compare("Prior30d",{k:v[:-720] for k,v in data.items()}))
