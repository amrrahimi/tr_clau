# Relative value experiment

Python 3.10+ and NumPy. From backend/scripts/research use the hourly files in GUARDIAN.md plus the cached public files described in IGNITION.md. Run python pairs_lab.py DATA and python -m unittest test_pairs_lab. Historical years skip the first 20 days. other2025 uses BTC with six alternative assets in the same year. Toobit evaluation covers 60 days ending 2026-12-20 21:00 UTC. No live integration.

Each ten-day block uses only the prior 480 hourly closes. Require hourly log return correlation >=0.6, log ratio standard deviation >=0.005, at least eight mean crossings and a difference between half-window means of at most one standard deviation. Rank by correlation divided by one plus normalized drift. This heuristic does not establish cointegration. Select up to two disjoint pairs, half capital per slot, unused slots in cash. Rebalance between slots only at block boundaries.

Enter at next open for absolute log ratio z-score in [2,3.5). Equal dollar long/short at entry. Exit on return within 0.25 standard deviations or crossing through the mean, adverse deviation to 3.5, 48 hours or block end. Reverse flips only leg signs and keeps identical timing. It was added after examining initial results. Charge assumed fee plus slippage on both legs at entry and exit. Apply historical settlement rates to carried Toobit legs at hourly open proxy. Archive shorts synthetic, no funding. No intrabar stops, borrowing, margin, asynchronous fills or liquidity constraints. Hourly marked drawdowns and whole-basket 24-hour returns. Tests reuse historical windows, not prospective evidence.

Both directions lost after 10 bp fees and 5 bp slippage per fill across all five samples. No 3% basket day at these costs. Reject for live use.
