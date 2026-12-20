"""Public Toobit snapshots and offline event study. No account or order API."""
import argparse
from concurrent.futures import ThreadPoolExecutor
import json
import math
import re
import sys
import time
from pathlib import Path
from urllib.parse import urlencode
from urllib.request import urlopen


def get(path, **params):
    url = "https://api.toobit.com/" + path + "?" + urlencode(params)
    with urlopen(url, timeout=8) as response:
        return json.load(response)


def number(value, positive=True):
    n = float(value)
    if not math.isfinite(n) or (positive and n <= 0):
        raise ValueError("invalid number")
    return n


def match(rows, symbol):
    result, = [r for r in rows if r["symbol"] == symbol]
    return result


def features(raw):
    symbol, now = raw["symbol"], raw["end"]
    book = raw["book"]
    trades = raw["trades"]
    if not 0 <= now-raw["start"] <= 10000 or not 10 <= len(trades) <= 60:
        raise ValueError("slow snapshot or insufficient trades")
    if not -2000 <= now-int(book["t"]) <= 15000:
        raise ValueError("stale book")
    buys = sells = 0.
    for trade in trades:
        if type(trade["ibm"]) is not bool or not -2000 <= now-int(trade["t"]) <= 60000:
            raise ValueError("invalid direction or stale trade")
        q = number(trade["q"])
        number(trade["p"])
        if trade["ibm"]:
            sells += q
        else:
            buys += q
    def levels(key):
        rows = [(number(x[0]), number(x[1])) for x in book[key]]
        if not rows or len(set(p for p,q in rows)) != len(rows):
            raise ValueError("bad book")
        return sorted(rows, reverse=key=="b")
    bids, asks = levels("b"), levels("a")
    bid, ask = bids[0][0], asks[0][0]
    if bid >= ask:
        raise ValueError("crossed book")
    b = sum(q for p,q in bids if p >= bid*.999)
    a = sum(q for p,q in asks if p <= ask*1.001)
    oi = number(match(raw["oi"]["openInterestList"], symbol)["size"])
    fund = match(raw["fund"], symbol)
    return dict(symbol=symbol, t=now, bid=bid, ask=ask, oi=oi,
                flow=(buys-sells)/(buys+sells), delta=buys-sells,
                depth=(b-a)/(b+a), funding=number(fund["rate"],False),
                settlement=int(fund["nextFundingTime"]))


def capture(symbol):
    start = time.time_ns()//1000000
    with ThreadPoolExecutor(max_workers=4) as pool:
        jobs = [pool.submit(get, path, symbol=symbol, **options) for path,options in (
            ("quote/v1/openInterest",{}), ("api/v1/futures/fundingRate",{}),
            ("quote/v1/trades",{"limit":60}), ("quote/v1/depth",{"limit":100}))]
        oi, fund, trades, book = [job.result() for job in jobs]
    return dict(start=start, end=time.time_ns()//1000000, symbol=symbol,
                oi=oi, fund=fund, trades=trades, book=book)


def direction(previous, row):
    if not 15000 <= row["t"]-previous["t"] <= 45000:
        return 0
    if row["oi"] <= previous["oi"] or row["ask"]/row["bid"] > 1.0005:
        return 0
    for side in (1,-1):
        if side*row["flow"] >= .35 and side*row["depth"] >= .20:
            return side
    return 0


def study(rows, fee=.001):
    # Signal at t, executable quote on next sample, exit five minutes later.
    returns = []
    busy_until = 0
    for i in range(1,len(rows)-2):
        row = rows[i]
        if row["t"] < busy_until:
            continue
        side = direction(rows[i-1], row)
        if not side:
            continue
        entry = rows[i+1]
        if not 15000 <= entry["t"]-row["t"] <= 45000:
            continue
        for j in range(i+2,len(rows)):
            end = rows[j]
            if end["t"]-rows[j-1]["t"] > 45000:
                break
            if end["t"]-entry["t"] < 300000:
                continue
            busy_until = end["t"]
            if end["t"] >= entry["settlement"]:
                break
            p,q = (entry["ask"],end["bid"]) if side==1 else (entry["bid"],end["ask"])
            returns.append((side*(q-p)-fee*(p+q))/p)
            break
    return dict(events=len(returns), wins=sum(v>0 for v in returns),
                mean_net_bp=10000*sum(returns)/len(returns) if returns else None)


def replay(path,symbol):
    rows = []
    rejected = 0
    with path.open() as src:
        for line in src:
            raw = json.loads(line)
            if raw["symbol"] != symbol:
                raise ValueError("mixed symbols")
            try:
                row = features(raw)
            except (ValueError, KeyError, TypeError, IndexError, OverflowError):
                rejected += 1
                continue
            if rows and row["t"] <= rows[-1]["t"]:
                raise ValueError("duplicate or unordered snapshot")
            rows.append(row)
    return dict(valid=len(rows), rejected=rejected,
                fees_per_side_bp={bp:study(rows,bp/10000) for bp in (0,10,20)})


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("mode", choices=["capture","study"])
    parser.add_argument("path",type=Path)
    parser.add_argument("--symbol",default="BTC-SWAP-USDT")
    parser.add_argument("--count",type=int,default=1)
    args = parser.parse_args()
    if not re.fullmatch("[A-Z0-9]+-SWAP-USDT",args.symbol) or args.count < 1:
        parser.error("invalid symbol or count")
    if args.mode == "study":
        print(json.dumps(replay(args.path,args.symbol)))
    else:
        saved = 0
        for i in range(args.count):
            if i:
                time.sleep(30)
            try:
                raw = capture(args.symbol)
                with args.path.open("a") as out:
                    out.write(json.dumps(raw,allow_nan=False)+"\n")
                saved += 1
                print(json.dumps(features(raw)),flush=True)
            except (OSError,ValueError,KeyError,TypeError,IndexError,OverflowError) as err:
                print(str(err),file=sys.stderr)
        if not saved:
            sys.exit(1)
