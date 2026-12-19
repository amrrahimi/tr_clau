"""Offline, hourly false-breakout simulator. No exchange or account access."""
import csv
import math
import statistics
import sys
from datetime import datetime, timedelta
from pathlib import Path


def load(folder, coin, year):
    bars = []
    start = datetime(year, 1, 1)
    with (folder / f"{coin}USDT_1h.csv").open() as f:
        for t, *data in list(csv.reader(f))[1:]:
            if not t.startswith(str(year)):
                continue
            if datetime.fromisoformat(t) != start + timedelta(hours=len(bars)):
                raise ValueError(f"Gap or duplicate at {t}")
            o, h, l, c, v = map(float, data)
            if not (all(map(math.isfinite, (o,h,l,c,v))) and 0 < l <= min(o,c)
                    and h >= max(o,c) and v >= 0):
                raise ValueError(t)
            bars.append((o,h,l,c,v))
    if len(bars) != (datetime(year+1,1,1)-start).days*24:
        raise ValueError("Incomplete year")
    return bars


def signal(window):
    prior = window[:-1]
    o,h,l,c,v = window[-1]
    floor = min(x[2] for x in prior)
    ceiling = max(x[1] for x in prior)
    if not floor < c < ceiling or v < 1.5*statistics.median(x[4] for x in prior):
        return 0
    if l < floor and h <= ceiling and c > max(o, (h+l)/2):
        return 1
    if h > ceiling and l >= floor and c < min(o, (h+l)/2):
        return -1
    return 0


def exit_price(bar, side, stop, target):
    o,h,l,_,_ = bar
    adverse, favorable = (l,h) if side == 1 else (h,l)
    if side*(adverse-stop) <= 0:
        return o if side*(o-stop) < 0 else stop
    if side*(favorable-target) >= 0:
        return target


def simulate(bars, cost, direction=0):
    equity = peak = 1.
    dd = 0.
    trades = []
    days = []
    pos = None
    for i, bar in enumerate(bars):
        o,h,l,c,_ = bar
        if pos is None and 25 <= i <= len(bars)-12:
            side = signal(bars[i-25:i])
            if side and direction in (0, side):
                stop = bars[i-1][2 if side == 1 else 1]
                distance = side*(o-stop)
                if distance > 0:
                    qty = min(equity/o, .005*equity/distance)
                    pos = (i,side,o,stop,o+side*2*distance,qty)
        mark = equity
        if pos:
            first,side,entry,stop,target,qty = pos
            price = exit_price(bar,side,stop,target)
            if price is None and i-first == 11:
                price = c
            px = c if price is None else price
            mark = equity + qty*(side*(px-entry)-cost*(entry+px))
            if price is not None:
                trades.append(mark-equity)
                equity, pos = mark, None
        peak = max(peak, mark)
        dd = max(dd, 1-mark/peak)
        if i % 24 == 23:
            days.append(mark)
    return (len(trades), sum(x>0 for x in trades), round((equity-1)*100,3),
            round(dd*100,3), sum(y >= x*1.03 for x,y in zip([1.]+days, days)))


if __name__ == "__main__":
    out = csv.writer(sys.stdout, lineterminator="\n")
    out.writerow("year coin cost side trades wins net_pct max_dd_pct days_ge_3pct".split())
    for year in (2022, 2024, 2025):
        for coin in ("BTC","ETH","SOL"):
            bars = load(Path(sys.argv[1]), coin, year)
            for fee in (0.,.001,.002):
                for direction in (0,1,-1):
                    out.writerow([year,coin,fee,direction,*simulate(bars,fee,direction)])
