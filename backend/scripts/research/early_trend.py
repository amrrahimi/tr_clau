"""Research only. Multi-timeframe trend study, no exchange writes."""
import csv
import sys
from itertools import product
from pathlib import Path
import numpy as np
from ignition import COINS, load
from shadow_hunter import load as archive

WARM = 480
GRID = list(product((5,10,20),(6,12),(12,48),(3,6)))


def features(x,btc,offset=0):
    idx=np.arange(WARM,len(x))
    last=idx-(idx+offset)%24
    four=idx-(idx+offset)%4
    def change(a,t,n):
        return a[t-1,3]/a[t-n,0]-1
    day={d:np.sign(change(btc,last,d*24)) for d in (5,10,20)}
    trend={d:np.sign(change(x,four,d*4)) for d in (6,12)}
    relative=np.sign(change(x,idx,24)-change(btc,idx,24))
    def rolling(v,n):
        return np.lib.stride_tricks.sliding_window_view(v,n)
    breaks={}
    for n in (12,48):
        h=rolling(x[:,1],n).max(1)[idx-n-1]
        l=rolling(x[:,2],n).min(1)[idx-n-1]
        c=x[idx-1,3]
        breaks[n]=np.where(c>h,1,np.where(c<l,-1,0))
    scale=rolling(x[:,1]-x[:,2],24).mean(1)[idx-24]
    return day,trend,relative,breaks,scale


def simulate(x,feat,params,fee,slip):
    d,t,n,m=params
    day,trend,rel,breaks,scale=feat
    direction=breaks[n]
    candidates=np.flatnonzero((direction!=0)&(direction==day[d])&
                               (direction==trend[t])&(direction==rel)&(scale>0))
    curve=np.ones(len(x)-WARM)
    wealth=1.
    cursor=trades=0
    for j in candidates:
        if j<cursor:
            continue
        curve[cursor:j]=wealth
        side=direction[j]
        entry=x[j+WARM,0]*(1+side*slip)
        distance=m*scale[j]
        qty=min(wealth/entry,wealth*.005/distance)
        wealth-=qty*entry*fee
        stop=entry-side*distance
        trades+=1
        for k in range(j,len(curve)):
            o,h,l,c=x[WARM+k,:4]
            if k>j and x.shape[1]==8:
                wealth-=side*qty*o*x[WARM+k,7]
            hit=side*((l if side==1 else h)-stop)<=0
            price=(o if side*(o-stop)<0 else stop) if hit else c
            fill=price*(1-side*slip)
            curve[k]=wealth+qty*(side*(fill-entry)-fee*fill)
            if hit or k-j>=167 or k==len(curve)-1:
                wealth=curve[k]
                cursor=k+1
                break
            stop=side*max(side*stop,side*c-distance)
    curve[cursor:]=wealth
    return curve,trades


def stats(curve):
    daily=np.r_[1.,curve[23::24]]
    r=daily[1:]/daily[:-1]-1
    return [len(r),round((daily[-1]-1)*100,4),round(100*(daily[-1]**(1/len(r))-1),6),
            round(100*max(1-curve/np.maximum.accumulate(np.maximum(1,curve))),4),
            int(sum(r>=.03)),round(max(r)*100,4)]


def study(label,data,offset=0):
    feats={k:features(x,data["BTC"],offset) for k,x in data.items() if k!="BTC"}
    for params in GRID:
        for fee,slip in ((.001,.0005),(.002,.001)):
            paths=[simulate(data[k],f,params,fee,slip) for k,f in feats.items()]
            yield [label,*params,fee,slip,sum(p[1] for p in paths),*stats(np.mean([p[0] for p in paths],axis=0))]


if __name__=="__main__":
    w=csv.writer(sys.stdout,lineterminator="\n")
    w.writerow("period btc_days four_bars breakout_hours trail fee slip trades days net_pct daily_pct dd_pct hits best_day_pct".split())
    for y in (2022,2024,2025,"other2025"):
        names=COINS if y!="other2025" else "BTC BNB LTC BCH DOT AVAX UNI".split()
        w.writerows(study(y,{k:np.array(archive(Path(sys.argv[1]),k,int(str(y)[-4:]))) for k in names}))
    # UTC midnight aligned bars, with sufficient prehistory for the 20-day filter.
    w.writerows(study("Toobit",{k:np.array(load(k)[39:1959]) for k in COINS}))
