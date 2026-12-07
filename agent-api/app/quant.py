"""Sam Trader Quantitative Factor & Anti-Liquidation Gatekeeper Engine.

Computes deterministic price anchors (ATR, Swing S/R, EMA/SMA, RSI), aggregates
live Smart Money + CoinGlass + Whale + Macro/Earnings snapshots, and enforces
hard anti-liquidation rules tailored to 100x Cross-Margin execution BEFORE
invoking DeepSeek.
"""
from __future__ import annotations

import json
import math
import re
import time
import urllib.error
import urllib.request
from datetime import UTC, datetime
from pathlib import Path
from typing import Any


BINANCE_ORIGIN = "https://data-api.binance.vision"
BINANCE_FAPI_ORIGIN = "https://fapi.binance.com"
HYPERLIQUID_INFO_URL = "https://api.hyperliquid.xyz/info"
YAHOO_ORIGIN = "https://query1.finance.yahoo.com"
USER_AGENT = "Mozilla/5.0 (X11; Linux aarch64) SamTraderRiskAgent/1.0"

ROUND_TRIP_FEE_PCT = 0.12  # ~0.05% taker x2 + slippage buffer
CROSS_MAINT_MARGIN_PCT = 0.50  # ~0.5% maintenance margin on 100x


def safe_float(val: Any, default: float | None = None) -> float | None:
    try:
        num = float(val)
        return num if math.isfinite(num) else default
    except (TypeError, ValueError):
        return default


def iso_now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds").replace("+00:00", "Z")


def http_get_json(url: str, timeout: float = 6.5) -> Any:
    req = urllib.request.Request(
        url,
        headers={"User-Agent": USER_AGENT, "Accept": "application/json"},
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read(2 * 1024 * 1024).decode("utf-8"))


def http_post_json(url: str, payload: dict[str, Any], timeout: float = 6.5) -> Any:
    raw = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=raw,
        method="POST",
        headers={"User-Agent": USER_AGENT, "Content-Type": "application/json", "Accept": "application/json"},
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read(2 * 1024 * 1024).decode("utf-8"))


def read_snapshot(runtime_dir: Path, filename: str, max_age_sec: float | None = None) -> dict[str, Any]:
    path = runtime_dir / filename
    if not path.is_file() or path.is_symlink():
        return {}
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(doc, dict) or not isinstance(doc.get("data"), dict):
            return {}
        if max_age_sec is not None:
            meta = doc.get("meta") if isinstance(doc.get("meta"), dict) else {}
            gen_ts = meta.get("generatedTs")
            if not isinstance(gen_ts, (int, float)) or (time.time() - float(gen_ts)) > max_age_sec:
                return {}
        data = doc["data"]
        if data.get("available") is False:
            return {}
        return data
    except (OSError, ValueError):
        return {}


def normalize_symbol(raw: str) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9]", "", raw.upper().strip())
    for suffix in ("USDTPERP", "USDT", "BUSD", "PERP", "USD"):
        if cleaned.endswith(suffix) and len(cleaned) > len(suffix) + 1:
            cleaned = cleaned[: -len(suffix)]
            break
    return cleaned[:12] or "BTC"


def fetch_binance_klines(symbol: str, interval: str, limit: int = 120) -> list[dict[str, float]]:
    pair = f"{symbol}USDT"
    for origin, path in (
        (BINANCE_ORIGIN, f"/api/v3/klines?symbol={pair}&interval={interval}&limit={limit}"),
        (BINANCE_FAPI_ORIGIN, f"/fapi/v1/klines?symbol={pair}&interval={interval}&limit={limit}"),
    ):
        try:
            rows = http_get_json(f"{origin}{path}", timeout=5.5)
            if not isinstance(rows, list) or len(rows) < 10:
                continue
            out: list[dict[str, float]] = []
            for k in rows:
                if not isinstance(k, list) or len(k) < 6:
                    continue
                o, h, l, c, v = (
                    safe_float(k[1]),
                    safe_float(k[2]),
                    safe_float(k[3]),
                    safe_float(k[4]),
                    safe_float(k[5], 0.0),
                )
                if None in (o, h, l, c) or (c or 0) <= 0:
                    continue
                out.append(
                    {
                        "ts": int(k[0]) // 1000,
                        "open": float(o),  # type: ignore[arg-type]
                        "high": float(h),  # type: ignore[arg-type]
                        "low": float(l),  # type: ignore[arg-type]
                        "close": float(c),  # type: ignore[arg-type]
                        "volume": float(v or 0.0),
                    }
                )
            if len(out) >= 10:
                return out
        except Exception:
            continue
    return []


def fetch_hyperliquid_klines(symbol: str, interval: str, lookback_hours: int) -> list[dict[str, float]]:
    now_ms = int(time.time() * 1000)
    start_ms = now_ms - lookback_hours * 3600 * 1000
    try:
        rows = http_post_json(
            HYPERLIQUID_INFO_URL,
            {"type": "candleSnapshot", "req": {"coin": symbol, "interval": interval, "startTime": start_ms, "endTime": now_ms}},
            timeout=6.0,
        )
        if not isinstance(rows, list):
            return []
        out: list[dict[str, float]] = []
        for r in rows:
            if not isinstance(r, dict):
                continue
            o, h, l, c, v = (
                safe_float(r.get("o")),
                safe_float(r.get("h")),
                safe_float(r.get("l")),
                safe_float(r.get("c")),
                safe_float(r.get("v"), 0.0),
            )
            t = r.get("t")
            if None in (o, h, l, c) or t is None or (c or 0) <= 0:
                continue
            out.append(
                {
                    "ts": int(t) // 1000,
                    "open": float(o),  # type: ignore[arg-type]
                    "high": float(h),  # type: ignore[arg-type]
                    "low": float(l),  # type: ignore[arg-type]
                    "close": float(c),  # type: ignore[arg-type]
                    "volume": float(v or 0.0),
                }
            )
        return out
    except Exception:
        return []


def fetch_yahoo_klines(symbol: str, rng: str, interval: str) -> list[dict[str, float]]:
    url = f"{YAHOO_ORIGIN}/v8/finance/chart/{symbol}?range={rng}&interval={interval}"
    try:
        doc = http_get_json(url, timeout=6.5)
        results = (doc.get("chart") or {}).get("result") or []
        if not results:
            return []
        res = results[0]
        timestamps = res.get("timestamp") or []
        quotes = ((res.get("indicators") or {}).get("quote") or [{}])[0]
        opens = quotes.get("open") or []
        highs = quotes.get("high") or []
        lows = quotes.get("low") or []
        closes = quotes.get("close") or []
        vols = quotes.get("volume") or []
        out: list[dict[str, float]] = []
        for idx, ts in enumerate(timestamps):
            if ts is None:
                continue
            o = safe_float(opens[idx] if idx < len(opens) else None)
            h = safe_float(highs[idx] if idx < len(highs) else None)
            l = safe_float(lows[idx] if idx < len(lows) else None)
            c = safe_float(closes[idx] if idx < len(closes) else None)
            v = safe_float(vols[idx] if idx < len(vols) else None, 0.0)
            if None in (o, h, l, c) or (c or 0) <= 0:
                continue
            out.append(
                {
                    "ts": int(ts),
                    "open": float(o),  # type: ignore[arg-type]
                    "high": float(max(h, o, c)),  # type: ignore[arg-type]
                    "low": float(min(l, o, c)),  # type: ignore[arg-type]
                    "close": float(c),  # type: ignore[arg-type]
                    "volume": float(v or 0.0),
                }
            )
        return out
    except Exception:
        return []


def calc_sma(values: list[float], period: int) -> float | None:
    if len(values) < period or period <= 0:
        return None
    return sum(values[-period:]) / float(period)


def calc_ema(values: list[float], period: int) -> float | None:
    if len(values) < period or period <= 0:
        return None
    k = 2.0 / (period + 1.0)
    ema = sum(values[:period]) / float(period)
    for val in values[period:]:
        ema = val * k + ema * (1.0 - k)
    return ema


def calc_rsi(closes: list[float], period: int = 14) -> float | None:
    if len(closes) < period + 1:
        return None
    gains: list[float] = []
    losses: list[float] = []
    for i in range(1, len(closes)):
        d = closes[i] - closes[i - 1]
        gains.append(max(0.0, d))
        losses.append(max(0.0, -d))
    avg_g = sum(gains[:period]) / period
    avg_l = sum(losses[:period]) / period
    for i in range(period, len(gains)):
        avg_g = (avg_g * (period - 1) + gains[i]) / period
        avg_l = (avg_l * (period - 1) + losses[i]) / period
    if avg_l == 0:
        return 100.0
    rs = avg_g / avg_l
    return round(100.0 - (100.0 / (1.0 + rs)), 2)


def calc_atr(bars: list[dict[str, float]], period: int = 14) -> float | None:
    if len(bars) < period + 1:
        return None
    trs: list[float] = []
    for i in range(1, len(bars)):
        h = bars[i]["high"]
        l = bars[i]["low"]
        pc = bars[i - 1]["close"]
        trs.append(max(h - l, abs(h - pc), abs(l - pc)))
    atr = sum(trs[:period]) / period
    for tr in trs[period:]:
        atr = (atr * (period - 1) + tr) / period
    return atr


def find_swing_levels(
    bars_1h: list[dict[str, float]],
    bars_4h: list[dict[str, float]],
    price: float,
    atr_1h: float,
) -> dict[str, float]:
    """Identify structural S1/S2 supports below price and R1/R2 resistances above price."""
    pivots_low: list[float] = []
    pivots_high: list[float] = []

    recent_1h = bars_1h[-72:] if len(bars_1h) >= 10 else bars_1h
    for i in range(2, len(recent_1h) - 2):
        lo = recent_1h[i]["low"]
        hi = recent_1h[i]["high"]
        if lo <= recent_1h[i - 1]["low"] and lo <= recent_1h[i - 2]["low"] and lo <= recent_1h[i + 1]["low"] and lo <= recent_1h[i + 2]["low"]:
            pivots_low.append(lo)
        if hi >= recent_1h[i - 1]["high"] and hi >= recent_1h[i - 2]["high"] and hi >= recent_1h[i + 1]["high"] and hi >= recent_1h[i + 2]["high"]:
            pivots_high.append(hi)

    recent_4h = bars_4h[-60:] if len(bars_4h) >= 8 else bars_4h
    for i in range(1, len(recent_4h) - 1):
        lo = recent_4h[i]["low"]
        hi = recent_4h[i]["high"]
        if lo <= recent_4h[i - 1]["low"] and lo <= recent_4h[i + 1]["low"]:
            pivots_low.append(lo)
        if hi >= recent_4h[i - 1]["high"] and hi >= recent_4h[i + 1]["high"]:
            pivots_high.append(hi)

    min_gap = max(atr_1h * 0.45, price * 0.004)
    supports = sorted([p for p in pivots_low if p <= price - min_gap * 0.5], reverse=True)
    resistances = sorted([p for p in pivots_high if p >= price + min_gap * 0.5])

    # Cluster nearby levels so S2/R2 are distinct structural zones
    dedup_sup: list[float] = []
    for s in supports:
        if not dedup_sup or abs(dedup_sup[-1] - s) >= atr_1h * 0.85:
            dedup_sup.append(s)
    dedup_res: list[float] = []
    for r in resistances:
        if not dedup_res or abs(r - dedup_res[-1]) >= atr_1h * 0.85:
            dedup_res.append(r)

    s1 = dedup_sup[0] if len(dedup_sup) >= 1 else price - atr_1h * 1.6
    s2 = dedup_sup[1] if len(dedup_sup) >= 2 else min(s1 - atr_1h * 1.8, (min(b["low"] for b in recent_1h) if recent_1h else price * 0.95))
    r1 = dedup_res[0] if len(dedup_res) >= 1 else price + atr_1h * 1.6
    r2 = dedup_res[1] if len(dedup_res) >= 2 else max(r1 + atr_1h * 1.8, (max(b["high"] for b in recent_1h) if recent_1h else price * 1.05))

    return {
        "s1": round_px(s1),
        "s2": round_px(s2),
        "r1": round_px(r1),
        "r2": round_px(r2),
    }


def round_px(val: float | None) -> float:
    if val is None or not math.isfinite(val):
        return 0.0
    av = abs(val)
    if av >= 1000:
        return round(val, 2)
    if av >= 10:
        return round(val, 3)
    if av >= 1:
        return round(val, 4)
    return round(val, 6)


def compute_cross_100x_liq_price(entry_price: float, side: str, slider_pct: float) -> float:
    """Calculate approximate 100x Cross-Margin total-account liquidation price.

    On 100x Cross Margin, slider_pct% of wallet (e.g. 5%) creates a notional position
    equal to `slider_pct` times total wallet equity (`5% * 100 = 5.0x` effective leverage).
    Total wallet equity reaches maintenance margin (~0.5% of notional) when price moves
    `(1 / effective_lev) - 0.005` against the position.
    """
    eff_lev = max(0.1, float(slider_pct))  # 1% slider at 100x = 1.0x effective account leverage!
    wipeout_move_frac = max(0.004, (1.0 / eff_lev) - (CROSS_MAINT_MARGIN_PCT / 100.0) - 0.001)
    if side == "long":
        return round_px(max(0.0, entry_price * (1.0 - wipeout_move_frac)))
    return round_px(entry_price * (1.0 + wipeout_move_frac))


def build_quant_context_and_gate(
    runtime_dir: Path,
    symbol_raw: str,
    requested_side: str = "auto",  # "long" | "short" | "auto"
    mode: str = "new_trade",  # "new_trade" | "position_rescue"
    capital_usd: float = 1000.0,
    max_risk_pct: float = 2.0,
    habit_slider_pct: float = 5.0,
    position_entry_price: float | None = None,
    position_side: str = "long",
    position_slider_pct: float = 5.0,
) -> dict[str, Any]:
    sym = normalize_symbol(symbol_raw)
    max_risk_pct = max(0.5, min(3.5, float(max_risk_pct)))
    capital_usd = max(50.0, float(capital_usd))
    habit_slider_pct = max(0.5, min(50.0, float(habit_slider_pct)))

    # Load live read-only snapshots from tmpfs
    eq_snap = read_snapshot(runtime_dir, "equities.json")
    opp_snap = read_snapshot(runtime_dir, "opportunities.json")
    whales_snap = read_snapshot(runtime_dir, "whales.json")
    tape_snap = read_snapshot(runtime_dir, "tape_pool.json")
    traders_snap = read_snapshot(runtime_dir, "traders.json")
    intel_snap = read_snapshot(runtime_dir, "intel.json")
    tt_snap = read_snapshot(runtime_dir, "timetable.json")
    myrisk_snap = read_snapshot(runtime_dir, "myrisk.json", max_age_sec=90.0)

    eq_items = {str(i.get("symbol", "")).upper(): i for i in (eq_snap.get("items") or [])}
    is_us_equity = sym in eq_items

    bars_15m: list[dict[str, float]] = []
    bars_1h: list[dict[str, float]] = []
    bars_4h: list[dict[str, float]] = []
    bars_1d: list[dict[str, float]] = []
    market_type = "us_equity" if is_us_equity else "crypto"
    data_source = "yahoo_finance" if is_us_equity else "binance"

    if is_us_equity:
        bars_15m = fetch_yahoo_klines(sym, "5d", "15m")
        bars_1h = fetch_yahoo_klines(sym, "60d", "1h")
        bars_1d = fetch_yahoo_klines(sym, "6mo", "1d")
        # Synthesize 4h from 1h if available
        for idx in range(0, len(bars_1h), 4):
            chunk = bars_1h[idx : idx + 4]
            if chunk:
                bars_4h.append(
                    {
                        "ts": chunk[0]["ts"],
                        "open": chunk[0]["open"],
                        "high": max(c["high"] for c in chunk),
                        "low": min(c["low"] for c in chunk),
                        "close": chunk[-1]["close"],
                        "volume": sum(c["volume"] for c in chunk),
                    }
                )
    else:
        bars_15m = fetch_binance_klines(sym, "15m", 96)
        bars_1h = fetch_binance_klines(sym, "1h", 140)
        bars_4h = fetch_binance_klines(sym, "4h", 90)
        bars_1d = fetch_binance_klines(sym, "1d", 90)
        if not bars_1h:
            bars_15m = fetch_hyperliquid_klines(sym, "15m", 36)
            bars_1h = fetch_hyperliquid_klines(sym, "1h", 160)
            bars_4h = fetch_hyperliquid_klines(sym, "4h", 360)
            bars_1d = fetch_hyperliquid_klines(sym, "1d", 24 * 60)
            if bars_1h:
                data_source = "hyperliquid"
        if not bars_1h:
            # Try Yahoo as final fallback if user typed an unknown US stock ticker (e.g. PLTR, BABA)
            yh_1h = fetch_yahoo_klines(sym, "60d", "1h")
            yh_1d = fetch_yahoo_klines(sym, "6mo", "1d")
            if yh_1h or yh_1d:
                market_type = "us_equity"
                data_source = "yahoo_finance"
                bars_15m = fetch_yahoo_klines(sym, "5d", "15m")
                bars_1h = yh_1h
                bars_1d = yh_1d

    # Fallback price from snapshots if live klines failed
    opp_coins = {str(c.get("symbol", "")).upper(): c for c in (opp_snap.get("coins") or [])}
    coin_card = opp_coins.get(sym)
    eq_card = eq_items.get(sym)

    price = (
        bars_15m[-1]["close"]
        if bars_15m
        else bars_1h[-1]["close"]
        if bars_1h
        else bars_1d[-1]["close"]
        if bars_1d
        else safe_float(coin_card.get("price") if coin_card else None)
        or safe_float(eq_card.get("price") if eq_card else None)
    )
    if not price or price <= 0:
        raise ValueError(f"无法获取标的 {sym} 的实时行情，请确认代码是否正确（如 BTC、ETH、SOL、HYPE、NVDA、ANT）。")

    closes_15m = [b["close"] for b in bars_15m]
    closes_1h = [b["close"] for b in bars_1h]
    closes_4h = [b["close"] for b in bars_4h]
    closes_1d = [b["close"] for b in bars_1d]

    atr_1h = calc_atr(bars_1h, 14) or (price * 0.015)
    atr_4h = calc_atr(bars_4h, 14) or (atr_1h * 2.0)
    atr_1h_pct = round((atr_1h / price) * 100.0, 2)

    ema20_1h = calc_ema(closes_1h, 20) or price
    sma50_1h = calc_sma(closes_1h, 50) or ema20_1h
    ema20_4h = calc_ema(closes_4h, 20) or price
    sma20_1d = calc_sma(closes_1d, 20) or (safe_float(eq_card.get("sma20")) if eq_card else price)
    sma50_1d = calc_sma(closes_1d, 50) or (safe_float(eq_card.get("sma50")) if eq_card else price)

    rsi_15m = calc_rsi(closes_15m, 14)
    rsi_1h = calc_rsi(closes_1h, 14)
    rsi_4h = calc_rsi(closes_4h, 14)
    rsi_1d = calc_rsi(closes_1d, 14) or (safe_float(eq_card.get("rsi14")) if eq_card else None)

    chg_24h = (
        round(((price / closes_1h[-25]) - 1.0) * 100.0, 2)
        if len(closes_1h) >= 25 and closes_1h[-25] > 0
        else round(((price / closes_1d[-2]) - 1.0) * 100.0, 2)
        if len(closes_1d) >= 2 and closes_1d[-2] > 0
        else safe_float(eq_card.get("change1dPct") if eq_card else None)
    )

    swings = find_swing_levels(bars_1h, bars_4h, price, atr_1h)

    # --- Aggregate 5 Multi-Source Factor Dimensions ---
    # 1. Multi-Timeframe Technical Trend Score (-2 to +2)
    bull_pts = 0
    bear_pts = 0
    if price > ema20_1h:
        bull_pts += 1
    else:
        bear_pts += 1
    if ema20_1h > sma50_1h:
        bull_pts += 1
    else:
        bear_pts += 1
    if price > ema20_4h:
        bull_pts += 1
    else:
        bear_pts += 1
    if sma20_1d and price > sma20_1d:
        bull_pts += 1
    else:
        bear_pts += 1

    tech_bias = "bullish" if bull_pts >= 3 else "bearish" if bear_pts >= 3 else "mixed"

    # 2. Smart Money 6-Dim Score & Derivatives
    sm_score = coin_card.get("score") if coin_card else None
    deriv = coin_card.get("derivatives") if coin_card else None

    # 3. Hyperliquid Whales + WS Tape + Copy Traders
    whale_consensus = next(
        (c for c in (whales_snap.get("consensus") or []) if str(c.get("coin", "")).upper() == sym),
        None,
    )
    whale_positions_for_sym: list[dict[str, Any]] = []
    for w in whales_snap.get("whales") or []:
        for p in w.get("positions") or []:
            p_coin = str(p.get("coin", "")).split(":")[-1].upper()
            if p_coin == sym:
                whale_positions_for_sym.append(
                    {
                        "alias": w.get("alias"),
                        "side": p.get("side"),
                        "notionalUsd": p.get("notionalUsd"),
                        "entryPx": p.get("entryPx"),
                        "leverage": p.get("leverage"),
                    }
                )
    tape_coin = next((t for t in (tape_snap.get("byCoin") or []) if str(t.get("coin", "")).upper() == sym), None)
    recent_tape_flows = [
        f for f in (tape_snap.get("whaleFlow") or []) if str(f.get("coin", "")).upper() == sym
    ][:8]
    trader_positions: list[dict[str, Any]] = []
    for tr in traders_snap.get("okxTraders") or []:
        for pos in tr.get("positions") or []:
            if str(pos.get("instId", "")).upper().startswith(f"{sym}-"):
                trader_positions.append(
                    {
                        "trader": tr.get("alias"),
                        "side": pos.get("side"),
                        "marginUsd": pos.get("marginUsd"),
                        "uplUsd": pos.get("uplUsd"),
                        "avgPx": pos.get("avgPx"),
                    }
                )

    # 4. News / Intel & Upcoming Macro / Earnings Landmines
    now_ts = time.time()
    recent_intel = [
        it
        for it in (intel_snap.get("items") or [])
        if (sym in [str(s).upper() for s in (it.get("symbols") or [])] or it.get("urgent"))
        and (now_ts - (safe_float(it.get("ts"), 0.0) or 0.0)) <= 36 * 3600
    ][:6]
    urgent_recent = [it for it in recent_intel if it.get("urgent") and (now_ts - (safe_float(it.get("ts"), 0.0) or 0.0)) <= 12 * 3600]

    upcoming_catalysts: list[dict[str, Any]] = []
    for hl in tt_snap.get("upcomingHighlights") or []:
        syms_hl = [str(s).upper() for s in (hl.get("symbols") or [])]
        hours_away = safe_float(hl.get("hoursAway"), 999.0) or 999.0
        relevant = (
            hl.get("swimlane") == "macro"
            or sym in syms_hl
            or (market_type == "crypto" and any(x in syms_hl for x in ("BTC", "ETH")))
            or (market_type == "us_equity" and any(x in syms_hl for x in ("SPY", "QQQ")))
        )
        if relevant and -2.0 <= hours_away <= 72.0:
            upcoming_catalysts.append(hl)

    imminent_landmine = next(
        (
            c
            for c in upcoming_catalysts
            if c.get("severity") in ("critical", "high") and 0.0 <= (safe_float(c.get("hoursAway"), 999.0) or 999.0) <= 4.0
        ),
        None,
    )

    # Decide evaluated direction ("long" or "short")
    eval_side = requested_side.lower().strip()
    if eval_side not in ("long", "short"):
        # Auto-pick stronger side from trend + smart-money + whales
        net_dir_score = (bull_pts - bear_pts) * 12.0
        if sm_score and sm_score.get("total"):
            s_val = float(sm_score["total"]) - 50.0
            net_dir_score += s_val if str(sm_score.get("direction")).lower() == "long" else -s_val
        if whale_consensus:
            if whale_consensus.get("bias") == "long":
                net_dir_score += 15.0
            elif whale_consensus.get("bias") == "short":
                net_dir_score -= 15.0
        eval_side = "long" if net_dir_score >= 0 else "short"

    # Build Factor Traffic Lights (green / amber / red) for the evaluated side
    factors: list[dict[str, str]] = []
    alignment_points = 50  # 0..100 composite alignment

    # Factor 1: Multi-TF Trend & RSI Overextension
    if (eval_side == "long" and tech_bias == "bullish") or (eval_side == "short" and tech_bias == "bearish"):
        overext = (eval_side == "long" and (rsi_15m or 50) >= 74) or (eval_side == "short" and (rsi_15m or 50) <= 26)
        if overext:
            factors.append(
                {
                    "key": "trend",
                    "label": "多周期趋势与动量",
                    "status": "amber",
                    "detail": f"大级别顺势 ({tech_bias.upper()})，但 15m RSI={rsi_15m} 短线过热，忌现价追单",
                }
            )
            alignment_points += 8
        else:
            factors.append(
                {
                    "key": "trend",
                    "label": "多周期趋势与动量",
                    "status": "green",
                    "detail": f"1H/4H/1D 多周期方向一致 ({tech_bias.upper()}) · 1H RSI={rsi_1h if rsi_1h is not None else '—'} · 1H ATR={atr_1h_pct}%",
                }
            )
            alignment_points += 18
    elif tech_bias == "mixed":
        factors.append(
            {
                "key": "trend",
                "label": "多周期趋势与动量",
                "status": "amber",
                "detail": f"多周期均线交织震荡 · 1H RSI={rsi_1h if rsi_1h is not None else '—'} · 1H ATR={atr_1h_pct}%",
            }
        )
    else:
        factors.append(
            {
                "key": "trend",
                "label": "多周期趋势与动量",
                "status": "red",
                "detail": f"逆大级别趋势（当前技术面 {tech_bias.upper()}，你试图做{'多' if eval_side == 'long' else '空'}）",
            }
        )
        alignment_points -= 20

    # Factor 2: Smart Money 6-Dim Score / US Equity RS
    if market_type == "crypto":
        if sm_score and sm_score.get("total") is not None:
            sc_total = float(sm_score["total"])
            sc_dir = str(sm_score.get("direction", "")).lower()
            same_dir = sc_dir == eval_side
            if same_dir and sc_total >= 68:
                factors.append(
                    {
                        "key": "quant_score",
                        "label": "Smart Money 六维评分",
                        "status": "green",
                        "detail": f"同向 {sc_dir.upper()} · 总分 {sc_total:.1f} ({sm_score.get('verdict')})",
                    }
                )
                alignment_points += 16
            elif not same_dir and sc_total >= 65:
                factors.append(
                    {
                        "key": "quant_score",
                        "label": "Smart Money 六维评分",
                        "status": "red",
                        "detail": f"与六维高分方向相反（模型倾向 {sc_dir.upper()} {sc_total:.1f} 分）",
                    }
                )
                alignment_points -= 18
            else:
                factors.append(
                    {
                        "key": "quant_score",
                        "label": "Smart Money 六维评分",
                        "status": "amber",
                        "detail": f"评分中性 {sc_total:.1f} ({sc_dir.upper()} · {sm_score.get('verdict')})",
                    }
                )
        else:
            factors.append(
                {
                    "key": "quant_score",
                    "label": "Smart Money 六维评分",
                    "status": "amber",
                    "detail": f"{sym} 不在 8 大核心衍生品池，仅依据多周期 K 线与全市场情绪评估",
                }
            )
    else:
        rs_spy = safe_float(eq_card.get("rsVsSpy20dPct")) if eq_card else None
        corr_btc = safe_float(eq_card.get("corrBtc30d")) if eq_card else None
        if rs_spy is not None:
            good_rs = (eval_side == "long" and rs_spy >= 1.5) or (eval_side == "short" and rs_spy <= -1.5)
            bad_rs = (eval_side == "long" and rs_spy <= -3.0) or (eval_side == "short" and rs_spy >= 3.0)
            factors.append(
                {
                    "key": "quant_score",
                    "label": "美股相对强弱 & BTC 联动",
                    "status": "green" if good_rs else "red" if bad_rs else "amber",
                    "detail": f"20D 相对 SPY 强弱 {rs_spy:+.2f}% · 30D BTC 相关性 {corr_btc if corr_btc is not None else '—'}",
                }
            )
            alignment_points += 12 if good_rs else (-12 if bad_rs else 0)

    # Factor 3: Derivatives Funding / CVD / Liquidations
    if deriv:
        fb = safe_float(deriv.get("fundingBinance"), 0.0) or 0.0
        cvd_d = safe_float(deriv.get("cvdDelta"), 0.0) or 0.0
        oi_u = safe_float(deriv.get("oiUsd"), 0.0) or 0.0
        crowded_against = (eval_side == "long" and fb > 0.03) or (eval_side == "short" and fb < -0.025)
        cvd_aligned = (eval_side == "long" and cvd_d > 0) or (eval_side == "short" and cvd_d < 0)
        if crowded_against:
            factors.append(
                {
                    "key": "derivatives",
                    "label": "衍生品费率 / CVD / OI",
                    "status": "red",
                    "detail": f"资金费率拥挤 ({fb:+.4f}%) · CVD净差 {cvd_d:+,.0f} · OI ${oi_u/1e8:.2f}亿",
                }
            )
            alignment_points -= 10
        elif cvd_aligned:
            factors.append(
                {
                    "key": "derivatives",
                    "label": "衍生品费率 / CVD / OI",
                    "status": "green",
                    "detail": f"主动资金同向 (CVD {cvd_d:+,.0f}) · 费率健康 ({fb:+.4f}%) · OI ${oi_u/1e8:.2f}亿",
                }
            )
            alignment_points += 10
        else:
            factors.append(
                {
                    "key": "derivatives",
                    "label": "衍生品费率 / CVD / OI",
                    "status": "amber",
                    "detail": f"主动买卖分歧 (CVD {cvd_d:+,.0f}) · 费率 {fb:+.4f}% · OI ${oi_u/1e8:.2f}亿",
                }
            )
    else:
        vol20 = safe_float(eq_card.get("volatility20dPct")) if eq_card else None
        vr = safe_float(eq_card.get("volumeRatio20d")) if eq_card else None
        factors.append(
            {
                "key": "derivatives",
                "label": "波动率与量能结构",
                "status": "amber",
                "detail": f"1H ATR 波动 {atr_1h_pct}%" + (f" · 20D年化波动 {vol20}% · 量比 {vr}x" if vol20 else ""),
            }
        )

    # Factor 4: On-Chain Whales & Copy Traders
    if whale_consensus:
        wb = str(whale_consensus.get("bias"))
        l_usd = safe_float(whale_consensus.get("longNotionalUsd"), 0.0) or 0.0
        s_usd = safe_float(whale_consensus.get("shortNotionalUsd"), 0.0) or 0.0
        if wb == eval_side:
            factors.append(
                {
                    "key": "whales",
                    "label": "链上巨鲸 & 带单员",
                    "status": "green",
                    "detail": f"HL 巨鲸同向偏{'多' if wb == 'long' else '空'}（多 ${l_usd/1e6:.2f}M / 空 ${s_usd/1e6:.2f}M）",
                }
            )
            alignment_points += 14
        elif wb in ("long", "short") and wb != eval_side:
            factors.append(
                {
                    "key": "whales",
                    "label": "链上巨鲸 & 带单员",
                    "status": "red",
                    "detail": f"逆巨鲸主仓位（巨鲸当前偏{'多' if wb == 'long' else '空'}：多 ${l_usd/1e6:.2f}M / 空 ${s_usd/1e6:.2f}M）",
                }
            )
            alignment_points -= 15
        else:
            factors.append(
                {
                    "key": "whales",
                    "label": "链上巨鲸 & 带单员",
                    "status": "amber",
                    "detail": f"巨鲸多空分歧（多 ${l_usd/1e6:.2f}M / 空 ${s_usd/1e6:.2f}M）",
                }
            )
    else:
        factors.append(
            {
                "key": "whales",
                "label": "链上巨鲸 & 聪明钱",
                "status": "amber",
                "detail": "当前 5 大跟踪巨鲸在该标的上无显著 ≥$100K 集中敞口",
            }
        )

    # Factor 5: Macro / Earnings Landmine & Urgent Intel
    if imminent_landmine:
        factors.append(
            {
                "key": "catalyst",
                "label": "宏观 / 财报 / 快讯雷区",
                "status": "red",
                "detail": f"高危雷区：{imminent_landmine.get('title')} 仅剩 {imminent_landmine.get('hoursAway')}h，双向插针风险极高",
            }
        )
        alignment_points -= 30
    elif urgent_recent:
        factors.append(
            {
                "key": "catalyst",
                "label": "宏观 / 财报 / 快讯雷区",
                "status": "amber",
                "detail": f"近 12h 有 {len(urgent_recent)} 条紧急链上快讯，注意突发波动放大",
            }
        )
        alignment_points -= 8
    elif upcoming_catalysts:
        nxt = upcoming_catalysts[0]
        factors.append(
            {
                "key": "catalyst",
                "label": "宏观 / 财报 / 快讯雷区",
                "status": "green",
                "detail": f"未来 4h 无重磅雷区（下一事件：{nxt.get('title')} 约 {nxt.get('hoursAway')}h 后）",
            }
        )
        alignment_points += 5
    else:
        factors.append(
            {
                "key": "catalyst",
                "label": "宏观 / 财报 / 快讯雷区",
                "status": "green",
                "detail": "近期无重磅宏观或突发黑天鹅雷区",
            }
        )
        alignment_points += 5

    alignment_score = max(0, min(100, int(round(alignment_points))))

    # --- Quantitative Entry / Stop-Loss / Take-Profit & 100x Cross-Margin Anti-Liquidation Math ---
    s1, s2, r1, r2 = swings["s1"], swings["s2"], swings["r1"], swings["r2"]

    if eval_side == "long":
        # Ideal pullback entry near max(S1, EMA20_1h - 0.35*ATR)
        pullback_anchor = max(s1, min(price - 0.25 * atr_1h, ema20_1h))
        entry_zone_low = round_px(min(pullback_anchor, s1 + 0.2 * atr_1h))
        entry_zone_high = round_px(max(pullback_anchor, s1 + 0.35 * atr_1h))
        limit_entry = round_px((entry_zone_low + entry_zone_high) / 2.0)
        # Hard invalidation stop below S1 with ATR buffer (at least 0.7% or 0.9*ATR away from entry)
        raw_sl = min(s1 - 0.4 * atr_1h, limit_entry - 0.95 * atr_1h)
        min_sl_gap = max(0.0065 * price, 0.85 * atr_1h)
        sl_for_market = round_px(min(raw_sl, price - min_sl_gap))
        sl_for_limit = round_px(min(raw_sl, limit_entry - min_sl_gap * 0.85))
        tp1 = round_px(max(r1, price + 1.4 * atr_1h))
        tp2 = round_px(max(r2, tp1 + 1.5 * atr_1h))

        risk_mkt = max(1e-9, price - sl_for_market)
        reward1_mkt = max(0.0, tp1 - price)
        reward2_mkt = max(0.0, tp2 - price)
        rr_market = round((0.5 * reward1_mkt + 0.5 * reward2_mkt) / risk_mkt, 2)

        risk_lim = max(1e-9, limit_entry - sl_for_limit)
        reward1_lim = max(0.0, tp1 - limit_entry)
        reward2_lim = max(0.0, tp2 - limit_entry)
        rr_limit = round((0.5 * reward1_lim + 0.5 * reward2_lim) / risk_lim, 2)
    else:
        pullback_anchor = min(r1, max(price + 0.25 * atr_1h, ema20_1h))
        entry_zone_low = round_px(min(pullback_anchor, r1 - 0.35 * atr_1h))
        entry_zone_high = round_px(max(pullback_anchor, r1 - 0.2 * atr_1h))
        limit_entry = round_px((entry_zone_low + entry_zone_high) / 2.0)
        raw_sl = max(r1 + 0.4 * atr_1h, limit_entry + 0.95 * atr_1h)
        min_sl_gap = max(0.0065 * price, 0.85 * atr_1h)
        sl_for_market = round_px(max(raw_sl, price + min_sl_gap))
        sl_for_limit = round_px(max(raw_sl, limit_entry + min_sl_gap * 0.85))
        tp1 = round_px(min(s1, price - 1.4 * atr_1h))
        tp2 = round_px(min(s2, tp1 - 1.5 * atr_1h))

        risk_mkt = max(1e-9, sl_for_market - price)
        reward1_mkt = max(0.0, price - tp1)
        reward2_mkt = max(0.0, price - tp2)
        rr_market = round((0.5 * reward1_mkt + 0.5 * reward2_mkt) / risk_mkt, 2)

        risk_lim = max(1e-9, sl_for_limit - limit_entry)
        reward1_lim = max(0.0, limit_entry - tp1)
        reward2_lim = max(0.0, limit_entry - tp2)
        rr_limit = round((0.5 * reward1_lim + 0.5 * reward2_lim) / risk_lim, 2)

    # Determine Verdict & Active Entry/Stop Plan
    veto_reasons: list[str] = []
    okx_summary = myrisk_snap.get("summary") if isinstance(myrisk_snap, dict) else None
    if mode == "new_trade" and isinstance(okx_summary, dict):
        cur_eff_lev = safe_float(okx_summary.get("effectiveAccountLeverage"), 0.0) or 0.0
        naked_cnt = int(okx_summary.get("nakedWithoutStopCount") or 0)
        if naked_cnt > 0:
            veto_reasons.append(f"你的 OKX 实盘当前有 {naked_cnt} 笔持仓未挂止损委托单（裸奔状态），必须先为现有持仓补挂止损才能评估新单！")
        if cur_eff_lev >= 3.0:
            veto_reasons.append(f"你的 OKX 实盘当前全仓杠杆已达 {cur_eff_lev}x（已触及 3.0x 总敞口上限），严禁继续叠加新仓位！")
    if imminent_landmine:
        veto_reasons.append(f"距离高危事件「{imminent_landmine.get('title')}」仅 {imminent_landmine.get('hoursAway')} 小时（<4h 禁开新仓红线）")
    if alignment_score < 42:
        veto_reasons.append(f"多维因子共振得分仅 {alignment_score}/100，当前试图逆趋势/逆聪明钱强行做{'多' if eval_side == 'long' else '空'}")
    if rr_market < 1.8 and rr_limit < 2.0:
        veto_reasons.append(f"上方/下方空间受阻，现价盈亏比 ({rr_market}) 与挂单盈亏比 ({rr_limit}) 均低于 2.0 红线")

    chase_blocked = (
        (eval_side == "long" and ((rsi_15m or 50) >= 72 or price > ema20_1h + 1.1 * atr_1h))
        or (eval_side == "short" and ((rsi_15m or 50) <= 28 or price < ema20_1h - 1.1 * atr_1h))
        or rr_market < 2.0
    )

    if mode == "new_trade":
        if veto_reasons:
            verdict = "NO_TRADE"
            verdict_label = "硬性拦截 · 禁止开仓 (NO-TRADE)"
            verdict_tone = "bad"
            active_entry = limit_entry
            active_sl = sl_for_limit
            active_rr = rr_limit
            can_market_enter = False
        elif chase_blocked:
            verdict = "LIMIT_ONLY"
            verdict_label = f"严禁现价追{'多' if eval_side == 'long' else '空'} · 仅限回踩挂单"
            verdict_tone = "warn"
            active_entry = limit_entry
            active_sl = sl_for_limit
            active_rr = rr_limit
            can_market_enter = False
        else:
            verdict = "ALLOW_MARKET"
            verdict_label = f"允许入场做{'多' if eval_side == 'long' else '空'}（必须同步挂硬止损）"
            verdict_tone = "good"
            active_entry = round_px(price)
            active_sl = sl_for_market
            active_rr = rr_market
            can_market_enter = True
    else:
        # Position Rescue Mode ("已持仓急救诊断 — 专治死撑扛单")
        p_side = position_side.lower().strip() if position_side.lower().strip() in ("long", "short") else eval_side
        eval_side = p_side
        p_entry = float(position_entry_price) if position_entry_price and position_entry_price > 0 else price
        p_slider = max(0.2, float(position_slider_pct))
        price_move_pct = ((price - p_entry) / p_entry) * 100.0 * (1.0 if p_side == "long" else -1.0)
        account_pnl_pct = round(price_move_pct * p_slider, 2)  # 1% slider at 100x = 1x account notional!
        account_pnl_usd = round(capital_usd * (account_pnl_pct / 100.0), 2)
        liq_px = compute_cross_100x_liq_price(p_entry, p_side, p_slider)
        dist_to_liq_pct = round(abs(price - liq_px) / price * 100.0, 2)

        structure_broken = (p_side == "long" and price < s1 - 0.15 * atr_1h) or (p_side == "short" and price > r1 + 0.15 * atr_1h)
        over_loss_redline = account_pnl_pct <= -(max_risk_pct * 1.5)

        active_entry = round_px(p_entry)
        active_sl = round_px(s1 - 0.3 * atr_1h) if p_side == "long" else round_px(r1 + 0.3 * atr_1h)
        active_rr = rr_market
        can_market_enter = False

        if structure_broken or over_loss_redline or dist_to_liq_pct <= 6.0:
            verdict = "RESCUE_CUT_NOW"
            verdict_label = "立即市价止损 / 大幅砍仓（严禁死撑补仓！）"
            verdict_tone = "bad"
            if structure_broken:
                veto_reasons.append(f"关键结构位 {'支撑 S1 ' + str(s1) if p_side == 'long' else '阻力 R1 ' + str(r1)} 已被跌破/突破，死撑逻辑已失效")
            if over_loss_redline:
                veto_reasons.append(f"当前浮亏已伤及全账户 {account_pnl_pct:+.2f}% (${account_pnl_usd:+.2f})，超过单笔红线，严禁继续扛单")
            if dist_to_liq_pct <= 6.0:
                veto_reasons.append(f"距离全账户归零强平价 ${liq_px} 仅剩 {dist_to_liq_pct}%，处于极度高危爆仓边缘！")
        elif account_pnl_pct < 0 or p_slider > 3.0:
            verdict = "RESCUE_REDUCE"
            verdict_label = "趁反抽减仓降险 + 立刻补挂硬止损"
            verdict_tone = "warn"
            veto_reasons.append(f"当前 100x 全仓使用了 {p_slider}% 滑块（等效 {p_slider:.1f}x 全账户杠杆），必须将仓位压回安全上限并补挂硬止损 ${active_sl}")
        else:
            verdict = "RESCUE_HOLD_WITH_SL"
            verdict_label = "浮盈/结构完好 · 立刻上移保本止损持有"
            verdict_tone = "good"

    # Compute 100x Cross-Margin Position Sizing & Habit Comparison
    stop_dist_pct = round(abs(active_entry - active_sl) / max(1e-9, active_entry) * 100.0, 2)
    effective_loss_per_1x_pct = stop_dist_pct + ROUND_TRIP_FEE_PCT
    raw_safe_slider = max_risk_pct / max(0.25, effective_loss_per_1x_pct)
    # Cap at 3.0% on 100x Cross (= 3.0x total account notional) for crypto, 1.0% (= 1x) for US equity
    hard_cap_slider = 1.0 if market_type == "us_equity" else 3.0
    safe_slider_100x_pct = 0.0 if verdict == "NO_TRADE" else round(max(0.2, min(hard_cap_slider, raw_safe_slider)), 2)

    safe_notional_usd = round(capital_usd * safe_slider_100x_pct, 2)
    safe_stop_loss_account_pct = round(safe_slider_100x_pct * effective_loss_per_1x_pct, 2)
    safe_stop_loss_usd = round(capital_usd * (safe_stop_loss_account_pct / 100.0), 2)
    safe_liq_price = compute_cross_100x_liq_price(active_entry, eval_side, max(0.2, safe_slider_100x_pct or 1.0))

    # Contrast with user's habitual 5% x 100x Cross Margin!
    habit_notional_usd = round(capital_usd * habit_slider_pct, 2)
    habit_stop_loss_account_pct = round(habit_slider_pct * effective_loss_per_1x_pct, 2)
    habit_stop_loss_usd = round(capital_usd * (habit_stop_loss_account_pct / 100.0), 2)
    habit_liq_price = compute_cross_100x_liq_price(active_entry, eval_side, habit_slider_pct)

    position_rescue_info = None
    if mode == "position_rescue":
        p_entry_val = float(position_entry_price) if position_entry_price and position_entry_price > 0 else price
        p_move = ((price - p_entry_val) / p_entry_val) * 100.0 * (1.0 if eval_side == "long" else -1.0)
        acct_pnl_pct = round(p_move * position_slider_pct, 2)
        liq_now = compute_cross_100x_liq_price(p_entry_val, eval_side, position_slider_pct)
        position_rescue_info = {
            "side": eval_side,
            "entryPrice": round_px(p_entry_val),
            "slider100xPct": position_slider_pct,
            "effectiveLeverage": round(position_slider_pct, 2),
            "priceMovePct": round(p_move, 2),
            "accountPnlPct": acct_pnl_pct,
            "accountPnlUsd": round(capital_usd * (acct_pnl_pct / 100.0), 2),
            "crossLiqPrice": liq_now,
            "distanceToLiqPct": round(abs(price - liq_now) / price * 100.0, 2),
        }

    return {
        "asOf": iso_now(),
        "symbol": sym,
        "marketType": market_type,
        "dataSource": data_source,
        "mode": mode,
        "requestedSide": requested_side,
        "evaluatedSide": eval_side,
        "price": round_px(price),
        "change24hPct": chg_24h,
        "alignmentScore": alignment_score,
        "verdict": verdict,
        "verdictLabel": verdict_label,
        "verdictTone": verdict_tone,
        "canMarketEnter": can_market_enter,
        "vetoReasons": veto_reasons,
        "levels": {
            "currentPrice": round_px(price),
            "recommendedEntry": active_entry,
            "limitEntryZone": [entry_zone_low, entry_zone_high],
            "hardStopLoss": active_sl,
            "stopDistancePct": stop_dist_pct,
            "tp1": tp1,
            "tp2": tp2,
            "rrAtMarket": rr_market,
            "rrAtLimit": rr_limit,
            "activeRr": active_rr,
            "s1": s1,
            "s2": s2,
            "r1": r1,
            "r2": r2,
        },
        "sizing100xCross": {
            "capitalUsd": capital_usd,
            "maxRiskBudgetPct": max_risk_pct,
            "safeSliderPct": safe_slider_100x_pct,
            "safeEffectiveLeverage": safe_slider_100x_pct,
            "safeNotionalUsd": safe_notional_usd,
            "safeStopAccountLossPct": safe_stop_loss_account_pct,
            "safeStopAccountLossUsd": safe_stop_loss_usd,
            "safeCrossLiqPrice": safe_liq_price,
            "habitSliderPct": habit_slider_pct,
            "habitNotionalUsd": habit_notional_usd,
            "habitStopAccountLossPct": habit_stop_loss_account_pct,
            "habitStopAccountLossUsd": habit_stop_loss_usd,
            "habitCrossLiqPrice": habit_liq_price,
        },
        "positionRescue": position_rescue_info,
        "technicals": {
            "atr1h": round_px(atr_1h),
            "atr1hPct": atr_1h_pct,
            "atr4h": round_px(atr_4h),
            "ema20_1h": round_px(ema20_1h),
            "sma50_1h": round_px(sma50_1h),
            "ema20_4h": round_px(ema20_4h),
            "sma20_1d": round_px(sma20_1d),
            "sma50_1d": round_px(sma50_1d),
            "rsi15m": rsi_15m,
            "rsi1h": rsi_1h,
            "rsi4h": rsi_4h,
            "rsi1d": rsi_1d,
            "techBias": tech_bias,
        },
        "factors": factors,
        "rawEvidence": {
            "smartMoneyScore": sm_score,
            "derivatives": deriv,
            "whaleConsensus": whale_consensus,
            "whalePositions": whale_positions_for_sym[:5],
            "tapeStats": tape_coin,
            "recentWhaleFlows": recent_tape_flows[:5],
            "copyTraders": trader_positions[:5],
            "recentIntel": [
                {"source": i.get("source"), "time": i.get("time"), "urgent": i.get("urgent"), "text": str(i.get("text", ""))[:140]}
                for i in recent_intel[:4]
            ],
            "upcomingCatalysts": upcoming_catalysts[:4],
            "okxLiveAccount": myrisk_snap.get("account") if isinstance(myrisk_snap, dict) else None,
            "okxLivePositions": (myrisk_snap.get("positions") or [])[:6] if isinstance(myrisk_snap, dict) else [],
        },
    }
