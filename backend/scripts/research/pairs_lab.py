"""Offline walk-forward, dollar-neutral at entry. No trading APIs."""
import csv
import sys
from itertools import combinations
from pathlib import Path
import numpy as np
from ignition import COINS, load
from shadow_hunter import load as archive

TRAIN, BLOCK = 480, 240


def select(data,start):
    logs = {k:np.log(v[start-TRAIN:start,3]) for k,v in data.items()}
    ranked = []
    for a,b in combinations(sorted(data),2):
        x,y = logs[a],logs[b]
        s = x-y
        sd = s.std()
        if sd < .005 or min(np.diff(x).std(),np.diff(y).std())==0:
            continue
        corr = np.corrcoef(np.diff(x),np.diff(y))[0,1]
        drift = abs(s[:240].mean()-s[240:].mean())/sd
        crossings = np.count_nonzero(np.diff(s>s.mean()))
        if corr >= .6 and drift <= 1 and crossings >= 8:
            ranked.append((corr/(1+drift),a,b,s.mean(),sd))
    used = set()
    picks = []
    for score,a,b,m,sd in sorted(ranked,reverse=True):
        if not used.intersection((a,b)):
            used.update((a,b))
            picks.append((a,b,m,sd))
            if len(picks)==2:
                break
    return picks


def leg_pair(x,y,m,sd,start,end,fee,slip,fund,reverse=False):
    # One unit of capital, two half-notional legs, open on next bar.
    cash = 1.
    side = count = wins = 0
    curve = []
    for i in range(start,end):
        a,b = x[i,0],y[i,0]
        z = (np.log(x[i-1,3]/y[i-1,3])-m)/sd
        if side and fund:
            cash -= u*a*x[i,-1]+v*b*y[i,-1]
        close = side and (side*z>=-.25 or side*z<=-3.5 or i-first>=48)
        if not side and 2<=abs(z)<3.5 and i<end-1:
            side = -1 if z>0 else 1
            base,first = cash,i
            signed = -side if reverse else side
            u,v = signed*cash/(2*a),-signed*cash/(2*b)
            cash -= (fee+slip)*cash
            count += 1
        if side:
            p,q = (a,b) if close else (x[i,3],y[i,3])
            mark = cash+u*p+v*q-(fee+slip)*(abs(u*p)+abs(v*q))
            if close or i==end-1:
                cash = mark
                wins += cash>base
                side = 0
        else:
            mark = cash
        curve.append(mark)
    return np.array(curve),count,wins


def simulate(data,plan,fee,slip,fund,reverse=False):
    curve = [1.]
    trades = wins = 0
    n = len(next(iter(data.values())))
    for start,picks in plan:
        end = min(start+BLOCK,n)
        block = np.ones(end-start)
        for a,b,m,sd in picks:
            path,t,w = leg_pair(data[a],data[b],m,sd,start,end,fee,slip,fund,reverse)
            block += (path-1)/2
            trades += t
            wins += w
        curve.extend(curve[-1]*block)
    x = np.array(curve)
    daily = x[24::24]/x[:-1:24]-1
    return [trades,wins,len(daily),round(100*(x[-1]-1),4),
            round(100*(x[-1]**(1/len(daily))-1),5),
            round(100*max(1-x/np.maximum.accumulate(x)),4),
            round(100*max(daily),4),int(sum(daily>=.03))]


def study(name,data):
    n = len(next(iter(data.values())))
    assert n>TRAIN and n%24==0 and all(len(v)==n for v in data.values())
    plan = [(i,select(data,i)) for i in range(TRAIN,n,BLOCK)]
    for fee,slip,fund in [(0,0,False),(.001,0,False),(.001,.0005,False),
                          (.001,.0005,True),(.002,.001,True)]:
        if fund and name!="Toobit":
            continue
        for reverse in (False,True):
            yield [name,"reverse" if reverse else "revert",fee,slip,int(fund),
                   *simulate(data,plan,fee,slip,fund,reverse)]


if __name__=="__main__":
    writer = csv.writer(sys.stdout,lineterminator="\n")
    writer.writerow("period model fee slip funding trades wins days net_pct daily_geo_pct dd_pct best_day_pct hits".split())
    for y in (2022,2024,2025,"other2025"):
        names = COINS if y!="other2025" else "BTC BNB LTC BCH DOT AVAX UNI".split()
        writer.writerows(study(y,{k:np.array(archive(Path(sys.argv[1]),k,int(str(y)[-4:]))) for k in names}))
    writer.writerows(study("Toobit",{k:np.array(load(k)[-1920:]) for k in COINS}))
