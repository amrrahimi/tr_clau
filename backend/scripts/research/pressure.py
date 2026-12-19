"""Research only. Pressure is a price-volume proxy, not measured order flow."""
import csv
import sys
from pathlib import Path
from statistics import median
from shadow_hunter import load, exit_price


def setup(window, btc):
    """48 baseline bars, 6 setup bars, 1 confirmation bar. All closed."""
    history, box, last = window[:-7], window[-7:-1], window[-1]
    high = max(x[1] for x in box)
    low = min(x[2] for x in box)
    side = int(last[3] > high) - int(last[3] < low)
    if not side or high <= low:
        return None
    typical = median(x[1]-x[2] for x in history)
    volume = median(x[4] for x in history)
    if typical <= 0 or volume <= 0 or high-low > 3*typical:
        return None
    relative = last[3]/history[-1][3] - btc[-1][3]/btc[-8][3]
    if side*relative <= 0:
        return None
    active = median(x[4] for x in box) >= 1.25*volume
    return side, low if side == 1 else high, active


def run(bars, signals, cost, filtered, curve=None):
    equity = peak = 1.
    dd = 0.
    pos = None
    trades = wins = hits = 0
    yesterday = 1.
    for i, bar in enumerate(bars):
        o, _, _, c, _ = bar
        if not pos and signals.get(i) and i+24 <= len(bars):
            side, stop, active = signals[i]
            risk = side*(o-stop)
            if (active or not filtered) and risk > 0:
                qty = min(equity/o, .005*equity/risk)
                pos = (i, side, o, stop, o+2*side*risk, qty)
        mark = equity
        if pos:
            start, side, entry, stop, target, qty = pos
            fill = exit_price(bar, side, stop, target)
            if fill is None and i-start == 23:
                fill = c
            price = c if fill is None else fill
            mark = equity + qty*(side*(price-entry)-cost*(entry+price))
            if fill is not None:
                trades += 1
                wins += mark > equity
                equity, pos = mark, None
        peak = max(peak, mark)
        dd = max(dd, 1-mark/peak)
        if i%24 == 23:
            if curve is not None:
                curve.append(mark)
            hits += mark >= 1.03*yesterday
            yesterday = mark
    assert pos is None
    return trades, wins, round((equity-1)*100,4), round(dd*100,4), hits


if __name__ == "__main__":
    root = Path(sys.argv[1])
    out = csv.writer(sys.stdout, lineterminator="\n")
    out.writerow("year coin model cost trades wins net_pct max_dd_pct days_ge_3pct".split())
    for year in (2022, 2024, 2025):
        btc = load(root, "BTC", year)
        curves = {}
        for coin in ("ETH","SOL","XRP","ADA","DOGE","LINK"):
            bars = load(root, coin, year)
            signals = {i: setup(bars[i-55:i], btc[i-8:i]) for i in range(55,len(bars))}
            for filtered in (False, True):
                for cost in (0., .001, .002):
                    curve = []
                    curves.setdefault((filtered, cost), []).append(curve)
                    out.writerow([year, coin, "pressure" if filtered else "base", cost,
                                  *run(bars, signals, cost, filtered, curve)])

        # Six equal initial sleeves. No rebalancing between coins during a year.
        for (filtered, cost), sleeves in curves.items():
            daily = [1.] + [sum(row)/len(row) for row in zip(*sleeves, strict=True)]
            peak = 1.
            dd = 0.
            for value in daily:
                peak = max(peak, value)
                dd = max(dd, 1-value/peak)
            hits = sum(y >= x*1.03 for x,y in zip(daily,daily[1:]))
            out.writerow([year,"BASKET","pressure" if filtered else "base",cost,"","",
                          round((daily[-1]-1)*100,4),round(dd*100,4),hits])
