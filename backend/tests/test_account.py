"""The owner's real account (2026-11-09): read / shadow / real with safety rules, on a fake exchange."""

import asyncio
import json
import unittest

from app import account as acc
from app import connection


class FakeExchange:
    def __init__(self, fail_protect=False, free=1000.0):
        self.has = {"fetchPositions": True, "fetchOpenOrders": True, "setLeverage": True, "createOrder": True,
                    "cancelAllOrders": True}
        self.orders = []
        self.cancelled = []
        self.plan_orders = []
        self.positions = []
        self.fail_protect = fail_protect
        self.free = free
        self.leverage = None

    async def fetch_balance(self):
        return {"USDT": {"total": 1000.0, "free": self.free, "used": 0.0}}

    async def fetch_positions(self, symbols=None):
        return list(self.positions)

    async def fetch_open_orders(self):
        return []

    async def privateGetApiV1FuturesOpenOrders(self, body):
        return list(self.plan_orders) if body["type"] == "STOP_PROFIT_LOSS" else []

    async def load_markets(self):
        return {}

    def amount_to_precision(self, symbol, amount):
        return f"{float(amount):.3f}"

    def price_to_precision(self, symbol, price):
        return f"{price:.4f}"

    async def set_leverage(self, lev, symbol):
        self.leverage = lev
        return {"code": 200, "leverage": str(lev)}

    def market(self, symbol):
        return {"id": symbol.split("/")[0] + "-SWAP-USDT", "contractSize": 0.1}

    async def privatePostApiV1FuturesOrder(self, body):
        self.orders.append(("order", body))
        self.positions = [{"symbol": "SOL/USDT:USDT", "side": "long" if body["side"] == "BUY_OPEN" else "short",
                           "contracts": float(body["quantity"])}]
        return {"orderId": "1", "clientOrderId": body["newClientOrderId"], "symbol": body["symbol"],
                "side": body["side"], "status": "FILLED", "executedQty": body["quantity"]}

    async def privatePostApiV1FuturesPositionTradingStop(self, body):
        if self.fail_protect:
            raise RuntimeError("not supported")
        self.orders.append(("stops", body))
        self.plan_orders = [{"symbol": body["symbol"], "side": "SELL_CLOSE" if body["side"] == "LONG" else "BUY_CLOSE",
                             "orderType": f"STOP_{body['side']}_{kind}", "stopPrice": body[key], "origQty": "0",
                             "orderId": str(n), "status": "ORDER_NEW", "priceType": "MARKET"}
                            for n, (kind, key) in enumerate((("LOSS", "stopLoss"), ("PROFIT", "takeProfit")), 1)]
        return dict(body)

    async def privatePostApiV1FuturesFlashClose(self, body):
        self.orders.append(("close", body))
        self.positions = []
        self.plan_orders = []
        return {"code": 200}

    async def cancel_order(self, order_id, symbol):
        self.cancelled.append(order_id)

    async def cancel_all_orders(self):
        self.cancelled.append("all")

    async def close(self):
        pass


def position(**kw):
    p = {"id": 7, "symbol": "SOL/USDT:USDT", "base": "SOL", "timeframe": "15m", "side": "long", "entryPrice": 100.0,
         "stop": 98.0, "takeProfit": 104.0, "leverage": 10}
    p.update(kw)
    return p


class AccountTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        path = connection.settings_path()
        settings = connection.load_settings(path)
        settings.pop("exchangeAccount", None)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(settings), encoding="utf-8")
        acc.ExchangeAccount._links_path().unlink(missing_ok=True)
        self.ex = FakeExchange()
        self.sent = []
        self.a = acc.ExchangeAccount(factory=lambda k, s: self.ex, clock=lambda: 1_000_000.0,
                                     notify=lambda text, buttons=None: self.sent.append((text, buttons)))
        self.a.set(key="KEY1234", secret="SECRETXYZ")

    def test_secrets_never_shown_and_real_needs_agreement(self):
        shown = json.dumps(self.a.public())
        self.assertNotIn("SECRETXYZ", shown)
        self.assertNotIn("KEY1234", shown)
        self.assertTrue(self.a.public()["key"])
        with self.assertRaises(acc.AccountError):
            self.a.set(mode="real")
        with self.assertRaises(acc.AccountError):
            self.a.set(limits={"leverageCap": 50})
        self.a.set(mode="real", agree_real=True)
        self.assertEqual(self.a.public()["mode"], "real")

    async def test_real_positions_are_remembered_after_a_restart(self):
        self.a.set(mode="real", agree_real=True, confirm=False, limits={"marginPct": 100, "leverageCap": 10})
        await self.a.on_open(position())
        again = acc.ExchangeAccount(factory=lambda k, s: self.ex, clock=lambda: 1_000_000.0)   # the app restarted
        self.assertEqual(again.links[position()["id"]]["status"], "open")
        await again.on_levels(position(stop=100.5))                 # a moved stop still reaches the exchange
        self.assertEqual(self.ex.orders[-1][1]["stopLoss"], "100.5000")
        await again.on_close(position(), "target")                  # and so does the close
        self.assertEqual(self.ex.positions, [])
        self.assertEqual(acc.ExchangeAccount(factory=lambda k, s: self.ex).links, {})   # closed: forgotten

    async def test_read_only_sends_nothing(self):
        self.a.set(mode="read")
        await self.a.refresh()
        await self.a.on_open(position())
        self.assertEqual(self.ex.orders, [])
        self.assertEqual(self.a.public()["snapshot"]["total"], 1000.0)

    async def test_read_mode_does_not_modify_a_previously_linked_position(self):
        self.a.set(mode="real", agree_real=True, confirm=False, limits={"marginPct": 100})
        await self.a.on_open(position())
        self.a.set(mode="read")
        prior = list(self.ex.orders)
        await self.a.on_levels(position(stop=100.5))
        await self.a.on_close(position(), "review")
        self.assertEqual(self.ex.orders, prior)
        self.assertEqual(self.a.links[7]["status"], "open")

    async def test_shadow_plans_inside_caps(self):
        self.a.set(mode="shadow", limits={"marginPct": 1, "leverageCap": 5})
        await self.a.refresh()
        await self.a.on_open(position())
        plan = self.a.plans[-1]
        self.assertEqual(plan["status"], "shadow")
        self.assertEqual(plan["leverage"], 5)                      # capped
        self.assertAlmostEqual(plan["margin"], 10.0)                # 1% of 1000 / 2 = 5 units = $500 / 5x -> capped at 1% = $10
        self.assertEqual(self.ex.orders, [])

    async def test_real_opens_with_exchange_side_stop_and_target(self):
        self.a.set(mode="real", agree_real=True, confirm=False, limits={"marginPct": 100, "leverageCap": 10})
        await self.a.on_open(position())
        (k1, entry), (k2, stops) = self.ex.orders[:2]
        self.assertEqual((k1, entry["side"], entry["priceType"], entry["symbol"]), ("order", "BUY_OPEN", "MARKET", "SOL-SWAP-USDT"))
        self.assertEqual(entry["quantity"], "50")                 # $10 risk / $2 = 5 SOL = 50 contracts of 0.1
        self.assertEqual((k2, stops["side"], stops["stopLoss"], stops["takeProfit"]), ("stops", "LONG", "98.0000", "104.0000"))
        self.assertEqual(self.a.plans[-1]["status"], "open")
        # stop moved by the paper bot -> moved on the exchange
        await self.a.on_levels(position(stop=100.5))
        self.assertEqual(self.ex.orders[-1][1]["stopLoss"], "100.5000")
        # paper closed -> real closed
        await self.a.on_close(position(), "review")
        self.assertEqual(self.ex.orders[-1], ("close", {"symbol": "SOL-SWAP-USDT", "side": "LONG"}))
        self.assertEqual(self.ex.positions, [])

    async def test_no_protection_closes_at_once_and_stops(self):
        self.ex.fail_protect = True
        self.a.set(mode="real", agree_real=True, confirm=False, limits={"marginPct": 100, "leverageCap": 10})
        await self.a.on_open(position())
        self.assertEqual(self.ex.orders[-1][0], "close")             # closed at once
        self.assertEqual(self.a.halted, "protection failed")
        await self.a.on_open(position(id=8))
        self.assertTrue(self.a.plans[-1]["status"].startswith("skip: stopped"))

    async def test_protection_echo_without_live_stops_is_not_reported_open(self):
        async def fake_echo(body):
            self.ex.orders.append(("stops", body))
            return dict(body)
        self.ex.privatePostApiV1FuturesPositionTradingStop = fake_echo
        self.a.set(mode="real", agree_real=True, confirm=False)
        from unittest.mock import patch
        with patch.object(acc, "ENTRY_POLL_SECONDS", 0):
            await self.a.on_open(position())
        self.assertIn("active TP/SL orders not independently confirmed", self.a.plans[-1]["status"])
        self.assertEqual(self.ex.positions, [])
        self.assertEqual(self.a.halted, "protection failed")

    async def test_existing_conditional_order_blocks_entry(self):
        self.ex.plan_orders = [{"orderId": "old", "symbol": "SOL-SWAP-USDT"}]
        self.a.set(mode="real", agree_real=True, confirm=False)
        await self.a.on_open(position())
        self.assertIn("existing conditional exchange order", self.a.plans[-1]["status"])
        self.assertEqual(self.ex.orders, [])

    async def test_confirmation_on_telegram(self):
        self.a.set(mode="real", agree_real=True, confirm=True, limits={"marginPct": 100})
        await self.a.on_open(position())
        self.assertEqual(self.ex.orders, [])
        self.assertEqual(self.sent[-1][1], [("باز کن", "rok:7"), ("نه", "rno:7")])
        self.assertEqual(await self.a.answer(7, False, True), "باز نشد.")
        await self.a.on_open(position())
        self.assertEqual(await self.a.answer(7, True, True), "باز شد.")
        self.assertEqual([o[0] for o in self.ex.orders], ["order", "stops"])

    async def test_daily_loss_and_panic(self):
        self.a.set(mode="real", agree_real=True, confirm=False, limits={"dailyLossPct": 0.5})   # 0.5% of $1000 = $5
        await self.a.refresh()
        self.ex.positions = [{"symbol": "X/USDT:USDT", "side": "long", "contracts": 2, "unrealizedPnl": -6}]
        await self.a.refresh()
        self.assertTrue(self.a.halted.startswith("daily"))
        message = await self.a.panic()
        self.assertIn("1 پوزیشن", message)
        self.assertIn("all", self.ex.cancelled)
        self.assertEqual(self.a.public()["mode"], "read")

    async def test_not_enough_margin_skips(self):
        self.ex.free = 1.0
        self.a.set(mode="real", agree_real=True, confirm=False, limits={"marginPct": 5})
        await self.a.on_open(position())
        self.assertEqual(self.a.plans[-1]["status"], "skip: not enough free margin")
        self.assertEqual(self.ex.orders, [])


    async def test_native_position_read_when_ccxt_has_no_fetch_positions(self):
        self.ex.has["fetchPositions"] = False
        self.ex.markets = {"SOL/USDT:USDT": {"id": "SOL-SWAP-USDT", "symbol": "SOL/USDT:USDT",
                                             "swap": True, "settle": "USDT"}}

        async def native(params):
            return [{"symbol": "SOL-SWAP-USDT", "side": "SHORT", "position": "3",
                     "avgPrice": "100", "unrealizedPnL": "-2", "flp": "120"}]

        self.ex.privateGetApiV1FuturesPositions = native
        await self.a.refresh()
        self.assertEqual(self.a.snapshot["positions"][0]["contracts"], 3)
        self.assertEqual(self.a.snapshot["positions"][0]["side"], "short")
        self.assertEqual(self.a.equity(), 998)

    async def test_native_leverage_fallback_and_integer_quantity(self):
        self.ex.has["setLeverage"] = False

        async def leverage(body):
            self.assertEqual(body["symbol"], "SOL-SWAP-USDT")
            return {"code": 200, "leverage": str(body["leverage"])}

        self.ex.privatePostApiV1FuturesLeverage = leverage
        self.a.set(mode="real", agree_real=True, confirm=False)
        await self.a.on_open(position())
        self.assertEqual(self.a.plans[-1]["status"], "open")
        order = self.ex.orders[0][1]
        self.assertEqual(order["quantity"], "50")
        self.assertEqual(order["timeInForce"], "IOC")
        self.assertEqual(order["stopLoss"], "98.0000")
        self.assertEqual(order["takeProfit"], "104.0000")

    async def test_pending_order_then_partial_fill_before_stops(self):
        body_saved = {}

        async def place(body):
            body_saved.update(body)
            self.ex.orders.append(("order", body))
            return {"orderId": "7", "status": "NEW"}

        async def query(params):
            self.assertEqual(params["origClientOrderId"], body_saved["newClientOrderId"])
            self.assertFalse(any(k == "stops" for k, _ in self.ex.orders))
            self.ex.positions = [{"symbol": "SOL/USDT:USDT", "side": "long", "contracts": 12}]
            return {"orderId": "7", "clientOrderId": body_saved["newClientOrderId"], "symbol": body_saved["symbol"],
                    "side": body_saved["side"], "status": "CANCELED", "executedQty": "12"}

        self.ex.privatePostApiV1FuturesOrder = place
        self.ex.privateGetApiV1FuturesOrder = query
        self.a.set(mode="real", agree_real=True, confirm=False)
        await self.a.on_open(position())
        self.assertEqual(self.a.plans[-1]["status"], "open")
        self.assertEqual(self.a.links[7]["amount"], 12)
        self.assertEqual([k for k, _ in self.ex.orders], ["order", "stops"])

    async def test_no_fill_does_not_set_stops(self):
        async def place(body):
            self.ex.orders.append(("order", body))
            return {"orderId": "7", "clientOrderId": body["newClientOrderId"], "symbol": body["symbol"],
                    "side": body["side"], "status": "CANCELED", "executedQty": "0"}

        self.ex.privatePostApiV1FuturesOrder = place
        self.a.set(mode="real", agree_real=True, confirm=False)
        await self.a.on_open(position())
        self.assertIn("without fill", self.a.plans[-1]["status"])
        self.assertEqual([k for k, _ in self.ex.orders], ["order"])
        self.assertEqual(self.a.links[7]["status"], "closed")

    async def test_timeout_keeps_intent_and_never_resubmits(self):
        async def place(body):
            self.ex.orders.append(("order", body))
            raise TimeoutError("no response")

        self.ex.privatePostApiV1FuturesOrder = place
        self.a.set(mode="real", agree_real=True, confirm=False)
        await self.a.on_open(position())
        self.assertEqual(self.a.links[7]["status"], "pending")
        self.assertIn("uncertain", self.a.plans[-1]["status"])
        again = acc.ExchangeAccount(factory=lambda k, s: self.ex)
        self.assertEqual(again.links[7]["status"], "pending")
        again.resume()
        self.assertTrue(again.halted)
        await again.on_open(position(id=9))
        self.assertEqual(len(self.ex.orders), 1)

    async def test_lost_entry_response_recovered_using_original_id(self):
        submitted = {}

        async def submit(body):
            submitted.update(body)
            self.ex.orders.append(("order", body))
            raise TimeoutError("response lost")

        async def query(params):
            self.assertEqual(params["origClientOrderId"], submitted["newClientOrderId"])
            self.ex.positions = [{"symbol": "SOL/USDT:USDT", "side": "long", "contracts": 50}]
            return {"orderId": "7", "clientOrderId": submitted["newClientOrderId"], "symbol": submitted["symbol"],
                    "side": submitted["side"], "status": "FILLED", "executedQty": "50"}

        self.ex.privatePostApiV1FuturesOrder = submit
        self.ex.privateGetApiV1FuturesOrder = query
        self.a.set(mode="real", agree_real=True, confirm=False)
        await self.a.on_open(position())
        self.assertEqual(self.a.plans[-1]["status"], "open")
        self.assertEqual([kind for kind, body in self.ex.orders], ["order", "stops"])

    async def test_invalid_leverage_stops_before_order(self):
        async def leverage(lev, symbol):
            return {"code": 200, "leverage": "20"}

        self.ex.set_leverage = leverage
        self.a.set(mode="real", agree_real=True, confirm=False)
        await self.a.on_open(position())
        self.assertIn("leverage not confirmed", self.a.plans[-1]["status"])
        self.assertEqual(self.ex.orders, [])

    async def test_failed_protection_and_failed_close_not_reported_closed(self):
        self.ex.fail_protect = True

        async def close(body):
            return {"code": -1, "msg": "failed"}

        self.ex.privatePostApiV1FuturesFlashClose = close
        self.a.set(mode="real", agree_real=True, confirm=False)
        await self.a.on_open(position())
        self.assertIn("close unconfirmed", self.a.plans[-1]["status"])
        self.assertEqual(self.a.links[7]["status"], "pending")
        self.assertTrue(self.ex.positions)

    async def test_existing_position_is_not_merged(self):
        self.ex.positions = [{"symbol": "SOL/USDT:USDT", "side": "short", "contracts": 3}]
        self.a.set(mode="real", agree_real=True, confirm=False)
        await self.a.on_open(position())
        self.assertIn("existing exchange position", self.a.plans[-1]["status"])
        self.assertEqual(self.ex.orders, [])

    async def test_concurrent_signals_for_same_position_submit_once(self):
        self.a.set(mode="real", agree_real=True, confirm=False)
        await asyncio.gather(self.a.on_open(position()), self.a.on_open(position()))
        self.assertEqual(sum(kind == "order" for kind, body in self.ex.orders), 1)

    async def test_paper_closed_before_confirmation(self):
        self.a.set(mode="real", agree_real=True, confirm=True)
        await self.a.on_open(position())
        self.a.paper_open = lambda pid: False
        await self.a.answer(7, True, True)
        self.assertEqual(self.ex.orders, [])
        self.assertIn("paper position already closed", self.a.plans[-1]["status"])

    async def test_confirmation_expired_even_when_no_refresh(self):
        self.a.set(mode="real", agree_real=True, confirm=True)
        await self.a.on_open(position())
        self.a.now = lambda: 1_000_061.0
        await self.a.answer(7, True, True)
        self.assertEqual(self.ex.orders, [])
        self.assertEqual(self.a.plans[-1]["status"], "skip: no answer")

    async def test_fresh_balance_required_in_locked_entry(self):
        self.a.set(mode="real", agree_real=True, confirm=True)
        await self.a.on_open(position())

        async def balance():
            raise TimeoutError("read failed")

        self.ex.fetch_balance = balance
        await self.a.answer(7, True, True)
        self.assertEqual(self.ex.orders, [])
        self.assertIn("read failed", self.a.plans[-1]["status"])

    async def test_legacy_balance_coin_field(self):
        async def balance():
            return {"info": [{"coin": "USDT", "balance": "42", "availableBalance": "40",
                               "positionMargin": "2"}]}

        self.ex.fetch_balance = balance
        await self.a.refresh()
        self.assertEqual(self.a.snapshot["total"], 42)
        self.assertEqual(self.a.snapshot["free"], 40)

class FollowsBalanceTest(unittest.IsolatedAsyncioTestCase):
    """Owner 2026-11-21: the caps are shares of the balance and the risk is the paper bot's."""

    def setUp(self):
        path = connection.settings_path()
        settings = connection.load_settings(path)
        settings.pop("exchangeAccount", None)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(settings), encoding="utf-8")
        acc.ExchangeAccount._links_path().unlink(missing_ok=True)
        self.ex = FakeExchange()
        self.a = acc.ExchangeAccount(factory=lambda k, s: self.ex, clock=lambda: 1_000_000.0, risk=lambda: 0.006)
        self.a.set(key="K", secret="S")

    async def test_defaults_follow_the_balance(self):
        self.a.set(mode="shadow")
        await self.a.refresh()
        shown = self.a.public()
        self.assertEqual((shown["marginPct"], shown["leverageCap"], shown["dailyLossPct"]), (20.0, 10, 5.0))
        self.assertAlmostEqual(shown["maxMarginUsd"], 200.0)       # 20% of $1000
        self.assertAlmostEqual(shown["dailyLossUsd"], 50.0)        # 5% of the day's $1000
        self.assertAlmostEqual(shown["riskPct"], 0.6)
        await self.a.on_open(position())
        plan = self.a.plans[-1]
        self.assertAlmostEqual(plan["risk"], 6.0)                  # 0.6% of $1000, like the paper bot
        self.assertAlmostEqual(plan["amount"], 3.0)                # $6 / $2 stop distance


if __name__ == "__main__":
    unittest.main()
