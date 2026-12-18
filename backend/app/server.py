"""The local server the frontend talks to.

HTTP endpoints answer one-off questions (which coins? which candles?).
The WebSocket endpoint stays open and pushes each changed candle.
"""

from __future__ import annotations

import os

import asyncio
import json
import time
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Callable, Optional

from fastapi import Body, FastAPI, HTTPException, Query, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware

from . import account as real_account, advisor, config, telegram
from .analysis import ANALYSIS_CANDLES, analyze, run_strategy, strategy_overview
from .catalog import parse_instances, public_catalog
from .history import HistoryCache
from . import connection
from .brain import Brain
from .memory import Memory
from .paper import MARKET, MAX_BRAIN_THRESHOLD, MAX_PAUSE_FALL, MAX_PAUSE_LOSSES, TIMEFRAMES, PaperBot, Store, default_path
from .scanner import Scanner, run_scan
from .strategies import RULES, STRATEGIES, Fees, parse_params, public_strategies
from .exchange import MarketDataError, MarketService, create_exchange
from .live import watch_candles
from .presets import MODE_EMAS

# Pages allowed to call this server: the desktop app (Windows and macOS
# addresses) and the frontend while it is being developed.
ALLOWED_ORIGINS = [
    "tauri://localhost",
    "http://tauri.localhost",
    "http://localhost:1420",
]


def create_app(service_factory: Callable[[str], MarketService] | None = None,
               paper_path: Optional[Path] = None, run_bot: bool = True) -> FastAPI:
    """Build the server. Tests can pass a factory that returns a fake exchange."""

    def default_factory(market_type: str) -> MarketService:
        return MarketService(create_exchange(market_type), market_type)

    factory = service_factory or default_factory
    services: dict[str, MarketService] = {}
    services_lock = asyncio.Lock()
    history = HistoryCache()  # long candle history for the strategies table
    scanner = Scanner()

    async def get_service(market_type: str) -> MarketService:
        if market_type not in config.MARKET_TYPES:
            raise HTTPException(400, f"market_type must be one of {list(config.MARKET_TYPES)}")
        async with services_lock:
            if market_type not in services:
                try:
                    services[market_type] = factory(market_type)
                except Exception as error:
                    # Turned into a normal error answer. A raw crash would reach
                    # the screen without permission headers, the browser would
                    # hide it, and the screen would wrongly say "backend not running".
                    raise HTTPException(500, f"Could not start the exchange connection: {error}")
            return services[market_type]

    # ---- paper trading bot (futures; its own long-history store: 5 timeframes x 100 coins)
    bot_history = HistoryCache(max_charts=len(TIMEFRAMES) * config.SCANNER_COINS + 20)

    volatile_cache: dict = {"time": None, "coins": []}

    async def bot_coins():
        """The coins the bot scans, as the owner chose: top by volume, most volatile, or his own list."""
        service = await get_service(MARKET)
        mode = bot.account.get("coinMode", "top")
        if mode == "manual":
            wanted = bot.account.get("coins") or []
            by_symbol = {m.symbol: m for m in await service.all_markets()}
            chosen = [by_symbol[s] for s in wanted if s in by_symbol]
            if chosen:
                return [(m.symbol, m.base) for m in chosen]
        elif mode == "volatile":
            now = time.time()
            if volatile_cache["time"] is None or now - volatile_cache["time"] >= config.VOLATILE_REFRESH_SECONDS:
                found = await service.volatile_markets(config.VOLATILE_COINS, config.VOLATILE_MIN_VOLUME)
                if found:
                    volatile_cache.update(time=now, coins=[(m.symbol, m.base) for m in found])
            if volatile_cache["coins"]:
                return volatile_cache["coins"]
        return [(m.symbol, m.base) for m in await service.top_markets(config.SCANNER_COINS)]

    async def bot_history_of(symbol: str, timeframe: str):
        service = await get_service(MARKET)
        return await bot_history.get((MARKET, symbol, timeframe),
                                     lambda limit, before: service.fetch_candles(symbol, timeframe, limit, before=before))

    async def bot_recent(symbol: str, timeframe: str):
        service = await get_service(MARKET)
        return await service.fetch_candles(symbol, timeframe, 60)

    store_path = paper_path or default_path()
    memory = Memory(store_path.with_name("memory.db"))  # never cleared by "start again"
    bot = PaperBot(Store(store_path), bot_coins, bot_history_of, bot_recent, memory=memory, brain=Brain(memory))
    if "proven" not in bot.account:
        # Trend Rider (the other engine) stays off until the owner switches it on in the panel.
        # 2026-11-11: the proven set starts switched on (every other choice lost in the 28-month test);
        # the owner can switch it off in the panel, and that choice is kept.
        bot.set_proven(True)
    real = real_account.ExchangeAccount(notify=lambda text, buttons=None: bot.notify(text, buttons),
                                        risk=lambda: bot.risk_per_trade(),
                                        paper_open=lambda pid: any(p["id"] == pid for p in bot.account["positions"]))
    bot.real = real

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        tasks = [asyncio.create_task(bot.run_forever()), asyncio.create_task(bot.telegram_forever()),
                 asyncio.create_task(real.forever())] if run_bot else []
        yield
        for task in tasks:
            task.cancel()
        for service in services.values():
            await service.close()

    app = FastAPI(title="Trading bot backend", lifespan=lifespan)
    app.add_middleware(
        CORSMiddleware,
        allow_origins=ALLOWED_ORIGINS,
        allow_methods=["GET", "POST"],
        allow_headers=["*"],
    )

    def paper_routes(prefix: str, b: PaperBot) -> None:
        """The bot's buttons under /api/paper (the barrage account /api/fast was removed 2026-11-02)."""

        @app.get(f"/api/{prefix}")
        async def paper_state():
            """The paper account: money, open positions, closed trades, results."""
            return b.public()

        @app.post(f"/api/{prefix}/start")
        async def paper_start():
            b.start()
            return b.public()

        @app.post(f"/api/{prefix}/stop")
        async def paper_stop():
            b.stop()
            return b.public()

        @app.post(f"/api/{prefix}/reset")
        async def paper_reset(capital: float = Body(..., embed=True)):
            """Start the account again with this much virtual money (USDT)."""
            if not 10 <= capital <= 1_000_000:
                raise HTTPException(400, "capital must be between 10 and 1000000")
            async with b.lock:
                b.reset(capital)
            return b.public()

        @app.post(f"/api/{prefix}/close")
        async def paper_close(position_id: int = Body(..., embed=True)):
            """Close one open position now, at the current price."""
            if not await b.close_position(position_id):
                raise HTTPException(404, "no open position with this id")
            return b.public()

        @app.post(f"/api/{prefix}/limit")
        async def paper_limit(enabled: bool = Body(..., embed=True)):
            """The owner's switch: enter with a limit order (maker fee) instead of at the market price.
            Paper only: no order is ever sent to the exchange. Off cancels the waiting orders."""
            b.set_limit_entry(enabled)   # no waiting for a running scan: the switch answers at once
            return b.public()

        @app.post(f"/api/{prefix}/consult")
        async def paper_consult(position_id: int = Body(..., embed=True)):
            """The owner's button: the bot's own view and Gemini's advice (hold / exit / move the stop) for an
            open position. Nothing is done automatically. Takes up to about a minute (Gemini)."""
            answer = await b.consult(position_id)
            if answer is None:
                raise HTTPException(404, "no open position with this id")
            return answer

        @app.post(f"/api/{prefix}/breakeven")
        async def paper_breakeven(on: bool = Body(..., embed=True)):
            """The owner's break-even switch (off: no stop moves to break-even, open trades included)."""
            b.set_breakeven(on)
            return b.public()

        @app.post(f"/api/{prefix}/lock")
        async def paper_lock(enabled: bool = Body(...), trigger: float = Body(80.0), at: float = Body(40.0)):
            """The owner's profit lock: at `trigger` % of the way to the target the stop moves to `at` %."""
            if not 0 < at < trigger < 100:
                raise HTTPException(400, "need 0 < at < trigger < 100")
            b.set_lock(enabled, trigger, at)
            return b.public()

        @app.post(f"/api/{prefix}/levels")
        async def paper_levels(position_id: int = Body(...), stop: Optional[float] = Body(None),
                               take_profit: Optional[float] = Body(None), lock_point: Optional[float] = Body(None)):
            """The owner moved the stop-loss, the take-profit or the profit-lock point of an open position."""
            if lock_point is not None:
                why = b.set_lock_point(position_id, lock_point)
                if why == "missing":
                    raise HTTPException(404, "no open position with this id")
                if why:
                    raise HTTPException(400, why)
                return b.public()
            if stop is None and take_profit is None:
                raise HTTPException(400, "give stop or take_profit")
            if (stop is not None and stop <= 0) or (take_profit is not None and take_profit <= 0):
                raise HTTPException(400, "prices must be above 0")
            why = b.set_levels(position_id, stop, take_profit)
            if why == "missing":
                raise HTTPException(404, "no open position with this id")
            if why:
                raise HTTPException(400, why)
            return b.public()

        @app.post(f"/api/{prefix}/close-all")
        async def paper_close_all():
            """Close every open position now and switch the bot off."""
            await b.close_all_and_stop()
            return b.public()

        @app.post(f"/api/{prefix}/timeframes")
        async def paper_timeframes(timeframes: list[str] = Body(..., embed=True)):
            """The timeframes the bot may trade on (ticked by the owner)."""
            if not timeframes or set(timeframes) - set(b.profile.timeframes):
                raise HTTPException(400, f"choose at least one of {list(b.profile.timeframes)}")
            b.set_timeframes(timeframes)
            return b.public()

        @app.post(f"/api/{prefix}/cap")
        async def paper_cap(usd: float = Body(..., embed=True)):
            """Profit cap per position in USDT (0 = off)."""
            if not 0 <= usd <= 1_000_000:
                raise HTTPException(400, "usd must be between 0 and 1000000")
            b.set_profit_cap(usd)
            return b.public()

        @app.post(f"/api/{prefix}/pause")
        async def paper_pause(losses: int = Body(...), fall: float = Body(...)):
            """Smart pause rules: losses in a row and % fall (0 turns a rule off)."""
            if not 0 <= losses <= MAX_PAUSE_LOSSES or not 0 <= fall <= MAX_PAUSE_FALL:
                raise HTTPException(400, f"losses must be 0-{MAX_PAUSE_LOSSES}, fall 0-{MAX_PAUSE_FALL:g}")
            b.set_pause_rules(losses, fall)
            return b.public()

        @app.post(f"/api/{prefix}/coins")
        async def paper_coins(mode: str = Body(...), coins: list[str] = Body(default=[])):
            """The bot's coins: top (by volume), volatile (24h), or manual with the owner's list."""
            if mode not in ("top", "volatile", "manual"):
                raise HTTPException(400, "mode must be top, volatile or manual")
            if mode == "manual":
                if not coins or len(coins) > config.MAX_MANUAL_COINS:
                    raise HTTPException(400, f"manual needs 1-{config.MAX_MANUAL_COINS} coins")
                service = await get_service(MARKET)
                known = {m.symbol for m in await service.all_markets()}
                unknown = [c for c in coins if c not in known]
                if unknown:
                    raise HTTPException(400, f"unknown coin: {unknown[0]}")
            b.set_coins(mode, coins)
            volatile_cache["time"] = None   # a fresh list on the next scan
            return b.public()

        @app.post(f"/api/{prefix}/ai")
        async def paper_ai(enabled: bool = Body(...), timeframes: list[str] = Body(default=[])):
            """The AI's approval (Gemini): on/off and the timeframes it checks."""
            if set(timeframes) - set(b.profile.timeframes):
                raise HTTPException(400, f"timeframes must be among {list(b.profile.timeframes)}")
            b.set_ai(enabled, timeframes)
            return b.public()

        @app.post(f"/api/{prefix}/ai/keys")
        async def paper_ai_keys(keys: list[str] = Body(..., embed=True)):
            """The owner's Gemini API keys: kept in settings.json on this computer, never sent back."""
            if len(keys) > advisor.MAX_KEYS or any(len(k) > 300 for k in keys):
                raise HTTPException(400, f"at most {advisor.MAX_KEYS} keys")
            advisor.save_keys(keys)
            return b.public()

        @app.post(f"/api/{prefix}/max-open")
        async def paper_max_open(value: int = Body(..., embed=True)):
            """Owner's maximum of open trades (1-20)."""
            b.set_max_open(value)
            return b.public()

        @app.post(f"/api/{prefix}/league")
        async def paper_league(on: bool = Body(..., embed=True)):
            """The strategy league switch (last 3 days of live signals per strategy x timeframe)."""
            b.set_league(on)
            return b.public()

        @app.post(f"/api/{prefix}/rider")
        async def paper_rider(on: bool = Body(..., embed=True)):
            """The Trend Rider switch (the bot's own 4h trend engine instead of the signal scan)."""
            b.set_rider(on)
            return b.public()

        @app.post(f"/api/{prefix}/proven")
        async def paper_proven(on: bool = Body(..., embed=True)):
            """The proven-set switch (only the tested strategies on 1h / 4h)."""
            b.set_proven(on)
            return b.public()

        @app.post(f"/api/{prefix}/coin-pause")
        async def paper_coin_pause(hours: float = Body(..., embed=True)):
            """Hours a coin waits after a stop-loss (0 = off)."""
            b.set_coin_pause(hours)
            return b.public()

        @app.post(f"/api/{prefix}/focus")
        async def paper_focus(on: bool = Body(..., embed=True)):
            """Owner's focus switch: 5m + 15m on the volatile coins; off brings the earlier settings back."""
            b.set_focus(on)
            return b.public()

        @app.post(f"/api/{prefix}/review")
        async def paper_review(enabled: Optional[bool] = Body(None), after: Optional[int] = Body(None),
                               every: Optional[dict] = Body(None)):
            """Owner's timed look at long positions: on/off, after how many candles, minutes per timeframe."""
            b.set_review(enabled, after, every)
            return b.public()

        @app.post(f"/api/{prefix}/telegram")
        async def paper_telegram(token: Optional[str] = Body(None), enabled: Optional[bool] = Body(None)):
            """The owner's Telegram bot: token (kept in settings.json on this computer, never sent back) and on/off.
            A new token forgets the old chat (found again by "test" after /start)."""
            changes: dict = {}
            if token is not None:
                token = token.strip()
                if len(token) > 200 or (token and ":" not in token):
                    raise HTTPException(400, "bad token")
                changes.update(token=token, chatId=None)
            if enabled is not None:
                changes["enabled"] = enabled
            if changes:
                telegram.save(**changes)
            return b.public()

        @app.post(f"/api/{prefix}/telegram/test")
        async def paper_telegram_test():
            """Finds the owner's chat (after /start) and sends a test message."""
            try:
                await telegram.test(b.tg_post)
                b.tg_error = None
            except telegram.TelegramError as error:
                b.tg_error = str(error)
                raise HTTPException(400, str(error))
            return b.public()

        @app.post(f"/api/{prefix}/ai/test")
        async def paper_ai_test():
            """Test connection: one tiny request to Gemini with each saved key."""
            results = await advisor.test_keys(advisor.load_keys())
            failed = [r["error"] for r in results if not r["ok"]]
            b.ai_error = failed[0] if failed else None
            return {"results": results}

        @app.post(f"/api/{prefix}/ask")
        async def paper_ask(id: int = Body(...), answer: str = Body(...)):
            """The owner's answer when the AI did not answer: open or skip."""
            if answer not in ("open", "skip"):
                raise HTTPException(400, "answer must be open or skip")
            if not await b.answer_ask(id, answer):
                raise HTTPException(404, "no waiting signal with this id (maybe too old)")
            return b.public()

        @app.post(f"/api/{prefix}/brain")
        async def paper_brain(threshold: Optional[float] = Body(None, embed=True)):
            """The owner's brain knob: least chance a signal needs (0 = off), null = the brain's own."""
            if threshold is not None and not 0 <= threshold <= MAX_BRAIN_THRESHOLD:
                raise HTTPException(400, f"threshold must be 0-{MAX_BRAIN_THRESHOLD:g} or null")
            b.set_brain_threshold(threshold)
            return b.public()

        @app.post(f"/api/{prefix}/advice")
        async def paper_advice(position_id: int = Body(...), answer: str = Body(...)):
            """The owner's answer to the bot's half-way advice: hold or close."""
            if answer not in ("hold", "close"):
                raise HTTPException(400, "answer must be hold or close")
            if answer == "close":
                ok = await b.close_position(position_id)
            else:
                ok = b.answer_advice(position_id, "hold")
            if not ok:
                raise HTTPException(404, "no open position with advice and this id")
            return b.public()

    paper_routes("paper", bot)

    # ---- the owner's real Toobit account (owner 2026-11-09): off / read / shadow / real
    @app.get("/api/account")
    async def account_state():
        return real.public()

    @app.post("/api/account")
    async def account_set(key: Optional[str] = Body(None), secret: Optional[str] = Body(None),
                          mode: Optional[str] = Body(None), limits: Optional[dict] = Body(None),
                          confirm: Optional[bool] = Body(None), agree_real: bool = Body(False)):
        """Key and secret are kept in settings.json on this computer and never sent back."""
        try:
            real.set(key, secret, mode, limits, confirm, agree_real)
        except real_account.AccountError as error:
            raise HTTPException(400, str(error))
        return real.public()

    @app.post("/api/account/test")
    async def account_test():
        try:
            return await real.test()
        except real_account.AccountError as error:
            raise HTTPException(400, str(error))

    @app.post("/api/account/answer")
    async def account_answer(paper_id: int = Body(...), yes: bool = Body(...)):
        # Same one-use confirmation as Telegram; not an unrestricted order endpoint.
        message = await real.answer(paper_id, yes, any(p["id"] == paper_id for p in bot.account["positions"]))
        return {**real.public(), "message": message}

    @app.post("/api/account/panic")
    async def account_panic():
        try:
            message = await real.panic()
        except real_account.AccountError as error:
            raise HTTPException(400, str(error))
        return {**real.public(), "message": message}

    @app.post("/api/account/resume")
    async def account_resume():
        await real.reconcile_pending()
        real.resume()
        return real.public()

    @app.get("/api/connection")
    async def connection_state():
        """How the engine reaches the exchange: proxy typed in the app, the computer's proxy, or direct."""
        proxy, source = connection.current()
        return {"proxy": proxy, "source": source, "typed": connection.load_settings().get("proxy", "")}

    @app.post("/api/connection")
    async def connection_set(proxy: str = Body("", embed=True)):
        """Save the proxy typed in the app ('' = use the computer's setting) and reconnect."""
        if len(proxy) > 300:
            raise HTTPException(400, "proxy too long")
        connection.save_proxy(proxy)
        async with services_lock:
            old = list(services.values())
            services.clear()   # the next request connects again with the new setting
        for service in old:
            try:
                await service.close()
            except Exception:
                pass
        return await connection_state()

    @app.post("/api/paper/mode")
    async def paper_mode(mode: str = Body(...), strategies: list[str] = Body(default=[])):
        """auto: the bot uses every strategy; manual: only the ones listed."""
        if mode not in ("auto", "manual"):
            raise HTTPException(400, "mode must be auto or manual")
        unknown = set(strategies) - set(STRATEGIES)
        if unknown or (mode == "manual" and not strategies):
            raise HTTPException(400, "manual mode needs at least one known strategy")
        bot.set_mode(mode, strategies)
        return bot.public()

    @app.get("/api/health")
    async def health():
        return {"status": "ok", "exchange": config.EXCHANGE_ID}

    @app.get("/api/options")
    async def options():
        """Choices the frontend shows: market types and timeframe groups."""
        return {
            "exchange": config.EXCHANGE_ID,
            "marketTypes": list(config.MARKET_TYPES),
            "timeframes": config.TIMEFRAME_GROUPS,
            "fees": config.DEFAULT_FEES,
        }

    @app.get("/api/indicators/catalog")
    async def indicator_catalog():
        """Every indicator the app can draw, with its settings and defaults."""
        return {"indicators": public_catalog()}

    def fees_for(market_type: str, maker: float | None, taker: float | None) -> Fees:
        """The user's fee rates (percent), or the defaults of the market type."""
        default = config.DEFAULT_FEES.get(market_type, config.DEFAULT_FEES["spot"])
        chosen = Fees(default["maker"] if maker is None else maker, default["taker"] if taker is None else taker)
        for name, value in (("maker_fee", chosen.maker), ("taker_fee", chosen.taker)):
            if not 0 <= value <= config.MAX_FEE:
                raise HTTPException(400, f"{name} must be between 0 and {config.MAX_FEE:g} (percent)")
        return chosen

    @app.get("/api/strategies/catalog")
    async def strategy_catalog():
        """Cards of all strategies (names, suited market states, settings)."""
        return {"strategies": public_strategies()}

    @app.get("/api/strategies/run")
    async def strategy_run(
        symbol: str,
        timeframe: str,
        strategy: str,
        market_type: str = "spot",
        trading_mode: str = "daily",
        # Settings as JSON, e.g. {"fast": 9, "slow": 21}; missing ones get defaults.
        params: str = "{}",
        maker_fee: float | None = None,  # percent; default: the market type's rate
        taker_fee: float | None = None,
    ):
        fees = fees_for(market_type, maker_fee, taker_fee)
        if trading_mode not in MODE_EMAS:
            raise HTTPException(400, f"trading_mode must be one of {list(MODE_EMAS)}")
        try:
            settings = parse_params(strategy, json.loads(params), trading_mode)
        except (ValueError, json.JSONDecodeError) as error:
            raise HTTPException(400, f"params: {error}")
        service = await get_service(market_type)
        try:
            rows = await service.fetch_candles(symbol, timeframe, ANALYSIS_CANDLES)
        except MarketDataError as error:
            raise HTTPException(400, str(error))
        except Exception as error:
            raise HTTPException(502, f"Exchange request failed: {error}")
        result = await asyncio.to_thread(run_strategy, rows, timeframe, strategy, settings, trading_mode, fees=fees)
        return {"symbol": symbol, "timeframe": timeframe, "marketType": market_type, **result}

    @app.get("/api/strategies/overview")
    async def strategies_overview(
        symbol: str,
        timeframe: str,
        market_type: str = "spot",
        trading_mode: str = "daily",
        # The user's changed settings per strategy, as JSON: {"ema_cross": {"fast": 12}}.
        settings: str = "{}",
        # The strategy whose trades are drawn on the chart ("" = none).
        active: str = "",
        # Automatic choice by the bot: "cautious" or "max_profit" ("" = manual, use `active`).
        auto_rule: str = "",
        maker_fee: float | None = None,  # percent; default: the market type's rate
        taker_fee: float | None = None,
    ):
        fees = fees_for(market_type, maker_fee, taker_fee)
        if trading_mode not in MODE_EMAS:
            raise HTTPException(400, f"trading_mode must be one of {list(MODE_EMAS)}")
        if active and active not in STRATEGIES:
            raise HTTPException(400, f"unknown strategy: {active}")
        if auto_rule and auto_rule not in RULES:
            raise HTTPException(400, f"auto_rule must be one of {list(RULES)}")
        try:
            given = json.loads(settings)
            if not isinstance(given, dict):
                raise ValueError("settings must be an object")
            unknown = set(given) - set(STRATEGIES)
            if unknown:
                raise ValueError(f"unknown strategy: {sorted(unknown)[0]}")
            checked = {kind: parse_params(kind, given.get(kind), trading_mode) for kind in STRATEGIES}
        except (ValueError, json.JSONDecodeError) as error:
            raise HTTPException(400, f"settings: {error}")
        service = await get_service(market_type)
        try:
            # 5000 candles: more trades, so the table's numbers are more trustworthy.
            rows = await history.get(
                (market_type, symbol, timeframe),
                lambda limit, before: service.fetch_candles(symbol, timeframe, limit, before=before),
            )
        except MarketDataError as error:
            raise HTTPException(400, str(error))
        except Exception as error:
            raise HTTPException(502, f"Exchange request failed: {error}")
        result = await asyncio.to_thread(strategy_overview, rows, timeframe, checked, active or None, trading_mode,
                                         auto_rule=auto_rule or None, fees=fees)
        return {"symbol": symbol, "timeframe": timeframe, "marketType": market_type, **result}

    @app.get("/api/scanner")
    async def scan(
        timeframe: str,
        market_type: str = "spot",
        trading_mode: str = "daily",
        settings: str = "{}",            # same as /api/strategies/overview
        maker_fee: float | None = None,
        taker_fee: float | None = None,
    ):
        """Every strategy on every coin of the top list. Starts a scan in the
        background (or a new one after a candle closed) and answers at once
        with its progress; ask again until `running` is false."""
        if trading_mode not in MODE_EMAS:
            raise HTTPException(400, f"trading_mode must be one of {list(MODE_EMAS)}")
        if timeframe not in config.ALL_TIMEFRAMES:
            raise HTTPException(400, f"Unsupported timeframe: {timeframe}")
        fees = fees_for(market_type, maker_fee, taker_fee)
        try:
            given = json.loads(settings)
            if not isinstance(given, dict):
                raise ValueError("settings must be an object")
            unknown = set(given) - set(STRATEGIES)
            if unknown:
                raise ValueError(f"unknown strategy: {sorted(unknown)[0]}")
            checked = {kind: parse_params(kind, given.get(kind), trading_mode) for kind in STRATEGIES}
        except (ValueError, json.JSONDecodeError) as error:
            raise HTTPException(400, f"settings: {error}")
        service = await get_service(market_type)

        async def coins():
            return [(m.symbol, m.base) for m in await service.top_markets(config.SCANNER_COINS)]

        async def candles(symbol):
            return await history.get(
                (market_type, symbol, timeframe),
                lambda limit, before: service.fetch_candles(symbol, timeframe, limit, before=before),
            )

        key = Scanner.key(market_type, timeframe, trading_mode, checked, fees)
        current = scanner.get_or_start(
            key, timeframe, lambda job: run_scan(job, coins, candles, timeframe, trading_mode, checked, fees))
        return {"marketType": market_type, "timeframe": timeframe, **current.public()}

    @app.get("/api/markets")
    async def markets(market_type: str = "spot", query: str = ""):
        service = await get_service(market_type)
        try:
            if query.strip():
                infos = await service.search_markets(query)
            else:
                infos = await service.top_markets()
        except MarketDataError as error:
            raise HTTPException(400, str(error))
        except Exception as error:
            raise HTTPException(502, f"Exchange request failed: {error}")
        return {"marketType": market_type, "markets": [info.to_dict() for info in infos]}

    @app.get("/api/candles")
    async def candles(
        symbol: str,
        timeframe: str,
        market_type: str = "spot",
        limit: int = Query(config.DEFAULT_CANDLE_LIMIT),
        before: int | None = None,
    ):
        service = await get_service(market_type)
        try:
            rows = await service.fetch_candles(symbol, timeframe, limit, before=before)
        except MarketDataError as error:
            raise HTTPException(400, str(error))
        except Exception as error:
            raise HTTPException(502, f"Exchange request failed: {error}")
        return {"symbol": symbol, "timeframe": timeframe, "marketType": market_type, "candles": rows}

    @app.get("/api/analysis")
    async def analysis(
        symbol: str,
        timeframe: str,
        market_type: str = "spot",
        trading_mode: str = "scalping",
        auto: bool = True,
        # The user's indicator list (used when auto is false), as JSON:
        # [{"id": "a", "type": "ema", "params": {"length": 21}}, ...]
        indicators: str = "[]",
    ):
        if trading_mode not in MODE_EMAS:
            raise HTTPException(400, f"trading_mode must be one of {list(MODE_EMAS)}")
        instances = None
        if not auto:
            try:
                instances = parse_instances(json.loads(indicators))
            except (ValueError, json.JSONDecodeError) as error:
                raise HTTPException(400, f"indicators: {error}")
        service = await get_service(market_type)
        try:
            rows = await service.fetch_candles(symbol, timeframe, ANALYSIS_CANDLES)
        except MarketDataError as error:
            raise HTTPException(400, str(error))
        except Exception as error:
            raise HTTPException(502, f"Exchange request failed: {error}")
        result = await asyncio.to_thread(analyze, rows, timeframe, trading_mode, instances)
        return {"symbol": symbol, "timeframe": timeframe, "marketType": market_type, **result}

    @app.websocket("/ws/candles")
    async def live_candles(websocket: WebSocket, symbol: str, timeframe: str, market_type: str = "spot"):
        await websocket.accept()
        try:
            service = await get_service(market_type)
            await service.ensure_symbol(symbol)
            if timeframe not in config.ALL_TIMEFRAMES:
                raise MarketDataError(f"Unsupported timeframe: {timeframe}")
            async for candle in watch_candles(service, symbol, timeframe):
                await websocket.send_json({"type": "candle", "candle": candle})
        except WebSocketDisconnect:
            return  # the user switched coin or closed the app
        except (MarketDataError, HTTPException) as error:
            detail = getattr(error, "detail", None) or str(error)
            await websocket.send_json({"type": "error", "message": detail})
            await websocket.close()
        except Exception as error:
            await websocket.send_json({"type": "error", "message": f"Live updates stopped: {error}"})
            await websocket.close()

    # On the phone the engine also serves the screen (built frontend), so the page and the API share
    # one address: http://127.0.0.1:8765/. Registered last: the /api routes above take precedence.
    web = os.environ.get("TRADING_BOT_WEB")
    if web and os.path.isdir(web):
        from fastapi.staticfiles import StaticFiles
        app.mount("/", StaticFiles(directory=web, html=True), name="web")

    return app


app = create_app()
