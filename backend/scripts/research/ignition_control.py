"""Descriptive matched-count control, conditional on realized filtered counts."""
import random
from statistics import median, quantiles
from ignition import COINS, load, signal, sleeve


def control(data,n=2000):
    rng = random.Random(20261221)
    pool = {}
    target = {}
    for k in COINS[1:]:
        def candidates(flow):
            return {i:s for i in range(60,1980) if (s:=signal(data[k],data["BTC"],i,flow))}
        pool[k] = candidates(False)
        target[k] = candidates(True)

    def simulate(k,orders):
        # Sparse replay. No entry may overlap an existing trade.
        value = 1.
        available = 60
        for i in sorted(orders):
            if i<available:
                return None
            end = min(i+24,1980)
            bars = data[k]
            empty = dict.fromkeys(range(i,end))
            empty[i] = orders[i]
            curve,_,_ = sleeve(bars,empty,i,end,.001,.0005,True)
            value *= curve[-1]
            available = end
        return value

    def exact(k,orders):
        s=dict.fromkeys(range(60,1980))
        s.update(orders)
        curve,count,_=sleeve(data[k],s,60,1980,.001,.0005,True)
        return curve[-1],count

    actual={k:exact(k,target[k]) for k in pool}
    def draw(k):
        count=actual[k][1]
        if not count:
            return 1.
        for _ in range(1000):
            sample=dict(rng.sample(list(pool[k].items()),count))
            value=simulate(k,sample)
            if value is not None:
                return value
            value,filled=exact(k,sample)
            if filled==count:
                return value
        raise RuntimeError("no valid subset")
    observed=100*(sum(x[0] for x in actual.values())/len(pool)-1)
    results=[100*(sum(draw(k) for k in pool)/len(pool)-1) for _ in range(n)]
    cuts=quantiles(results,n=100)
    print("trades_by_coin", {k:x[1] for k,x in actual.items()})
    print("n observed_pct median_pct p05_pct p95_pct fraction_at_least_observed")
    print(n,observed,median(results),cuts[4],cuts[94],sum(x>=observed for x in results)/n)


if __name__=="__main__":
    control({k:load(k) for k in COINS})
