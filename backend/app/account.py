"""The owner's real Toobit account (owner 2026-11-09), in stages he chooses:

- off:    nothing.
- read:   reads balance, positions and orders; never sends anything.
- shadow: as read, and for every position the paper bot opens it works out the real order it would send
          (size from the real balance, leverage, stop, target) and only records it.
- real:   sends those orders. Safety rules:
          * the stop-loss and take-profit sit on the exchange itself (so a sleeping computer is still protected);
            if they cannot be placed, the position is closed at once;
          * the owner's caps: margin per trade, leverage, loss per day (reached -> no new real trades);
          * optional confirmation in the app or on Telegram before each trade (no answer in CONFIRM_SECONDS -> not opened);
          * an emergency button (app, Telegram /closeall) closes every real position and stops real trading.
          Real positions follow the paper ones: a moved stop is moved on the exchange too, and a paper
          position closed for any reason closes the real one.

The API key and secret stay on this computer (settings.json, "exchangeAccount"); they are never shown on the
screen, written to the repository, or sent to the AI. The key should have withdrawals switched OFF.
"""

from __future__ import annotations

import asyncio
import json
import logging
import math
import time
import uuid
from decimal import Decimal
from typing import Any, Awaitable, Callable, Optional

from . import config, connection

log = logging.getLogger("trading_bot")

MODES = ("off", "read", "shadow", "real")
REFRESH_SECONDS = 15.0
CONFIRM_SECONDS = 60.0
RISK = 0.01                  # of the real balance per trade when no paper bot tells (tests)
KEEP_PLANS = 50
ENTRY_POLLS = 6
ENTRY_POLL_SECONDS = 1.0
TERMINAL = {'FILLED', 'CANCELED', 'REJECTED', 'EXPIRED'}
# Owner 2026-11-21: the safety caps follow the balance (they were fixed dollars: $10 margin, $5 a day, 5x).
# marginPct: one trade's margin at most this % of the balance; dailyLossPct: % of the day's starting balance;
# leverageCap: only a brake (the bot's own sizing rarely needs more than 1x). Each trade risks what the paper
# bot risks (risk_per_trade: 6% over the open places with the proven set), so the two can be compared.
DEFAULTS = {"mode": "off", "marginPct": 20.0, "leverageCap": 10, "dailyLossPct": 5.0, "confirm": True}
LIMITS = {"marginPct": (1.0, 100.0), "leverageCap": (1, 20), "dailyLossPct": (0.5, 50.0)}

Factory = Callable[[str, str], Any]   # (api key, secret) -> ccxt async exchange


def default_factory(key: str, secret: str):
    import ccxt.async_support as ccxt_async
    exchange = getattr(ccxt_async, config.EXCHANGE_ID)({
        "apiKey": key, "secret": secret, "enableRateLimit": True, "timeout": config.EXCHANGE_TIMEOUT_MS,
        "options": {"defaultType": config.MARKET_TYPES["futures"]},
    })
    proxy, _ = connection.current()
    if proxy:
        if proxy.startswith("socks"):
            exchange.socks_proxy = proxy
        else:
            exchange.http_proxy = proxy
    return exchange


def load() -> dict:
    x = connection.load_settings().get("exchangeAccount") or {}
    out = {**DEFAULTS, **{k: x[k] for k in DEFAULTS if k in x}}
    out["apiKey"] = x.get("apiKey") or ""
    out["secret"] = x.get("secret") or ""
    return out


def save(**changes) -> dict:
    path = connection.settings_path()
    settings = connection.load_settings(path)
    current = settings.get("exchangeAccount") or {}
    current.update(changes)
    settings["exchangeAccount"] = current
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(settings), encoding="utf-8")
    return load()


class AccountError(Exception):
    pass


def _num(x) -> Optional[float]:
    try:
        v = float(x) if x is not None else None
        return v if v is not None and math.isfinite(v) else None
    except (TypeError, ValueError):
        return None


class ExchangeAccount:
    def __init__(self, factory: Factory = default_factory, clock: Callable[[], float] = time.time,
                 notify: Optional[Callable[..., None]] = None, risk: Optional[Callable[[], float]] = None,
                 paper_open: Optional[Callable[[int], bool]] = None):
        self.factory = factory
        self.paper_open = paper_open or (lambda pid: True)
        self.risk = risk or (lambda: RISK)    # share of the balance lost at the stop (the paper bot's rule)
        self.now = clock
        self.notify = notify or (lambda *a, **k: None)
        self._exchange = None
        self._key = None
        self.snapshot: dict = {}
        self.error: Optional[str] = None
        self.refreshed: Optional[float] = None
        self.capabilities: dict = {}
        self.plans: list[dict] = []          # shadow / real order plans, newest last
        self.links: dict[int, dict] = {}     # paper position id -> real position record
        self.waiting: dict[int, dict] = {}   # paper position id -> plan waiting for the owner's Telegram answer
        self.halted: Optional[str] = None    # why real trading stopped (daily loss, emergency, protection failed)
        self.day: Optional[int] = None
        self.day_start: Optional[float] = None
        self.lock = asyncio.Lock()
        self._load_links()

    # Real positions the bot opened are remembered in a file (2026-11-11): before, closing the app forgot them,
    # so a paper close or a moved stop after a restart never reached the exchange (the position then lived
    # on with only its first stop and target).
    @staticmethod
    def _links_path():
        return connection.settings_path().with_name("real-links.json")

    def _load_links(self) -> None:
        try:
            data = json.loads(self._links_path().read_text(encoding="utf-8"))
            self.links = {int(k): v for k, v in data.items() if isinstance(v, dict) and v.get("status") in ("open", "pending")}
            if any(v["status"] == "pending" for v in self.links.values()):
                self.halted = "unresolved entry; check exchange"
        except FileNotFoundError:
            self.links = {}
        except (OSError, ValueError, AttributeError):
            self.halted = "cannot read real position links"

    def _save_links(self, required: bool = False) -> None:
        try:
            path = self._links_path()
            path.parent.mkdir(parents=True, exist_ok=True)
            temporary = path.with_suffix(".tmp")
            temporary.write_text(json.dumps({str(k): v for k, v in self.links.items()
                                             if v.get("status") in ("open", "pending")}), encoding="utf-8")
            temporary.replace(path)
        except OSError:
            log.warning("could not save the real position links", exc_info=True)
            self.halted = "cannot save real position links"
            if required:
                raise AccountError(self.halted) from None

    # ------------------------------------------------------------ settings

    def settings(self) -> dict:
        return load()

    def set(self, key: Optional[str] = None, secret: Optional[str] = None, mode: Optional[str] = None,
            limits: Optional[dict] = None, confirm: Optional[bool] = None, agree_real: bool = False) -> None:
        changes: dict = {}
        if key is not None or secret is not None:
            key, secret = (key or "").strip(), (secret or "").strip()
            if len(key) > 300 or len(secret) > 300:
                raise AccountError("bad key")
            if self.lock.locked() or any(v["status"] in ("open", "pending") for v in self.links.values()):
                raise AccountError("resolve real positions before changing credentials")
            changes.update(apiKey=key, secret=secret)
            self.waiting.clear()
            self._drop_exchange()
            self.snapshot, self.error, self.capabilities = {}, None, {}
            self.refreshed = None
        if mode is not None:
            if mode not in MODES:
                raise AccountError("bad mode")
            if mode == "real" and not agree_real:
                raise AccountError("agree_real")
            changes["mode"] = mode
            if mode != "real":
                self._clear_waiting("skip: real mode disabled")
        for name, value in (limits or {}).items():
            if name in LIMITS and value is not None:
                low, high = LIMITS[name]
                value = float(value)
                if not low <= value <= high:
                    raise AccountError(f"bad {name}")
                changes[name] = int(value) if name == "leverageCap" else value
        if confirm is not None:
            changes["confirm"] = bool(confirm)
        if changes:
            save(**changes)

    def public(self) -> dict:
        self._expire_waiting()
        s = load()
        key = s["apiKey"]
        equity = self.equity()
        base = self.day_start if self.day_start is not None else equity
        return {"mode": s["mode"], "key": bool(key and s["secret"]), "keyHint": f"…{key[-4:]}" if key else "",
                "marginPct": s["marginPct"], "leverageCap": s["leverageCap"], "dailyLossPct": s["dailyLossPct"],
                "riskPct": self.risk() * 100,
                "maxMarginUsd": equity * s["marginPct"] / 100 if equity is not None else None,
                "dailyLossUsd": base * s["dailyLossPct"] / 100 if base is not None else None,
                "confirm": s["confirm"], "snapshot": self.snapshot, "error": self.error, "refreshed": self.refreshed,
                "capabilities": self.capabilities,
                "plans": [p for p in self.waiting.values() if p not in self.plans[-20:]] + self.plans[-20:],
                "halted": self.halted,
                "waiting": len(self.waiting), "dayStart": self.day_start,
                "linked": [{"paperId": k, **{x: v.get(x) for x in ("symbol", "side", "amount", "status", "clientOrderId")}}
                           for k, v in self.links.items()]}

    # ------------------------------------------------------------ talking to the exchange

    def _drop_exchange(self) -> None:
        ex, self._exchange, self._key = self._exchange, None, None
        if ex is not None:
            try:
                asyncio.get_running_loop().create_task(ex.close())
            except RuntimeError:
                pass

    def _client(self):
        s = load()
        if not (s["apiKey"] and s["secret"]):
            raise AccountError("no key")
        if self._exchange is None or self._key != s["apiKey"]:
            self._drop_exchange()
            self._exchange = self.factory(s["apiKey"], s["secret"])
            self._key = s["apiKey"]
        return self._exchange

    @staticmethod
    def _checked(answer, operation: str) -> dict:
        if not isinstance(answer, dict):
            raise AccountError(f"{operation}: invalid response")
        if answer.get("code") not in (None, 0, 200, "0", "200"):
            raise AccountError(f"{operation}: {answer.get('code')} {answer.get('msg', '')}")
        return answer

    @staticmethod
    async def _positions(ex, symbol: Optional[str] = None) -> list:
        """Use Toobit's native endpoint even on older CCXT without fetchPositions."""
        native = getattr(ex, "privateGetApiV1FuturesPositions", None)
        if callable(native):
            await ex.load_markets()
            rows = await native({"symbol": ex.market(symbol)["id"]} if symbol else {})
            if not isinstance(rows, list):
                raise AccountError("positions: unexpected Toobit response")
            markets = {m["id"]: m["symbol"] for m in ex.markets.values()
                       if m.get("swap") and m.get("settle") == "USDT"}
            result = []
            for row in rows:
                qty = _num(row.get("position"))
                if qty is None or qty < 0:
                    raise AccountError("positions: invalid contract quantity")
                if qty == 0:
                    continue
                side = str(row.get("side", "")).lower()
                unified = markets.get(row.get("symbol"))
                if not unified or side not in ("long", "short"):
                    raise AccountError("positions: unrecognized open position")
                result.append({"symbol": unified, "side": side, "contracts": qty,
                               "entryPrice": row.get("avgPrice"), "markPrice": row.get("markPrice"),
                               "unrealizedPnl": row.get("unrealizedPnL", row.get("unrealizedPnl")),
                               "leverage": row.get("leverage"), "liquidationPrice": row.get("flp"),
                               "notional": row.get("positionValue")})
            return result
        if ex.has.get("fetchPositions"):
            rows = await ex.fetch_positions([symbol]) if symbol else await ex.fetch_positions()
            if isinstance(rows, list):
                return rows
        raise AccountError("positions: unsupported or invalid response")

    @staticmethod
    def _error_text(error) -> str:
        # Never publish API secrets or signed URLs in plans, UI, or logs.
        message = str(error)
        for key in ("apiKey", "secret"):
            value = load().get(key)
            if value:
                message = message.replace(value, "[redacted]")
        import re
        message = re.sub(r"(?i)(signature=)[^&\s]+", r"\1[redacted]", message)
        return f"{type(error).__name__}: {message[:200]}"

    async def refresh(self) -> dict:
        """Balance, open positions and open orders (read only)."""
        ex = self._client()
        try:
            balance = await ex.fetch_balance()
            positions = await self._positions(ex)
            orders = await ex.fetch_open_orders() if ex.has.get("fetchOpenOrders") else None
            if orders is None:
                raise AccountError("open orders are not available")
        except Exception as error:
            self.refreshed = None
            self.error = self._error_text(error)
            raise AccountError(self.error) from None
        usdt = balance.get("USDT") or {}
        # Toobit has returned both asset and coin as the currency field across API versions.
        if _num(usdt.get("total")) is None or _num(usdt.get("free")) is None:
            rows = balance.get("info")
            if isinstance(rows, list):
                row = next((x for x in rows if (x.get("coin") or x.get("asset")) == "USDT"), {})
                usdt = {"total": row.get("balance"), "free": row.get("availableBalance"),
                        "used": (_num(row.get("positionMargin")) or 0) + (_num(row.get("orderMargin")) or 0)}
        if _num(usdt.get("total")) is None or _num(usdt.get("free")) is None:
            self.refreshed = None
            self.error = "USDT futures balance or free margin unavailable"
            raise AccountError(self.error)
        self.snapshot = {
            "total": _num(usdt.get("total")), "free": _num(usdt.get("free")), "used": _num(usdt.get("used")),
            "positions": [{"symbol": p.get("symbol"), "side": p.get("side"), "contracts": _num(p.get("contracts")),
                           "entryPrice": _num(p.get("entryPrice")), "markPrice": _num(p.get("markPrice")),
                           "pnl": _num(p.get("unrealizedPnl")), "leverage": _num(p.get("leverage")),
                           "liquidation": _num(p.get("liquidationPrice")), "notional": _num(p.get("notional"))}
                          for p in positions if _num(p.get("contracts"))],
            "orders": [{"symbol": o.get("symbol"), "side": o.get("side"), "type": o.get("type"),
                        "amount": _num(o.get("amount")), "price": _num(o.get("price")),
                        "trigger": _num(o.get("triggerPrice") or o.get("stopPrice"))} for o in orders],
        }
        self.error = None
        self.refreshed = self.now()
        self._daily_check()
        return self.snapshot

    def equity(self) -> Optional[float]:
        s = self.snapshot
        if s.get("total") is None:
            return None
        return s["total"] + sum(p.get("pnl") or 0.0 for p in s.get("positions", []))

    def _daily_check(self) -> None:
        equity = self.equity()
        if equity is None:
            return
        day = int(self.now() // 86400)
        if day != self.day:
            self.day, self.day_start = day, equity
            if self.halted and self.halted.startswith("daily"):
                self.halted = None   # a new day
        pct = load()["dailyLossPct"]
        limit = (self.day_start or 0.0) * pct / 100
        if self.day_start is not None and limit > 0 and equity <= self.day_start - limit and not self.halted:
            self.halted = f"daily loss {self.day_start - equity:.2f}$"
            self.notify(f"🛑 حساب واقعی: ضرر امروز به سقف {pct:g}٪ ({limit:.2f}$) رسید؛ ربات واقعی تا فردا "
                        "معامله‌ی تازه باز نمی‌کند.")

    async def test(self) -> dict:
        """Owner's "test": one read, and what this exchange lets the bot do."""
        ex = self._client()
        await self.refresh()
        self.capabilities = {k: bool(ex.has.get(k)) for k in (
            "fetchBalance", "fetchPositions", "fetchOpenOrders", "createOrder", "setLeverage",
            "createOrderWithTakeProfitAndStopLoss", "createStopLossOrder", "createTakeProfitOrder",
            "cancelOrder", "cancelAllOrders")}
        self.capabilities["fetchPositions"] = bool(ex.has.get("fetchPositions") or
                                                  callable(getattr(ex, "privateGetApiV1FuturesPositions", None)))
        await self.reconcile_pending()
        return self.public()

    async def forever(self) -> None:
        while True:
            self._expire_waiting()
            try:
                s = load()
                if s["mode"] != "off" and s["apiKey"] and s["secret"]:
                    await self.refresh()
            except asyncio.CancelledError:
                raise
            except AccountError:
                pass
            except Exception:
                log.warning("real account round failed", exc_info=True)
            await asyncio.sleep(REFRESH_SECONDS)

    # ------------------------------------------------------------ following the paper bot

    def plan(self, p: dict, price: Optional[float] = None) -> dict:
        """The real order for a paper position: the paper bot's risk share of the real balance, inside the caps."""
        s = load()
        price = price or p["entryPrice"]
        plan = {"time": self.now(), "paperId": p["id"], "symbol": p["symbol"], "base": p.get("base"),
                "side": p["side"], "price": price, "stop": p["stop"], "target": p["takeProfit"], "status": None}
        equity = self.equity()
        long_ = p["side"] == "long"
        distance = (price - p["stop"]) if long_ else (p["stop"] - price)
        if equity is None or equity <= 0:
            return {**plan, "status": "skip: no balance read"}
        if distance <= 0 or ((p["takeProfit"] - price) if long_ else (price - p["takeProfit"])) <= 0:
            return {**plan, "status": "skip: price already past the stop or target"}
        amount = equity * self.risk() / distance
        leverage = max(1, min(int(p.get("leverage") or 1), int(s["leverageCap"])))
        margin = amount * price / leverage
        cap = equity * s["marginPct"] / 100
        if margin > cap:
            amount *= cap / margin
            margin = cap
        free = self.snapshot.get("free")
        if free is not None and margin > free:
            return {**plan, "status": "skip: not enough free margin", "margin": margin}
        return {**plan, "amount": amount, "leverage": leverage, "margin": margin,
                "risk": amount * distance, "status": "planned"}

    def _remember(self, plan: dict) -> dict:
        self.plans.append(plan)
        log.info("real plan paper=%s symbol=%s status=%s", plan.get("paperId"), plan.get("symbol"), plan.get("status"))
        del self.plans[:-KEEP_PLANS]
        return plan

    async def on_open(self, p: dict, price: Optional[float] = None) -> None:
        s = load()
        if s["mode"] not in ("shadow", "real") or not s["apiKey"]:
            return
        try:
            if not self.snapshot or self.error or self.refreshed is None or self.now() - self.refreshed > 60:
                await self.refresh()
        except AccountError as error:
            self._remember({"time": self.now(), "paperId": p["id"], "symbol": p["symbol"],
                            "base": p.get("base"), "side": p["side"], "price": p["entryPrice"],
                            "stop": p["stop"], "target": p["takeProfit"],
                            "status": f"skip: account refresh failed ({self._error_text(error)})"})
            return
        plan = self.plan(p, price)
        if s["mode"] == "shadow" or plan["status"] != "planned":
            if plan["status"] == "planned":
                plan["status"] = "shadow"
            self._remember(plan)
            return
        if self.halted:
            self._remember({**plan, "status": f"skip: stopped ({self.halted})"})
            return
        if s["confirm"]:
            if p["id"] in self.waiting:
                return
            plan["status"] = "waiting"
            self.waiting[p["id"]] = plan
            self._remember(plan)
            side = "لانگ" if p["side"] == "long" else "شورت"
            self.notify(f"❓ معامله‌ی واقعی باز کنم؟ {p.get('base')} {p.get('timeframe')} {side}\n"
                        f"مارجین {plan['margin']:.2f}$ · اهرم {plan['leverage']}x · ریسک {plan['risk']:.2f}$\n"
                        f"حد ضرر {p['stop']} · حد سود {p['takeProfit']}\n"
                        f"بی‌جواب تا {int(CONFIRM_SECONDS)} ثانیه: باز نمی‌شود.",
                        buttons=[("باز کن", f"rok:{p['id']}"), ("نه", f"rno:{p['id']}")])
            return
        self._remember(plan)
        await self._open(plan)

    def _clear_waiting(self, status: str) -> None:
        for plan in self.waiting.values():
            plan["status"] = status
        self.waiting.clear()

    def _expire_waiting(self) -> None:
        for pid, plan in list(self.waiting.items()):
            if self.now() - plan["time"] > CONFIRM_SECONDS:
                plan["status"] = "skip: no answer"
                self.waiting.pop(pid, None)

    async def answer(self, paper_id: int, yes: bool, still_open: bool) -> str:
        """The owner's Telegram answer to "open a real trade?"."""
        plan = self.waiting.pop(paper_id, None)
        if plan is None:
            return "دیر شد یا دیگر منتظر نیست."
        if self.now() - plan["time"] > CONFIRM_SECONDS:
            plan["status"] = "skip: no answer"
            return "دیر شد؛ باز نشد."
        if not yes:
            plan["status"] = "skip: owner said no"
            return "باز نشد."
        if not still_open or not self.paper_open(paper_id):
            plan["status"] = "skip: paper position already closed"
            return "پوزیشن پیپر بسته شده؛ باز نشد."
        await self._open(plan)
        return "باز شد." if plan["status"] == "open" else f"باز نشد: {plan['status']}"

    # Toobit's own futures API (ccxt's unified calls cannot place a stop-loss on Toobit, CI 2026-11-09):
    #   POST api/v1/futures/order                  {symbol: BTC-SWAP-USDT, side: BUY_OPEN|SELL_OPEN,
    #                                               type: LIMIT, priceType: MARKET, quantity (contracts)}
    #   POST api/v1/futures/position/trading-stop  {symbol, side: LONG|SHORT, stopLoss, takeProfit}
    #   POST api/v1/futures/flashClose             {symbol, side: LONG|SHORT}  (market close of the position)

    @staticmethod
    def _contracts(ex, symbol: str, base_amount: float, price: float) -> str:
        market = ex.market(symbol)
        size = _num(market.get("contractSize"))
        if not size or size <= 0 or market.get("active") is False:
            raise AccountError("invalid or inactive contract")
        # Do not destroy CCXT precision with float -> str ("50.0" for integer
        # lots, exponential notation for small quantities).
        raw = Decimal(str(base_amount)) / Decimal(str(size))
        quantity = Decimal(ex.amount_to_precision(symbol, str(raw)))
        limits = market.get("limits") or {}
        amount_limits = limits.get("amount") or {}
        min_amount = _num(amount_limits.get("min"))
        max_amount = _num(amount_limits.get("max"))
        min_cost = _num((limits.get("cost") or {}).get("min"))
        if not quantity.is_finite() or quantity <= 0 or quantity > raw:
            raise AccountError("amount below minimum or rounded above risk limit")
        if min_amount is not None and quantity < Decimal(str(min_amount)):
            raise AccountError("amount below exchange minimum")
        if max_amount is not None and quantity > Decimal(str(max_amount)):
            raise AccountError("amount above exchange maximum")
        if min_cost is not None and float(quantity) * size * price < min_cost:
            raise AccountError("notional below exchange minimum")
        return format(quantity.normalize(), "f")

    @staticmethod
    async def _conditional_orders(ex, symbol: str, kind: str) -> list:
        read = getattr(ex, "privateGetApiV1FuturesOpenOrders", None)
        if not callable(read):
            raise AccountError("native conditional order read unavailable")
        rows = await read({"symbol": ex.market(symbol)["id"], "type": kind, "limit": 1000})
        if not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows):
            raise AccountError("conditional orders: invalid response")
        return rows

    @classmethod
    async def _protective_orders_match(cls, ex, body: dict, symbol: str, long_: bool, amount: float) -> bool:
        rows = await cls._conditional_orders(ex, symbol, "STOP_PROFIT_LOSS")
        direction = "LONG" if long_ else "SHORT"
        close_side = "SELL_CLOSE" if long_ else "BUY_CLOSE"
        expected = {f"STOP_{direction}_LOSS": float(body["stopLoss"]),
                    f"STOP_{direction}_PROFIT": float(body["takeProfit"])}
        found = set()
        for row in rows:
            if row.get("symbol") != body["symbol"] or row.get("side") != close_side:
                continue
            kind = row.get("orderType")
            if kind not in expected or _num(row.get("stopPrice")) != expected[kind]:
                return False  # unexpected extra/conflicting protection on this position
            size = _num(row.get("origQty"))
            if (row.get("status") != "ORDER_NEW" or row.get("priceType") != "MARKET" or
                    not row.get("orderId") or size is None or (size != 0 and size < amount)):
                return False
            found.add(kind)
        return found == set(expected)

    @classmethod
    async def _set_stops(cls, ex, symbol: str, long_: bool, stop: float, target: float, amount: float) -> None:
        body = {"symbol": ex.market(symbol)["id"], "side": "LONG" if long_ else "SHORT",
                "stopLoss": ex.price_to_precision(symbol, stop), "takeProfit": ex.price_to_precision(symbol, target),
                "slSize": "0", "tpSize": "0"}
        # If both attached stops are already visible, no second placement is needed.
        if await cls._protective_orders_match(ex, body, symbol, long_, amount):
            return
        answer = cls._checked(await ex.privatePostApiV1FuturesPositionTradingStop(body), "trading-stop")
        if answer.get("symbol") != body["symbol"] or answer.get("side") != body["side"]:
            raise AccountError("trading-stop: unconfirmed position identity")
        for key in ("stopLoss", "takeProfit"):
            if _num(answer.get(key)) != _num(body[key]):
                raise AccountError(f"trading-stop: unconfirmed {key}")
        for key in ("slSize", "tpSize"):
            size = _num(answer.get(key))
            if size is None or (size != 0 and size < amount):
                raise AccountError(f"trading-stop: unconfirmed full position coverage ({key})")
        # Independent read-back: a successful POST is not proof of active orders.
        for attempt in range(ENTRY_POLLS + 1):
            if await cls._protective_orders_match(ex, body, symbol, long_, amount):
                return
            if attempt < ENTRY_POLLS:
                await asyncio.sleep(ENTRY_POLL_SECONDS)
        raise AccountError("trading-stop: active TP/SL orders not independently confirmed")

    @staticmethod
    async def _flash_close(ex, symbol: str, long_: bool) -> None:
        answer = await ex.privatePostApiV1FuturesFlashClose({"symbol": ex.market(symbol)["id"],
                                                             "side": "LONG" if long_ else "SHORT"})
        ExchangeAccount._checked(answer, "flash close")

    async def _matching(self, ex, symbol: str, side: Optional[str] = None) -> list:
        return [p for p in await self._positions(ex, symbol)
                if p.get("symbol") == symbol and (_num(p.get("contracts")) or 0) > 0
                and (side is None or p.get("side") == side)]

    async def _terminal_order(self, ex, record: dict, order: Optional[dict] = None) -> dict:
        """Never re-submit an uncertain entry; query the original client ID."""
        for attempt in range(ENTRY_POLLS + 1):
            if order is not None:
                self._checked(order, "entry")
                if order.get("status") in TERMINAL:
                    if (not order.get("orderId") or order.get("symbol") != ex.market(record["symbol"])["id"] or
                            order.get("side") != ("BUY_OPEN" if record["side"] == "long" else "SELL_OPEN") or
                            order.get("clientOrderId") != record["clientOrderId"]):
                        raise AccountError("entry query returned mismatched order")
                    return order
            if attempt == ENTRY_POLLS:
                break
            if attempt:
                await asyncio.sleep(ENTRY_POLL_SECONDS)
            order = await ex.privateGetApiV1FuturesOrder({"origClientOrderId": record["clientOrderId"], "type": "LIMIT"})
        raise AccountError("entry execution not confirmed; inspect Toobit")

    async def _open(self, plan: dict) -> None:
        """Place protected IOC entry, verify terminal fill, then confirm position protection."""
        async with self.lock:
            pid = plan["paperId"]
            symbol, long_ = plan["symbol"], plan["side"] == "long"
            record = None
            submitted = False
            try:
                settings = load()
                if settings["mode"] != "real" or self.halted or not self.paper_open(pid):
                    plan["status"] = "skip: real trading disabled, halted or paper closed"
                    return
                if any(v["status"] in ("open", "pending") and (k == pid or v["symbol"] == symbol)
                       for k, v in self.links.items()):
                    plan["status"] = "skip: already linked or unresolved"
                    return
                if self.now() - plan["time"] > CONFIRM_SECONDS:
                    plan["status"] = "skip: entry expired"
                    return
                ex = self._client()
                await self.refresh()
                if self.halted:
                    plan["status"] = f"skip: stopped ({self.halted})"
                    return
                if await self._matching(ex, symbol):
                    raise AccountError("existing exchange position on symbol; not merging positions")
                if any(o.get("symbol") == symbol for o in self.snapshot["orders"]):
                    raise AccountError("existing exchange order on symbol")
                for kind in ("STOP", "STOP_PROFIT_LOSS"):
                    if await self._conditional_orders(ex, symbol, kind):
                        raise AccountError("existing conditional exchange order on symbol")
                # A waiting signal can get stale even before its 60-second deadline.
                price = plan["price"]
                if ex.has.get("fetchTicker"):
                    ticker = await ex.fetch_ticker(symbol)
                    current = _num(ticker.get("ask" if long_ else "bid")) or _num(ticker.get("last"))
                    if current is None or current <= 0:
                        raise AccountError("current execution price unavailable")
                    if abs(current - price) > 0.1 * abs(price - plan["stop"]):
                        plan["status"] = "skip: execution price moved beyond signal tolerance"
                        return
                    price = current
                # Re-size if balance/caps changed while awaiting confirmation.
                recalculated = self.plan({"id": pid, "symbol": symbol, "base": plan.get("base"),
                                          "side": plan["side"], "entryPrice": price, "stop": plan["stop"],
                                          "takeProfit": plan["target"], "leverage": plan["leverage"]})
                if recalculated["status"] != "planned":
                    plan["status"] = recalculated["status"]
                    return
                amount = min(plan["amount"], recalculated["amount"])
                leverage = recalculated["leverage"]
                quantity = self._contracts(ex, symbol, amount, price)
                raw_leverage = getattr(ex, "privatePostApiV1FuturesLeverage", None)
                if callable(raw_leverage):
                    result = self._checked(await raw_leverage({"symbol": ex.market(symbol)["id"],
                                                               "leverage": leverage}), "set leverage")
                elif ex.has.get("setLeverage"):
                    result = self._checked(await ex.set_leverage(leverage, symbol), "set leverage")
                else:
                    raise AccountError("cannot set exchange leverage")
                if _num(result.get("leverage")) != leverage:
                    raise AccountError("exchange leverage not confirmed")
                stop = ex.price_to_precision(symbol, plan["stop"])
                target = ex.price_to_precision(symbol, plan["target"])
                if not (0 < float(stop) < price < float(target) if long_
                        else 0 < float(target) < price < float(stop)):
                    raise AccountError("rounded levels invalid")
                # A position may close, panic may run or account settings may change
                # while the above network requests are in progress.
                if settings != load() or self.halted or not self.paper_open(pid) or self.now() - plan["time"] > CONFIRM_SECONDS:
                    plan["status"] = "skip: settings changed, halted or signal expired/closed"
                    return
                client_id = "leon" + uuid.uuid4().hex[:24]
                record = {"symbol": symbol, "side": plan["side"], "amount": float(quantity),
                          "clientOrderId": client_id, "status": "pending", "stop": float(stop), "target": float(target)}
                self.links[pid] = record
                self._save_links(required=True)  # persist intent BEFORE sending
                plan.update(clientOrderId=client_id, contracts=float(quantity), leverage=leverage,
                            amount=float(quantity) * float(ex.market(symbol)["contractSize"]),
                            price=price)
                plan["margin"] = plan["amount"] * price / leverage
                plan["risk"] = plan["amount"] * abs(price - float(stop))
                submitted = True
                plan["status"] = "submitted"
                log.info("real entry submitted paper=%s clientOrderId=%s symbol=%s", pid, client_id, symbol)
                try:
                    order = self._checked(await ex.privatePostApiV1FuturesOrder({
                        "symbol": ex.market(symbol)["id"], "side": "BUY_OPEN" if long_ else "SELL_OPEN",
                        "type": "LIMIT", "priceType": "MARKET", "timeInForce": "IOC", "quantity": quantity,
                        "newClientOrderId": client_id, "stopLoss": stop, "takeProfit": target}), "entry")
                except Exception as submit_error:
                    # Even a failed HTTP request can have reached the exchange.
                    # Query the same client ID without sending another entry.
                    try:
                        order = await self._terminal_order(ex, record)
                    except Exception:
                        raise AccountError(f"entry submission: {self._error_text(submit_error)}; status unknown") from None
                order = await self._terminal_order(ex, record, order)
                if order.get("orderId"):
                    plan["orderId"] = str(order["orderId"])
                    record["orderId"] = plan["orderId"]
                filled = _num(order.get("executedQty", order.get("executeQty")))
                if filled is None or filled < 0 or filled > float(quantity):
                    raise AccountError("invalid executed quantity")
                if filled == 0:
                    record["status"] = "closed"
                    self._save_links()
                    plan["status"] = f"skip: entry {order['status']} without fill"
                    return
                # Position visibility can lag the order response. Verify same side.
                for i in range(ENTRY_POLLS + 1):
                    matches = await self._matching(ex, symbol, plan["side"])
                    if matches:
                        break
                    if i < ENTRY_POLLS:
                        await asyncio.sleep(ENTRY_POLL_SECONDS)
                if not matches:
                    raise AccountError("filled entry but position not visible; check exchange")
                actual = sum(float(x["contracts"]) for x in matches)
                if actual > filled:
                    raise AccountError("unexpected extra contracts; manual review required")
                record["amount"] = actual
                plan["filledContracts"] = filled
                # Entry contains attached stops; explicitly confirm the full-position levels.
                try:
                    await self._set_stops(ex, symbol, long_, float(stop), float(target), actual)
                except Exception as error:
                    self.halted = "protection failed"
                    await self._close_market(ex, record)
                    self._save_links()
                    plan["status"] = f"error: protection failed ({self._error_text(error)}); " + (
                        "closed" if record["status"] == "closed" else "close unconfirmed; CHECK TOOBIT")
                    self.notify(f"🛑 {symbol}: {plan['status']}")
                    return
                record["status"] = "open"
                self._save_links(required=True)
                if self.halted or load()["mode"] != "real" or not self.paper_open(pid):
                    await self._close_market(ex, record)
                    self._save_links()
                    plan["status"] = "closed: paper closed or trading stopped" if record["status"] == "closed" else "error: close unconfirmed"
                    return
                plan["status"] = "open"
                self.notify(f"✅ معامله‌ی واقعی باز شد: {symbol} · {actual:g} قرارداد")
            except Exception as error:
                if submitted and record is not None:
                    self.halted = "unresolved entry; check exchange"
                    plan["status"] = f"error: entry uncertain ({self._error_text(error)}); CHECK TOOBIT"
                else:
                    if record is not None:
                        record["status"] = "closed"
                    plan["status"] = f"error: {self._error_text(error)}"
                log.warning("real entry %s: %s", symbol, plan["status"])
                self.notify(f"⚠️ {symbol}: {plan['status']}")

    async def _close_market(self, ex, record: dict) -> None:
        try:
            matches = await self._matching(ex, record["symbol"], record["side"])
            if matches:
                if "amount" in record and sum(float(x["contracts"]) for x in matches) > record["amount"]:
                    raise AccountError("position larger than linked trade; manual review required")
                await self._flash_close(ex, record["symbol"], record["side"] == "long")
            for i in range(ENTRY_POLLS + 1):
                if not await self._matching(ex, record["symbol"], record["side"]):
                    record["status"] = "closed"
                    return
                if i < ENTRY_POLLS:
                    await asyncio.sleep(ENTRY_POLL_SECONDS)
            raise AccountError("position close not confirmed")
        except Exception as error:
            self.halted = self.halted or "close unconfirmed"
            self.error = self._error_text(error)
            log.warning("real close %s: %s", record["symbol"], self.error)
            self.notify(f"⚠️ بستن پوزیشن واقعی {record['symbol']} تأیید نشد — در Toobit بررسی کنید.")

    async def on_close(self, p: dict, reason: str) -> None:
        """Close a linked position in real mode; never drop a link on uncertain close."""
        async with self.lock:
            waiting = self.waiting.pop(p["id"], None)
            if waiting:
                waiting["status"] = "skip: paper position already closed"
            record = self.links.get(p["id"])
            if load()["mode"] == "real" and record and record["status"] == "open":
                await self._close_market(self._client(), record)
                self._save_links()

    async def on_levels(self, p: dict) -> None:
        """The paper stop / target moved (lock, break-even, the owner's drag): move them on the exchange."""
        async with self.lock:
            record = self.links.get(p["id"])
            if load()["mode"] != "real" or record is None or record["status"] != "open":
                return
            ex = self._client()
            try:
                matches = await self._matching(ex, record["symbol"], record["side"])
                if not matches:
                    record["status"] = "closed"
                    self._save_links()
                    return
                if sum(float(x["contracts"]) for x in matches) > record["amount"]:
                    raise AccountError("position larger than linked trade")
                await self._set_stops(ex, record["symbol"], record["side"] == "long", p["stop"], p["takeProfit"],
                                      sum(float(x["contracts"]) for x in matches))
            except Exception as error:
                self.halted = self.halted or "protection update unconfirmed; check exchange"
                log.warning("real stop move failed: %s", self._error_text(error))
                self.notify(f"⚠️ وضعیت حد ضرر واقعی {record['symbol']} تأیید نشد؛ در Toobit بررسی کنید.")

    async def panic(self) -> str:
        """Stop new entries immediately; reconcile before claiming positions closed."""
        self.halted = "emergency"
        self._clear_waiting("skip: emergency")
        save(mode="read")
        closed = 0
        async with self.lock:
            ex = self._client()
            try:
                positions = await self._positions(ex)
            except Exception as error:
                return f"خطا در خواندن پوزیشن‌ها: {self._error_text(error)}؛ در Toobit بررسی کنید."
            for x in positions:
                if not (_num(x.get("contracts")) or 0) > 0:
                    continue
                record = {"symbol": x["symbol"], "side": x.get("side"), "status": "open"}
                await self._close_market(ex, record)
                closed += record["status"] == "closed"
            try:
                remaining = await self._positions(ex)
                active = {(x["symbol"], x["side"]) for x in remaining if (_num(x.get("contracts")) or 0) > 0}
                for record in self.links.values():
                    if record["status"] == "open" and (record["symbol"], record["side"]) not in active:
                        record["status"] = "closed"
                self._save_links()
                if active:
                    return f"{closed} پوزیشن بسته شد؛ بستن همه تأیید نشد. در Toobit بررسی کنید."
                if ex.has.get("cancelAllOrders"):
                    await ex.cancel_all_orders()
                else:
                    return f"{closed} پوزیشن بسته شد؛ لغو سفارش‌ها تأیید نشد. در Toobit بررسی کنید."
                if any(v["status"] == "pending" for v in self.links.values()):
                    return f"{closed} پوزیشن بسته شد؛ سفارش نامشخص باقی است. در Toobit بررسی کنید."
            except Exception as error:
                return f"توقف انجام شد؛ بررسی نهایی ناموفق: {self._error_text(error)}"
        return f"{closed} پوزیشن واقعی بسته شد؛ حالت به «فقط خواندن» برگشت."

    async def reconcile_pending(self) -> None:
        """Read only: clear an ambiguous entry only after a terminal order and no open position."""
        async with self.lock:
            for record in self.links.values():
                if record["status"] != "pending":
                    continue
                try:
                    ex = self._client()
                    order = await self._terminal_order(ex, record)
                    if order.get("status") in TERMINAL and not await self._matching(ex, record["symbol"], record["side"]):
                        record["status"] = "closed"
                except Exception:
                    # An unknown order or network failure is not proof of no position.
                    continue
            self._save_links()

    def resume(self) -> None:
        if any(v["status"] == "pending" for v in self.links.values()):
            self.halted = "unresolved entry; check exchange before resuming"
            return
        self.halted = None

    def summary_line(self) -> Optional[str]:
        s = load()
        if s["mode"] == "off" or not s["apiKey"]:
            return None
        names = {"read": "فقط خواندن", "shadow": "سایه", "real": "واقعی"}
        equity = self.equity()
        text = f"حساب واقعی ({names[s['mode']]}): " + (f"{equity:.2f}$" if equity is not None else "خوانده نشده")
        text += f" · پوزیشن {len(self.snapshot.get('positions', []))}"
        if self.halted:
            text += f" · متوقف ({self.halted})"
        return text
