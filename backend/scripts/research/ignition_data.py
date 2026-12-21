from whale import get, ThreadPoolExecutor
import json
from pathlib import Path
H = 3600000
END = 1797800400000
COINS = "BTC ETH SOL XRP ADA DOGE LINK".split()


def collect(coin):
    symbol = coin+"-SWAP-USDT"
    for j in (0,1,2):
        file = Path(f"ign_{coin}_{j}.json")
        if file.exists():
            continue
        if j==2:
            raw=get("api/v1/futures/historyFundingRate",symbol=symbol,limit=1000)
        else:
            raw=get("quote/v1/klines",symbol=symbol,interval="1h",endTime=END-j*990*H,limit=1000)
        if not isinstance(raw,list) or not raw:
            raise ValueError(str(raw)[:80])
        file.write_text(json.dumps(raw))
        print(coin,j,len(raw),str(raw[0])[:95],flush=True)


if __name__=="__main__":
    with ThreadPoolExecutor(4) as pool:
        list(pool.map(collect,COINS))
