#!/usr/bin/env python3
"""Bonney Crypto Carry: a small, patient spot bot for predicted.gg.

Five liquid coins are watched on Kraken's public hourly candles.  A coin
only earns a place in the book while its recent drift is positive, the
three strongest drifts share a modest slice of equity, and a drawdown
brake shrinks (then removes) that slice.  No leverage, no shorting: long
when the tape agrees, flat when it does not.  Standard library only, and
dry-run unless DRY_RUN is exactly "0".  Live orders carry the tag
mf1.<commit8>.<n>; the counter is re-read from the server on start-up so a
restart can never reuse one.
"""

from __future__ import annotations

import http.client
import json
import math
import os
import re
import statistics
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

@dataclass(frozen=True)
class Coin:
    symbol: str        # predicted.gg symbol, e.g. BTC-USD
    kraken_pair: str   # Kraken public pair, e.g. XBTUSD


COINS = (Coin("BTC-USD", "XBTUSD"), Coin("ETH-USD", "ETHUSD"),
         Coin("SOL-USD", "SOLUSD"), Coin("XRP-USD", "XRPUSD"),
         Coin("ADA-USD", "ADAUSD"))

RANK_WEIGHTS = (0.03, 0.02, 0.01)  # equity fraction for 1st/2nd/3rd coin
MAX_PER_COIN, MAX_GROSS = 0.03, 0.12
MAX_SLICE = 0.005          # largest single order, fraction of equity
SLICES_PER_CYCLE = 3       # orders per coin per poll; builds stay gradual
REBALANCE_BAND = 0.0015    # ignore drifts under 0.15% of equity
MIN_ORDER_USD = 1.0
BRAKE_HALF_AT, BRAKE_FLAT_AT = 0.02, 0.04  # drawdown: halve, then flat
SHORT_HOURS, LONG_HOURS = 6, 24
HTTP_TIMEOUT = 15


@dataclass
class Config:
    api_url: str
    api_key: str
    commit8: str
    dry_run: bool
    once: bool
    poll_seconds: float
    state_path: Path
    paper_equity: float
    # filled by from_env below; no defaults, so a typo cannot go live

    @classmethod
    def from_env(cls) -> "Config":
        dry = os.environ.get("DRY_RUN", "1").strip() != "0"
        commit8 = os.environ.get("RACE_COMMIT8", "").strip().lower()
        key = os.environ.get("CT_API_KEY", "").strip()
        if not dry:
            if not key:
                raise SystemExit("live mode needs CT_API_KEY in the environment")
            if not re.fullmatch(r"[0-9a-f]{8}", commit8):
                raise SystemExit("live mode needs RACE_COMMIT8 (8 hex characters)")
        poll = as_float(os.environ.get("POLL_INTERVAL_SEC"), 60.0) or 60.0
        paper = as_float(os.environ.get("PAPER_EQUITY"), 10000.0) or 10000.0
        return cls(
            api_url=os.environ.get("PREDICTED_API_URL", "https://api.predicted.gg").rstrip("/"),
            api_key=key,
            commit8=commit8 or "dryrun00",
            dry_run=dry,
            once=os.environ.get("ONCE", "").strip() == "1",
            poll_seconds=max(5.0, poll),
            state_path=Path(os.environ.get("BOT_STATE", "bot-state.json")),
            paper_equity=max(1.0, paper),
        )


def log(message: str) -> None:
    stamp = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    print(f"[{stamp}] {message}", flush=True)


class HttpError(RuntimeError):
    pass


def http_json(method: str, url: str, *, headers: dict | None = None,
              payload: dict | None = None) -> object:
    final = {"Accept": "application/json", "User-Agent": "bonney-crypto-carry/1.0",
             **(headers or {})}
    body = None
    if payload is not None:
        body = json.dumps(payload).encode("utf-8")
        final["Content-Type"] = "application/json"
    request = urllib.request.Request(url, data=body, headers=final, method=method)
    try:
        with urllib.request.urlopen(request, timeout=HTTP_TIMEOUT) as response:
            raw = response.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as exc:
        try:
            detail = exc.read().decode("utf-8", "replace")[:300]
        except Exception:  # the error body itself can arrive truncated
            detail = "(unreadable error body)"
        raise HttpError(f"{method} {url} -> HTTP {exc.code}: {detail}") from exc
    except (urllib.error.URLError, TimeoutError, OSError,
            http.client.HTTPException) as exc:
        # IncompleteRead lives here: a dropped chunked reply, retryable
        # for reads and a plain refusal for writes.
        raise HttpError(f"{method} {url} failed: {exc}") from exc
    if not raw.strip():
        return {}
    try:
        return json.loads(raw)
    except json.JSONDecodeError as exc:
        raise HttpError(f"{method} {url} returned non-JSON") from exc


def as_float(value: object, default: float = 0.0) -> float:
    try:
        number = float(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return default
    return number if math.isfinite(number) else default


def unwrap(data: object, *keys: str) -> object:
    """Peel one level of {"data": ...} style wrapping, when present."""
    if isinstance(data, dict):
        return next((data[k] for k in keys if k in data), data)
    return data


class Predicted:
    """The four predicted.gg calls this bot needs, nothing more."""

    def __init__(self, config: Config) -> None:
        self.config = config

    def _call(self, method: str, path: str, payload: dict | None = None) -> object:
        headers = {}
        if self.config.api_key:
            headers["Authorization"] = f"Bearer {self.config.api_key}"
        # Reads retry: the API occasionally drops a connection mid-reply.
        # Writes never retry, so an order can never be sent twice blind.
        attempts = 3 if method == "GET" else 1
        for attempt in range(attempts):
            try:
                return http_json(method, self.config.api_url + path,
                                 headers=headers, payload=payload)
            except HttpError:
                if attempt == attempts - 1:
                    raise
                time.sleep(2)
        raise HttpError("unreachable")

    def equity(self) -> float:
        data = unwrap(self._call("GET", "/v1/account"), "account", "data")
        if isinstance(data, dict):
            for key in ("equity", "equity_usd", "total_equity", "balance",
                        "cash_balance", "cash", "net_liquidation_value"):
                if key in data:
                    value = as_float(data[key])
                    if value > 0:
                        return value
        raise HttpError(f"could not find equity in account reply: {str(data)[:200]}")

    def positions(self) -> dict[str, float]:
        """Map of symbol -> held quantity (spot, so never negative here)."""
        data = unwrap(self._call("GET", "/v1/positions"), "items", "positions", "data")
        if isinstance(data, dict):
            data = [{"symbol": k, **(v if isinstance(v, dict) else {"qty": v})}
                    for k, v in data.items()]
        held: dict[str, float] = {}
        for row in data if isinstance(data, list) else []:
            if not isinstance(row, dict):
                continue
            symbol = str(row.get("symbol") or row.get("instrument") or "").upper()
            qty = next((as_float(row[k]) for k in
                        ("qty", "quantity", "size", "amount", "shares") if k in row), 0.0)
            if symbol and qty:
                held[symbol] = held.get(symbol, 0.0) + qty
        return held

    def recent_orders(self, limit: int = 10) -> list[dict]:
        # limit=10 on purpose: larger pages reliably drop the connection,
        # and the newest orders (all the counter sync needs) come first.
        data = unwrap(self._call("GET", f"/v1/orders?limit={limit}"),
                      "items", "orders", "data")
        return [r for r in data if isinstance(r, dict)] if isinstance(data, list) else []

    def place_market(self, symbol: str, side: str, qty: float, tag: str) -> object:
        payload = {"symbol": symbol, "asset_class": "crypto", "side": side,
                   "type": "market", "qty": format_qty(qty),
                   "time_in_force": "day", "client_order_id": tag}
        return self._call("POST", "/v1/orders", payload)


def format_qty(qty: float) -> str:
    """Eight decimals, trailing zeros trimmed, never scientific notation."""
    text = f"{qty:.8f}".rstrip("0").rstrip(".")
    return text or "0"


@dataclass
class Tape:
    coin: Coin
    price: float
    closes: list[float] = field(default_factory=list)

    @property
    def drift(self) -> float:
        """Blended 6h/24h return, damped by hourly volatility so a jumpy
        small coin cannot outrank a steady large one on noise alone."""
        if len(self.closes) <= LONG_HOURS:
            return 0.0
        fast = self.closes[-1] / self.closes[-1 - SHORT_HOURS] - 1.0
        slow = self.closes[-1] / self.closes[-1 - LONG_HOURS] - 1.0
        blended = 0.65 * fast + 0.35 * slow
        hourly = [b / a - 1.0 for a, b in zip(self.closes[-25:], self.closes[-24:])]
        vol = statistics.pstdev(hourly) if len(hourly) > 1 else 0.0
        return blended / (1.0 + 40.0 * vol)


def kraken_result(path: str, params: dict[str, str]) -> dict:
    url = "https://api.kraken.com/0/public/" + path + "?" + urllib.parse.urlencode(params)
    data = http_json("GET", url)
    if not isinstance(data, dict):
        raise HttpError("kraken reply was not an object")
    errors = data.get("error") or []
    if errors:
        raise HttpError(f"kraken error: {errors}")
    result = data.get("result")
    if not isinstance(result, dict) or not result:
        raise HttpError("kraken reply had no result")
    return result


def fetch_tape(coin: Coin) -> Tape:
    """Current price from Ticker, hourly closes from OHLC."""
    ticker = kraken_result("Ticker", {"pair": coin.kraken_pair})
    tick = next(iter(ticker.values()))
    price = as_float(tick.get("c", [0])[0]) if isinstance(tick, dict) else 0.0

    ohlc = kraken_result("OHLC", {"pair": coin.kraken_pair, "interval": "60"})
    candles: list = []
    for key, value in ohlc.items():
        if key != "last" and isinstance(value, list):
            candles = value
            break
    closes = [as_float(row[4]) for row in candles
              if isinstance(row, list) and len(row) > 4 and as_float(row[4]) > 0]
    if candles and time.time() - as_float(candles[-1][0]) > 3 * 3600:
        raise HttpError(f"kraken candles stale for {coin.symbol}")
    if price <= 0 and closes:
        price = closes[-1]
    if price <= 0 or len(closes) <= LONG_HOURS:
        raise HttpError(f"not enough kraken data for {coin.symbol}")
    return Tape(coin=coin, price=price, closes=closes)


def fetch_all_tapes() -> dict[str, Tape]:
    tapes: dict[str, Tape] = {}
    for coin in COINS:
        for attempt in (1, 2):  # one retry: Kraken throttles in bursts
            try:
                tapes[coin.symbol] = fetch_tape(coin)
                break
            except HttpError as exc:
                if attempt == 2:
                    log(f"price fetch skipped {coin.symbol}: {exc}")
                else:
                    time.sleep(2)
    return tapes


@dataclass
class State:
    """Order counter and peak equity, persisted atomically."""
    counter: int = 0
    peak_equity: float = 0.0

    @classmethod
    def load(cls, path: Path) -> "State":
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            raw = {}
        if not isinstance(raw, dict):
            raw = {}
        return cls(counter=max(0, int(as_float(raw.get("counter")))),
                   peak_equity=max(0.0, as_float(raw.get("peak_equity"))))

    def save(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(path.suffix + ".tmp")
        tmp.write_text(json.dumps({"counter": self.counter,
                                   "peak_equity": self.peak_equity}) + "\n",
                       encoding="utf-8")
        os.replace(tmp, path)


def sync_counter(api: Predicted, commit8: str, state: State) -> None:
    """Never reuse a tag: start above the largest one the server has seen."""
    pattern = re.compile(rf"^mf1\.{re.escape(commit8)}\.(\d+)$")
    highest = state.counter
    for order in api.recent_orders(limit=10):
        match = pattern.match(str(order.get("client_order_id") or ""))
        if match:
            highest = max(highest, int(match.group(1)))
    if highest != state.counter:
        log(f"order counter synced from server: {state.counter} -> {highest}")
        state.counter = highest


def brake_factor(equity: float, peak: float) -> float:
    drawdown = 1.0 - equity / peak if peak > 0 else 0.0
    if drawdown >= BRAKE_FLAT_AT:
        return 0.0
    return 0.5 if drawdown >= BRAKE_HALF_AT else 1.0


def target_weights(tapes: dict[str, Tape], factor: float) -> dict[str, float]:
    """Dollar targets per symbol; anything absent has a target of zero."""
    ranked = sorted(tapes.values(), key=lambda t: t.drift, reverse=True)
    targets: dict[str, float] = {}
    gross = 0.0
    for rank, tape in enumerate(ranked[:len(RANK_WEIGHTS)]):
        if tape.drift <= 0 or factor <= 0:
            continue
        weight = min(RANK_WEIGHTS[rank] * factor, MAX_PER_COIN)
        weight = min(weight, max(0.0, MAX_GROSS - gross))
        if weight > 0:
            targets[tape.coin.symbol] = weight
            gross += weight
    return targets


@dataclass
class OrderIntent:
    symbol: str
    side: str
    dollars: float
    qty: float  # dollars / reference price, at plan time


def plan_orders(equity: float, held: dict[str, float],
                tapes: dict[str, Tape], weights: dict[str, float]) -> list[OrderIntent]:
    """Target weights -> sliced market orders, sells before buys so cash
    is freed first; a coin at target zero exits in slices, not one dump."""
    band = max(REBALANCE_BAND * equity, MIN_ORDER_USD)
    slice_cap = max(MAX_SLICE * equity, MIN_ORDER_USD)
    intents: list[OrderIntent] = []

    def add_slices(symbol: str, side: str, dollars: float, price: float,
                   max_qty: float | None = None) -> None:
        remaining = dollars
        for _ in range(SLICES_PER_CYCLE):
            if remaining < MIN_ORDER_USD:
                break
            chunk = min(remaining, slice_cap)
            qty = chunk / price
            if max_qty is not None:
                qty = min(qty, max_qty)
                chunk = qty * price
                max_qty -= qty
            if qty <= 0 or chunk < MIN_ORDER_USD * 0.5:
                break
            intents.append(OrderIntent(symbol, side, chunk, qty))
            remaining -= chunk

    # Exits and trims first.
    for symbol, qty in sorted(held.items()):
        tape = tapes.get(symbol)
        if tape is None or qty <= 0:
            continue
        current = qty * tape.price
        goal = weights.get(symbol, 0.0) * equity
        if current - goal > band or (goal == 0.0 and current >= MIN_ORDER_USD):
            add_slices(symbol, "sell", current - goal, tape.price, max_qty=qty)

    # Then builds toward target.
    for symbol, weight in sorted(weights.items(), key=lambda kv: -kv[1]):
        tape = tapes.get(symbol)
        if tape is None:
            continue
        current = held.get(symbol, 0.0) * tape.price
        goal = weight * equity
        if goal - current > band:
            add_slices(symbol, "buy", goal - current, tape.price)
    return intents


def run_cycle(config: Config, api: Predicted, state: State) -> None:
    tapes = fetch_all_tapes()
    if not tapes:
        log("no prices available this cycle; holding still")
        return

    if config.dry_run and not config.api_key:
        equity, held = config.paper_equity, {}
    else:
        equity = api.equity()
        held = api.positions()

    if equity > state.peak_equity:
        state.peak_equity = equity
    factor = brake_factor(equity, state.peak_equity)
    weights = target_weights(tapes, factor)
    intents = plan_orders(equity, held, tapes, weights)

    drift_text = " ".join(
        f"{symbol}:{tapes[symbol].drift * 100:+.2f}%"
        for symbol in sorted(tapes))
    held_text = " ".join(f"{s}={q:g}" for s, q in sorted(held.items()) if q) or "flat"
    log(f"equity=${equity:,.2f} peak=${state.peak_equity:,.2f} brake={factor:g} "
        f"held[{held_text}] drift[{drift_text}] "
        f"targets[{', '.join(f'{s}={w:.1%}' for s, w in weights.items()) or 'none'}]")

    if not intents:
        log("no orders: book already inside the rebalance band")
        state.save(config.state_path)
        return

    for intent in intents:
        state.counter += 1
        tag = f"mf1.{config.commit8}.{state.counter}"
        if config.dry_run:
            log(f"DRY {intent.side} {intent.symbol} ${intent.dollars:,.2f} "
                f"qty={format_qty(intent.qty)} tag={tag}")
            continue
        try:
            reply = api.place_market(intent.symbol, intent.side, intent.qty, tag)
        except HttpError as exc:
            log(f"order refused {intent.side} {intent.symbol} tag={tag}: {exc}")
            continue
        status = ""
        if isinstance(reply, dict):
            inner = unwrap(reply, "order", "data")
            if isinstance(inner, dict):
                status = str(inner.get("status") or inner.get("id") or "")
        log(f"LIVE {intent.side} {intent.symbol} ${intent.dollars:,.2f} "
            f"qty={format_qty(intent.qty)} tag={tag} {status}".rstrip())
        state.save(config.state_path)  # persist the counter after every order
    state.save(config.state_path)


def main(argv: list[str] | None = None) -> int:
    config = Config.from_env()
    api = Predicted(config)
    state = State.load(config.state_path)
    mode = "DRY-RUN" if config.dry_run else "LIVE"
    log(f"bonney crypto carry starting: mode={mode} commit={config.commit8} "
        f"poll={config.poll_seconds:g}s state={config.state_path}")

    if not config.dry_run or config.api_key:
        for attempt in range(10 if not config.dry_run else 1):
            try:
                sync_counter(api, config.commit8, state)
                state.save(config.state_path)
                break
            except HttpError as exc:
                if config.dry_run:
                    log(f"counter sync skipped in dry-run: {exc}")
                    break
                log(f"counter sync attempt {attempt + 1} failed: {exc}")
                time.sleep(10)
        else:
            log("counter sync never succeeded; refusing to trade blind")
            return 1

    while True:
        try:
            run_cycle(config, api, state)
        except HttpError as exc:
            log(f"cycle error: {exc}")
        except Exception as exc:  # keep the bot alive through surprises
            log(f"unexpected cycle error: {type(exc).__name__}: {exc}")
        if config.once:
            return 0
        time.sleep(config.poll_seconds)


if __name__ == "__main__":
    sys.exit(main())
