# Daily spot experiment

Standalone research only. No account access or orders. Run with Python 3.10+ from this directory.

Download the eight CSVs named btc, eth, ltc, xrp, bch, ada, doge, link (lowercase, .csv) from [Coin Metrics](https://github.com/coinmetrics/data/tree/f1a36afb962731c387bb03982758ab0103063da5/csv) into a separate directory. The script accepts the original CSVs or two-column date,PriceUSD extracts without headers. The recorded run used extracts from that commit. Missing values are errors.

    python test_resilience.py
    python resilience.py /path/to/csv > reproduction.csv

Use 2020-01-01 onward for warmup. Reset wealth at the start of each evaluation. The first interval begins May 1, 2020. The second runs January 1, 2024 through May 23, 2026. Each weekly review uses information through yesterday and executes at today's daily reference price. Phase 0 trades first on the start date, phases 1–6 delay the first review by that many days. These are overlapping sensitivity checks. Hold buys BTC once. All strategies liquidate at the end. Charge 10 or 30 basis points on each side on traded amounts. Idle cash earns zero. Daily changes include initial costs in the first interval. Drawdowns use daily marks.

- Trend holds BTC above its 100-day average and cash otherwise.
- Resilience requires the BTC trend and five of eight assets higher than five days ago. Among assets with positive 20-day changes, rank by median excess return on BTC down days over 30 days divided by own daily volatility. Require five down days and positive median excess. Allocate up to two half-weight slots. Phase 0 gained 2576.65% in the early interval and lost 20.34% in the later interval at 10 bp. Reject as unstable.
- Scaled applies the BTC trend with a 20% annualized volatility target based on 30 daily returns, capped at 100% allocation. Added after inspecting the first results, so this is exploratory. Later median across seven start offsets at 10 bp was +31.21% cumulative and 18.33% median maximum drawdown. Holding BTC returned +73.59% with 49.13% drawdown. No evidence of dependable 3% daily gains.

Daily reference prices are proxies. No intraday execution, order book, funding, liquidation or Toobit futures modeling. Fixed surviving universe, small trade counts, date sensitivity and research selection bias limit inference. Validate on unseen exchange data with actual fees and fills before considering deployment.
