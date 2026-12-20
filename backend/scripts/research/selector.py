"""Offline walk-forward comparison of Leon hourly strategies."""
import csv
import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from app import strategies as st
from shadow_hunter import load

KINDS = "bb_breakout three_soldiers volume_breakout momentum keltner_breakout turtle adx_breakout structure_break".split()
TUNE = {k: {"reward":3.} for k in ("volume_breakout","momentum","keltner_breakout")}
TUNE["bb_breakout"] = {"mult":3.}
COINS = "ETH SOL XRP ADA DOGE LINK".split()
WARM = 90*24


def regime(btc, i):
    if i < 168:
        return None
    move = btc[i-1][3]/btc[i-168][0]-1
    return 1 if move > .03 else -1 if move < -.03 else 0


def streams(bars, fee):
    data = st.Candles(*map(list,zip(*bars)))
    candles = [dict(time=i,open=o,high=h,low=l,close=c) for i,(o,h,l,c,v) in enumerate(bars)]
    for kind in KINDS:
        p = st.parse_params(kind,TUNE.get(kind))
        signals = st.STRATEGIES[kind].signals(data,p)
        trades,_ = st.simulate(candles,signals,p["breakeven"],int(p["max_candles"]),
                               st.Fees(fee,fee),p["fee_ratio"])
        for t in trades:
            if t["exitTime"] is None:
                t = st._close(t,len(bars)-1,bars[-1][3],"end",st.Fees(fee,fee))
            yield kind,t


def choose(history, day, state):
    scores = {}
    for k,events in history.items():
        values = [r for start,end,s,r in events if day-WARM <= start and end < day and s == state]
        if len(values) >= 8 and sum(values)>0:
            scores[k] = sum(values)/(len(values)+10)
    return max(scores,key=scores.get) if scores else None


def compare(folder, year, fee, data=None):
    btc = data["BTC"] if data else load(folder,"BTC",year)
    history = {k:[] for k in KINDS}
    candidates = {}
    prices = {}
    for coin in COINS:
        bars = data[coin] if data else load(folder,coin,year)
        prices[coin] = bars
        for kind,t in streams(bars,fee):
            i = t["entryTime"]
            history[kind].append((i,t["exitTime"],regime(btc,i),t["r"]))
            candidates.setdefault((coin,i),{})[kind] = t
    selections = {i:choose(history,i,regime(btc,i)) for i in range(WARM,len(btc),24)}
    for mode in ["fixed","selector",*KINDS]:
        balances = dict.fromkeys(COINS,1.)
        positions = {}
        peak = last = 1.
        dd = hits = count = wins = 0
        for i in range(WARM,len(btc)):
            total = 0.
            for coin in COINS:
                if coin not in positions:
                    options = candidates.get((coin,i),{})
                    key = selections[i-i%24] if mode=="selector" else mode
                    if mode == "fixed":
                        key = next(iter(options),None)
                    if key in options:
                        t = options[key]
                        entry = t["entryPrice"]
                        weight = min(1.,.005*entry/abs(entry-t["stopLoss"]))
                        positions[coin] = t,weight
                mark = balances[coin]
                if coin in positions:
                    t,weight = positions[coin]
                    if t["exitTime"] == i:
                        mark *= 1 + weight*t["pnlPercent"]/100
                        balances[coin] = mark
                        del positions[coin]
                        count += 1
                        wins += t["pnlPercent"] > 0
                    else:
                        net = st.net_percent(t["side"],t["entryPrice"],prices[coin][i][3],fee,st.Fees(fee,fee))
                        mark *= 1 + weight*net/100
                total += mark/len(COINS)
            peak = max(peak,total)
            dd = max(dd,1-total/peak)
            if i%24==23:
                hits += total >= last*1.03
                last = total
        assert not positions
        yield [year,fee,mode,count,wins,round((total-1)*100,4),round(dd*100,4),hits,
               sum(k is None for k in selections.values()) if mode=="selector" else ""]


if __name__=="__main__":
    out = csv.writer(sys.stdout,lineterminator="\n")
    out.writerow("year fee_pct mode trades wins net_pct max_dd_pct days_up_3 flat_decision_days".split())
    for y in (2022,2024,2025):
        for f in (.1,.2):
            out.writerows(compare(Path(sys.argv[1]),y,f))
