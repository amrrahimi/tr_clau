# Live Toobit execution update

The account can read balance with a key that cannot trade. Reading balance alone is not evidence that orders, permissions, fills, leverage or protection work. This update fixes several code-level failure paths, not a confirmed diagnosis of a particular live account without its runtime logs.

## Execution changes

- Retain the owner-selected Read/Shadow/Real modes and confirmation setting; no automatic enablement of Real mode or bypass of confirmations. The waiting list is visible in the account panel and the owner may approve or reject there instead of Telegram. Refresh order status to reload the list; confirmation expires after 60 seconds.
- Read Toobit futures positions using the native endpoint when the installed CCXT lacks unified support; accept native balance field variants. Abort entries on missing/stale balance, positions, orders, bad sizes, price drift, missing leverage confirmation, pre-existing positions/orders or expired/closed paper signals. The price-drift limit is 10% of the planned stop distance, a conservative execution guard, not a strategy-performance claim.
- Send the documented V1 market-order form (LIMIT + MARKET + IOC), contract quantity formatted at market precision, attached protective levels and a unique client order ID. Persist the ID before submission. Query the same ID on ambiguous responses; do not retry an uncertain order by sending a new order. Open status requires a terminal fill, matching exchange position and successful independent read-back of active full-position protective orders. A partial fill is tracked at actual size, not requested size.
- If protection fails, attempt a verified close; if confirmation fails, halt new entries and preserve the unresolved link for review. Read/Shadow modes do not modify linked positions; existing exchange-side stops remain in place. The explicitly requested emergency action remains available to attempt closure, and cannot report a confirmed close without checking exchange positions. Resume cannot silently discard unresolved entries.
- No API keys, live account requests, or actual orders are needed for the automated tests. No changes to the signal engine or risk defaults are included.

## Verification before deployment

1. Review the branch and CI. Build/install the updated app only after reviewing the diff. Start with Read. Check futures balance, positions, open orders and displayed capabilities, not only balance. A read-only successful test does not verify trading permission; inspect Toobit API permissions (withdrawals disabled) and any IP restriction locally; never share credentials or screenshots containing them.
2. In Shadow, compare plan amounts, direction, prices, caps and skip reasons with the paper signal. Verify confirmation list/refresh behavior in simulated conditions. Use the existing test fixtures for actual write-path tests rather than trying a real order merely as a connectivity test.
3. If an owner later elects to perform live validation, first review the existing account risk settings and any open positions. Monitor Toobit independently; do not treat an app message as the sole source of truth. If any entry is unresolved, do not resend or resume blindly; investigate its client order ID and actual exchange position/protective orders first. Toobit-specific native response compatibility and the live behavior of attached stops and position-level updates (now checked via the conditional-order endpoint) require live validation before reliance. No public exchange testnet or actual account was used for this change.

References: https://api-docs.toobit.com/api/usdt-m-account-and-trading.html (futures order, order query, positions, position trading stop). Verify API docs against the installed CCXT adapter as part of release review.

## Next engineering priorities for strategy quality

- Include measured spread/slippage, maker/taker fees and funding in chronological paper/backtest performance; funding is explicitly omitted in `paper.py` today.
- Evaluate out-of-sample, time-ordered walk-forward performance, avoid repeated tuning on the holdout, and compare expectancy after costs, drawdown and loss streaks rather than only win rate.
- Reconcile real fills and fees against paper results. Add cumulative open risk and correlated-symbol exposure limits; review owner risk settings independently of signal quality.
