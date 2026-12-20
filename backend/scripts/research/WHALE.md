# Whale Radar research

Python 3.10+, standard library. Run from this directory. No API credentials, trading endpoints, or background services. Public API schema at https://api-docs.toobit.com/api/usdt-m-market-data.html

    python whale.py capture btc.jsonl --symbol BTC-SWAP-USDT --count 120
    python whale.py study btc.jsonl
    python whale_flow.py > whale_flow.csv
    python whale_flow.py --prior > whale_prior.csv
    python -m unittest test_whale test_pressure test_shadow_hunter

Use a separate JSONL per symbol. Capture appends raw public responses with request timestamps. Snapshots over 10 seconds, stale books, stale or insufficient trades and invalid inputs are excluded by study. Recent trade batches may overlap and lack IDs. Delta is signed volume within a snapshot only. It cannot identify participants or reconstruct continuous CVD. Visible depth is limited to returned levels within 10 bp of each best price.

Snapshot study requires increased open interest, 35% trade and 20% depth imbalance aligned, spread under roughly 5 bp. Enter on next sample, exit at first quote at least five minutes later using crossing quotes. Exclude settlement crossings and gaps. Fees are hypothetical per side. The initial capture only tested ingestion, with two valid snapshots and one rejected. No live performance inference.

Separate hourly experiment uses 990 complete hourly bars per symbol per interval. Signed volume = twice taker buy base volume minus total volume. When six-hour signed volume exceeds 5% of volume in magnitude and price moves against it, follow price at the next open for six hours. Skip overlapping positions within each coin. Results are unleveraged event means in basis points, pooled across coins with unequal counts. No portfolio, daily return, funding, liquidation, book, open interest or slippage simulation. Raw public history may change. The earlier window is a retrospective robustness check. No real orders.
