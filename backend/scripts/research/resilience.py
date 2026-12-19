"""Offline-only daily price research. No account imports or exchange orders."""
import csv
import datetime as dt
import math
import statistics as stats
import sys
from pathlib import Path

COINS = "btc eth ltc xrp bch ada doge link".split()
START = dt.date(2020, 1, 1)
END = dt.date(2026, 5, 23)
DATES = [(START + dt.timedelta(days=i)).isoformat() for i in range((END - START).days + 1)]


def load(folder):
    prices = {}
    for coin in COINS:
        with (folder / (coin + ".csv")).open(encoding="utf-8-sig") as src:
            rows = csv.reader(src)
            header = next(rows)
            if header[0] == "time":
                col = header.index("PriceUSD")
            else:
                col = 1
                rows = [header, *rows]
            data = {}
            for row in rows:
                if row and DATES[0] <= row[0] <= DATES[-1]:
                    if row[0] in data:
                        raise ValueError("Duplicate observation " + row[0])
                    data[row[0]] = float(row[col])
            prices[coin] = [data[date] for date in DATES]
            if not all(math.isfinite(x) and x > 0 for x in prices[coin]):
                raise ValueError("Invalid price in " + coin)
    return prices


def select(p, t, mode):
    btc = p["btc"]
    if mode == "hold":
        return ["btc"]
    if btc[t] <= stats.mean(btc[t-99:t+1]):
        return []
    if mode in ("trend", "scaled"):
        return ["btc"]
    # Recovering breadth and BTC above its 100-day mean.
    if sum(x[t] > x[t-5] for x in p.values()) < 5:
        return []
    down = [j for j in range(t-29, t+1) if btc[j] < btc[j-1]]
    if len(down) < 5:
        return []
    scores = {}
    for coin, x in p.items():
        if coin == "btc" or x[t] <= x[t-20]:
            continue
        excess = [x[j]/x[j-1] - btc[j]/btc[j-1] for j in down]
        vol = stats.pstdev(x[j]/x[j-1] for j in range(t-29, t+1))
        if vol > 0 and stats.median(excess) > 0:
            scores[coin] = stats.median(excess) / vol
    return sorted(scores, key=scores.get, reverse=True)[:2]


def simulate(p, start, end, mode, cost, phase=0):
    # Rebalance once every seven days using yesterday's information.
    # Fractional spot units, no leverage. Missing slots remain in cash.
    a, b = DATES.index(start), DATES.index(end)
    assert 100 <= a < b and 0 <= cost < 1
    cash, units, peak, prev = 1., {}, 1., 1.
    dd = entries = exposed = 0
    daily = []
    for i in range(a, b+1):
        values = {k: v*p[k][i] for k, v in units.items()}
        equity = cash + sum(values.values())
        if i == b or (i-a) % 7 == phase:
            picks = [] if i == b else select(p, i-1, mode)
            slots = 2 if mode == "resilience" else 1
            weight = 1 / slots
            if mode == "scaled" and picks:
                btc = p["btc"]
                vol = stats.pstdev(btc[j]/btc[j-1]-1 for j in range(i-30, i)) * math.sqrt(365)
                weight = min(1., .20/vol) if vol else 0.
            targets = {k: equity*weight for k in picks if weight > 0}
            picks = list(targets)
            # Sell first, then scale purchases to available cash after costs.
            for k, v in values.items():
                sold = max(0., v-targets.get(k, 0.))
                cash += sold*(1-cost)
                values[k] -= sold
            buys = {k: max(0., v-values.get(k, 0.)) for k, v in targets.items()}
            total = sum(buys.values())*(1+cost)
            scale = min(1., cash/total) if total else 0.
            entries += len(set(picks)-set(units))
            for k, v in buys.items():
                values[k] = values.get(k, 0.) + v*scale
            cash -= total*scale
            units = {k: values[k]/p[k][i] for k in picks}
            equity = cash + sum(values.values())
        exposed += bool(units)
        peak = max(peak, equity)
        dd = max(dd, 1-equity/peak)
        if i > a:
            daily.append(equity/prev-1)
        prev = equity
    assert not units and abs(cash-equity) < 1e-8
    return [mode, phase, cost, round(100*(equity-1), 2), round(100*dd, 2),
            round(100*(equity**(1/(b-a))-1), 4), sum(v >= .03 for v in daily),
            sum(v <= -.03 for v in daily), b-a, entries, exposed]


if __name__ == "__main__":
    prices = load(Path(sys.argv[1]))
    writer = csv.writer(sys.stdout, lineterminator="\n")
    writer.writerow("start end model phase cost_per_side net_pct max_drawdown_pct geometric_daily_pct days_up_3 days_down_3 days entries invested_days".split())
    for start, end in [("2020-05-01", "2023-12-31"), ("2024-01-01", DATES[-1])]:
        for model in ["hold", "trend", "resilience", "scaled"]:
            for fee in [.001, .003]:
                for phase in range(1 if model == "hold" else 7):
                    writer.writerow([start, end, *simulate(prices, start, end, model, fee, phase)])
