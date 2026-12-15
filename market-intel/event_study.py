#!/usr/bin/env python3
"""Sam Trader Phase 3B Quantitative Event Study Engine (Hot SQLite + Cold DuckDB).

Runs on the host as an unprivileged user (pure Python 3.11+ stdlib, zero new containers):
  - Strictly enforces point-in-time hygiene: available_at <= as_of and outcome_time <= as_of.
  - Reads historical events strictly in read-only mode from:
      1. equities.db (calendar_events: Macro CPI/FOMC/NFP/PCE, Earnings, Deribit OpEx)
      2. intel_hot.sqlite (public & commercial hot-plug news items)
      3. wallets.db (x_posts on-chain alerts, large whale fills, large whale ledger moves)
      4. tg-watch/messages.sqlite (public community admin trade-gate alerts)
      5. calib.db (six-dimension score_log >= 65 quantitative signals)
  - Aligns each event against 1h (60-90d) & 1d (180-200d) candles in equities.db across
    all 8 core crypto coins + 26 US watchlist equities.
  - Computes deterministic T+1h, T+4h, T+24h, T+7d returns, MFE, MAE, directional win rate,
    volatility amplification ratio vs 7d pre-event baseline, and medianPeakHours.
  - Precomputes results into /srv/sam-trader/market-intel/data/event_study.sqlite so
    sam-smartmoney-export.service stays well within its AF_UNIX / 25s sandbox budget.
  - Optionally emits an audited Phase 4 staging batch (source=sam_event_study_local)
    for DuckDB archival (news_events + historical_outcomes + instruments + source_state).
"""
from __future__ import annotations

import argparse
import bisect
import collections
import hashlib
import json
import math
import os
import re
import sqlite3
import statistics
import tempfile
import time
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo


BASE_DIR = Path(__file__).resolve().parent
ET_TZ = ZoneInfo("America/New_York")
HKT_TZ = ZoneInfo("Asia/Hong_Kong")
DEFAULT_OUT_DB = BASE_DIR / "data" / "event_study.sqlite"
DEFAULT_EQUITIES_DB = BASE_DIR / "data" / "equities.db"
DEFAULT_INTEL_DB = BASE_DIR / "data" / "intel_hot.sqlite"
DEFAULT_SEC_DB = BASE_DIR / "data" / "sec_edgar.sqlite"
DEFAULT_WATCHLIST = BASE_DIR / "watchlist.json"
DEFAULT_SM_ROOT = Path("/home/sammier/hermes-work/aoying-tracker")
DEFAULT_TG_DB = Path("/home/sammier/hermes-work/tg-watch/messages.sqlite")
DEFAULT_DATA_ROOT = Path("/srv/sam-trader-data")

CORE_CRYPTO = ("BTC", "ETH", "SOL", "HYPE", "ZEC", "DOGE", "SUI", "TRX")
CORE_CRYPTO_SET = frozenset(CORE_CRYPTO)

CATEGORY_META: dict[str, dict[str, Any]] = {
    "MACRO_CPI": {"label": "美国 CPI 通胀", "swimlane": "macro", "leadMin": 120, "defaultDecayMin": 720, "duckdbType": "macro_event"},
    "MACRO_FOMC": {"label": "美联储 FOMC 议息", "swimlane": "macro", "leadMin": 120, "defaultDecayMin": 720, "duckdbType": "macro_event"},
    "MACRO_NFP": {"label": "美国非农就业 NFP", "swimlane": "macro", "leadMin": 120, "defaultDecayMin": 720, "duckdbType": "macro_event"},
    "MACRO_OTHER": {"label": "宏观经济 & 股指交割", "swimlane": "macro", "leadMin": 120, "defaultDecayMin": 720, "duckdbType": "macro_event"},
    "CRYPTO_OPEX": {"label": "Deribit 加密期权交割", "swimlane": "macro", "leadMin": 120, "defaultDecayMin": 240, "duckdbType": "crypto_opex"},
    "EARNINGS": {"label": "美股财报发布", "swimlane": "us_equity", "leadMin": 120, "defaultDecayMin": 1440, "duckdbType": "earnings"},
    "NEWS_EQUITY": {"label": "美股公共快讯", "swimlane": "intel", "leadMin": 0, "defaultDecayMin": 240, "duckdbType": "company_news"},
    "NEWS_CRYPTO": {"label": "加密公共快讯", "swimlane": "intel", "leadMin": 0, "defaultDecayMin": 240, "duckdbType": "industry_news"},
    "NEWS_REGULATION": {"label": "监管 / Fed / SEC 公告", "swimlane": "intel", "leadMin": 0, "defaultDecayMin": 480, "duckdbType": "regulation"},
    "NEWS_SECURITY": {"label": "安全风险 / 黑客告警", "swimlane": "intel", "leadMin": 0, "defaultDecayMin": 720, "duckdbType": "regulation"},
    "ONCHAIN_ALERT": {"label": "X 链上情报告警", "swimlane": "intel", "leadMin": 0, "defaultDecayMin": 240, "duckdbType": "onchain_alert"},
    "WHALE_FILL": {"label": "HL 巨鲸大额成交", "swimlane": "whale", "leadMin": 0, "defaultDecayMin": 240, "duckdbType": "whale_flow"},
    "WHALE_LEDGER": {"label": "HL 巨鲸资金划转", "swimlane": "whale", "leadMin": 0, "defaultDecayMin": 360, "duckdbType": "whale_flow"},
    "TG_SIGNAL": {"label": "社群管理员信号", "swimlane": "intel", "leadMin": 0, "defaultDecayMin": 240, "duckdbType": "onchain_alert"},
    "QUANT_SCORE": {"label": "六维量化机会信号", "swimlane": "signal", "leadMin": 0, "defaultDecayMin": 240, "duckdbType": "quant_signal"},
    "SEC_8K": {"label": "SEC 8-K 重大公告", "swimlane": "us_equity", "leadMin": 0, "defaultDecayMin": 720, "duckdbType": "sec_filing"},
    "SEC_FORM4": {"label": "SEC Form 4 内部人交易", "swimlane": "us_equity", "leadMin": 0, "defaultDecayMin": 720, "duckdbType": "insider_transaction"},
    "HKEX_EVENT": {"label": "港股科技公告快讯", "swimlane": "us_equity", "leadMin": 0, "defaultDecayMin": 720, "duckdbType": "hkex_announcement"},
}


@dataclass(frozen=True)
class StudyEvent:
    event_id: str
    category: str
    swimlane: str
    source: str
    title: str
    symbol: str
    market: str
    event_ts: int
    available_ts: int
    direction: int  # +1 bullish, -1 bearish, 0 volatility/neutral
    severity: str
    sentiment: str  # positive | negative | neutral
    url: str | None = None


def iso_from_ts(ts: int) -> str:
    return datetime.fromtimestamp(ts, tz=UTC).isoformat(timespec="seconds").replace("+00:00", "Z")


def iso_z(dt: datetime) -> str:
    return dt.astimezone(UTC).isoformat(timespec="seconds").replace("+00:00", "Z")


def safe_float(val: Any, default: float | None = None) -> float | None:
    try:
        num = float(val)
        return num if math.isfinite(num) else default
    except (TypeError, ValueError):
        return default


def normalize_ts(val: Any) -> int | None:
    if val is None:
        return None
    if isinstance(val, (int, float)):
        num = float(val)
        if not math.isfinite(num) or num <= 0:
            return None
        if num > 1e11:
            num /= 1000.0
        return int(num)
    text = str(val).strip()
    if not text:
        return None
    if re.fullmatch(r"\d+(\.\d+)?", text):
        return normalize_ts(float(text))
    try:
        dt = datetime.fromisoformat(text.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=UTC)
        return int(dt.timestamp())
    except ValueError:
        return None


def open_ro_db(path: Path) -> sqlite3.Connection | None:
    if not path.is_file():
        return None
    con = sqlite3.connect(str(path), timeout=5.0)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA query_only = ON")
    con.execute("PRAGMA busy_timeout = 5000")
    return con


def canonical_json_bytes(value: Any) -> bytes:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), sort_keys=True, allow_nan=False).encode("utf-8")


def sha256_bytes(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def atomic_write_bytes(path: Path, data: bytes, mode: int = 0o640) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(tmp, mode)
        os.replace(tmp, path)
    finally:
        try:
            os.unlink(tmp)
        except FileNotFoundError:
            pass


def map_calendar_category(raw_cat: str) -> str:
    c = str(raw_cat or "").upper().strip()
    if c == "CPI":
        return "MACRO_CPI"
    if c in ("FOMC", "FOMC_MINUTES"):
        return "MACRO_FOMC"
    if c == "NFP":
        return "MACRO_NFP"
    if c == "CRYPTO_OPEX":
        return "CRYPTO_OPEX"
    if c == "EARNINGS":
        return "EARNINGS"
    return "MACRO_OTHER"


def map_news_category(raw_cat: str, market: str) -> str:
    c = str(raw_cat or "").upper().strip()
    if c == "SECURITY":
        return "NEWS_SECURITY"
    if c == "REGULATION":
        return "NEWS_REGULATION"
    if c == "EARNINGS":
        return "EARNINGS"
    if c == "MACRO":
        return "MACRO_OTHER"
    if c == "CRYPTO_NEWS" or market == "crypto":
        return "NEWS_CRYPTO"
    return "NEWS_EQUITY"


def extract_symbols(text: str, valid_symbols: set[str]) -> list[str]:
    upper = text.upper()
    found: list[str] = []
    for sym in CORE_CRYPTO:
        if sym in valid_symbols and re.search(rf"(?<![A-Z0-9])\$?{sym}(?![A-Z0-9])", upper):
            found.append(sym)
    for sym in sorted(valid_symbols - CORE_CRYPTO_SET):
        if len(sym) <= 2:
            if re.search(rf"(?<![A-Z0-9])\${sym}(?![A-Z0-9])", upper):
                found.append(sym)
        elif re.search(rf"(?<![A-Z0-9])\$?{re.escape(sym)}(?![A-Z0-9])", upper):
            found.append(sym)
    return found[:4]


class PriceStore:
    """In-memory 1h and 1d closed-bar OHLCV index for deterministic point-in-time lookups.

    Each stored bar tuple is (open_ts, close_ts, open, high, low, close).
    All queries enforce strict point-in-time hygiene:
      - Only bars with close_ts <= as_of_ts are ever visible (unclosed intraday bars excluded).
      - Pre-event anchor price p0 is strictly at or before anchor_ts (never a post-event close).
      - Post-event evaluation window starts with the first bar after p0, capturing overnight/pre-market gaps.
    """

    def __init__(self, eq_db: Path) -> None:
        self.h1_close_ts: dict[str, list[int]] = {}
        self.h1_bars: dict[str, list[tuple[int, int, float, float, float, float]]] = {}
        self.d1_close_ts: dict[str, list[int]] = {}
        self.d1_bars: dict[str, list[tuple[int, int, float, float, float, float]]] = {}
        self.symbols: set[str] = set()
        self._load(eq_db)

    def _load(self, eq_db: Path) -> None:
        con = open_ro_db(eq_db)
        if con is None:
            return
        try:
            for r in con.execute("SELECT symbol, ts, open, high, low, close FROM bars_1h ORDER BY symbol, ts ASC"):
                sym = str(r["symbol"]).upper()
                open_ts = int(r["ts"])
                is_crypto = sym in CORE_CRYPTO_SET
                # Filter out Yahoo Finance unaligned 15m live-quote snapshots (e.g. :01:28, :19:42)
                if not is_crypto and (open_ts % 1800 != 0):
                    continue
                o, h, l, c = safe_float(r["open"]), safe_float(r["high"]), safe_float(r["low"]), safe_float(r["close"])
                if None in (o, h, l, c) or o <= 0 or c <= 0:
                    continue
                if is_crypto:
                    close_ts = open_ts + 3600
                elif sym.endswith(".HK"):
                    dt_hk = datetime.fromtimestamp(open_ts, tz=UTC).astimezone(HKT_TZ)
                    close_ts = open_ts + (1800 if (dt_hk.hour == 15 and dt_hk.minute == 30) else 3600)
                else:
                    dt_ny = datetime.fromtimestamp(open_ts, tz=UTC).astimezone(ET_TZ)
                    # Final US regular session bar (15:30–16:00 ET) is 30 minutes
                    close_ts = open_ts + (1800 if (dt_ny.hour == 15 and dt_ny.minute == 30) else 3600)
                self.h1_close_ts.setdefault(sym, []).append(close_ts)
                self.h1_bars.setdefault(sym, []).append((open_ts, close_ts, o, h, l, c))
                self.symbols.add(sym)

            for r in con.execute("SELECT symbol, bar_date, open, high, low, close FROM bars_1d ORDER BY symbol, bar_date ASC"):
                sym = str(r["symbol"]).upper()
                is_crypto = sym in CORE_CRYPTO_SET
                try:
                    d = datetime.strptime(str(r["bar_date"]), "%Y-%m-%d").date()
                except ValueError:
                    continue
                if is_crypto:
                    open_dt = datetime(d.year, d.month, d.day, 0, 0, tzinfo=UTC)
                    close_dt = open_dt + timedelta(days=1)
                elif sym.endswith(".HK"):
                    open_dt = datetime(d.year, d.month, d.day, 9, 30, tzinfo=HKT_TZ).astimezone(UTC)
                    close_dt = datetime(d.year, d.month, d.day, 16, 0, tzinfo=HKT_TZ).astimezone(UTC)
                else:
                    open_dt = datetime(d.year, d.month, d.day, 9, 30, tzinfo=ET_TZ).astimezone(UTC)
                    close_dt = datetime(d.year, d.month, d.day, 16, 0, tzinfo=ET_TZ).astimezone(UTC)
                open_ts = int(open_dt.timestamp())
                close_ts = int(close_dt.timestamp())
                o, h, l, c = safe_float(r["open"]), safe_float(r["high"]), safe_float(r["low"]), safe_float(r["close"])
                if None in (o, h, l, c) or o <= 0 or c <= 0:
                    continue
                self.d1_close_ts.setdefault(sym, []).append(close_ts)
                self.d1_bars.setdefault(sym, []).append((open_ts, close_ts, o, h, l, c))
                self.symbols.add(sym)
        finally:
            con.close()

    def _evaluate_series(
        self,
        close_ts_list: list[int],
        bars: list[tuple[int, int, float, float, float, float]],
        anchor_ts: int,
        as_of_ts: int,
        direction: int,
        max_anchor_lag_s: int,
        is_hourly: bool,
        is_crypto: bool,
        is_hkex: bool = False,
    ) -> dict[str, Any] | None:
        if not close_ts_list:
            return None
        # Strictly exclude any unclosed bar (close_ts > as_of_ts)
        closed_limit = bisect.bisect_right(close_ts_list, as_of_ts)
        if closed_limit <= 0:
            return None

        # Find last bar that closed at or before anchor_ts
        pre_idx = bisect.bisect_right(close_ts_list, anchor_ts, 0, closed_limit) - 1
        next_idx = pre_idx + 1

        if is_hourly and next_idx < closed_limit and bars[next_idx][0] <= anchor_ts < bars[next_idx][1]:
            # Event falls at or inside a closed hourly bar [open_ts, close_ts):
            # use open_ts price (strictly pre-event) as p0 and include this bar as first post-event bar.
            p0 = bars[next_idx][2]
            anchor_bar_ts = bars[next_idx][0]
            post_start_idx = next_idx
        elif pre_idx >= 0 and (anchor_ts - close_ts_list[pre_idx]) <= max_anchor_lag_s:
            # Event falls outside trading hours (or on 1d bars):
            # use last pre-event closing bar's close as p0; next closed bar captures the gap + reaction.
            p0 = bars[pre_idx][5]
            anchor_bar_ts = close_ts_list[pre_idx]
            post_start_idx = next_idx
        else:
            return None

        if p0 <= 0 or post_start_idx >= closed_limit:
            return None

        dir_sign = -1.0 if direction < 0 else 1.0

        def calc_horizon(horizon_s: int) -> tuple[float | None, float | None, float | None, float | None, int | None]:
            target_ts = anchor_ts + horizon_s
            if target_ts > as_of_ts:
                return None, None, None, None, None
            end_idx = bisect.bisect_left(close_ts_list, target_ts, post_start_idx, closed_limit)
            if end_idx >= closed_limit:
                return None, None, None, None, None
            if is_hourly:
                if horizon_s <= 3600:
                    max_end_lag = 2 * 3600 if is_crypto else 3 * 3600
                elif horizon_s <= 14400:
                    max_end_lag = 3 * 3600 if is_crypto else 4 * 3600
                elif horizon_s <= 86400:
                    max_end_lag = 4 * 3600 if is_crypto else 80 * 3600
                else:
                    max_end_lag = 12 * 3600 if is_crypto else 4 * 86400
            else:
                max_end_lag = 4 * 86400
            if close_ts_list[end_idx] - target_ts > max_end_lag:
                return None, None, None, None, None
            if end_idx < post_start_idx:
                return None, None, None, None, None

            p_end = bars[end_idx][5]
            raw_ret = ((p_end / p0) - 1.0) * 100.0
            signed_ret = raw_ret * dir_sign

            window = bars[post_start_idx : end_idx + 1]
            max_h = max(b[3] for b in window)
            min_l = min(b[4] for b in window)
            if dir_sign > 0:
                mfe = max(0.0, ((max_h / p0) - 1.0) * 100.0)
                mae = min(0.0, ((min_l / p0) - 1.0) * 100.0)
            else:
                mfe = max(0.0, (1.0 - (min_l / p0)) * 100.0)
                mae = min(0.0, (1.0 - (max_h / p0)) * 100.0)
            return round(raw_ret, 4), round(signed_ret, 4), round(mfe, 4), round(mae, 4), close_ts_list[end_idx]

        res: dict[str, Any] = {
            "anchorPrice": round(p0, 6),
            "anchorBarTs": anchor_bar_ts,
            "resolution": "1h" if is_hourly else "1d",
        }
        horizons = (("1h", 3600), ("4h", 14400), ("24h", 86400), ("7d", 604800)) if is_hourly else (("24h", 86400), ("7d", 604800))
        any_h = False
        for h_key, h_sec in horizons:
            raw_r, signed_r, mfe, mae, out_ts = calc_horizon(h_sec)
            res[f"raw_{h_key}"] = raw_r
            res[f"ret_{h_key}"] = signed_r
            res[f"mfe_{h_key}"] = mfe
            res[f"mae_{h_key}"] = mae
            res[f"out_ts_{h_key}"] = out_ts
            if signed_r is not None:
                any_h = True
        if not any_h:
            return None

        # Volatility amplification ratio: post-event 24h range vs pre-event median 1-day range
        # Grouped by trading/calendar day so US equities (7 bars/day) and crypto (24 bars/day) are apples-to-apples.
        vol_amp: float | None = None
        if res.get("mfe_24h") is not None and res.get("mae_24h") is not None:
            post_range = abs(res["mfe_24h"]) + abs(res["mae_24h"])
            pre_start = bisect.bisect_left(close_ts_list, anchor_ts - 14 * 86400, 0, post_start_idx)
            pre_bars = bars[pre_start:post_start_idx]
            day_ranges: list[float] = []
            if is_hourly and pre_bars:
                by_day: dict[str, list[tuple[int, int, float, float, float, float]]] = collections.defaultdict(list)
                for b in pre_bars:
                    dt_ref = datetime.fromtimestamp(b[0], tz=UTC)
                    if is_crypto:
                        day_key = dt_ref.date().isoformat()
                    elif is_hkex:
                        day_key = dt_ref.astimezone(HKT_TZ).date().isoformat()
                    else:
                        day_key = dt_ref.astimezone(ET_TZ).date().isoformat()
                    by_day[day_key].append(b)
                min_bars = 12 if is_crypto else 4
                for dkey in sorted(by_day.keys())[-10:]:
                    seg = by_day[dkey]
                    if len(seg) < min_bars:
                        continue
                    base_p = seg[0][2]
                    if base_p > 0:
                        day_ranges.append(((max(b[3] for b in seg) - min(b[4] for b in seg)) / base_p) * 100.0)
            elif not is_hourly and len(pre_bars) >= 4:
                day_ranges = [((b[3] - b[4]) / b[2]) * 100.0 for b in pre_bars[-10:] if b[2] > 0]
            if day_ranges:
                med = statistics.median(day_ranges)
                if med > 0.05:
                    vol_amp = round(min(10.0, post_range / med), 3)

        # Peak shock impulse hours: ONLY computed for matured >= 24h events to eliminate right-censoring bias.
        peak_hours: float | None = None
        if res.get("ret_24h") is not None and as_of_ts >= anchor_ts + 24 * 3600:
            if is_hourly:
                max_peak_ts = min(as_of_ts, anchor_ts + 36 * 3600)
                peak_end = bisect.bisect_right(close_ts_list, max_peak_ts, post_start_idx, closed_limit)
                if peak_end > post_start_idx:
                    best_imp = -1.0
                    best_ts = None
                    prev_c = p0
                    for b in bars[post_start_idx:peak_end]:
                        imp = max((b[3] - b[4]) / p0, abs((b[5] / prev_c) - 1.0) if prev_c > 0 else 0.0)
                        prev_c = b[5]
                        if imp > best_imp:
                            best_imp = imp
                            best_ts = b[1]
                    if best_ts is not None and best_ts > anchor_ts:
                        peak_hours = round(max(1.0, (best_ts - anchor_ts) / 3600.0), 2)
            else:
                max_peak_ts = min(as_of_ts, anchor_ts + 3 * 86400)
                peak_end = bisect.bisect_right(close_ts_list, max_peak_ts, post_start_idx, closed_limit)
                if peak_end > post_start_idx:
                    best_imp = -1.0
                    best_ts = None
                    prev_c = p0
                    for b in bars[post_start_idx:peak_end]:
                        imp = max((b[3] - b[4]) / p0, abs((b[5] / prev_c) - 1.0) if prev_c > 0 else 0.0)
                        prev_c = b[5]
                        if imp > best_imp:
                            best_imp = imp
                            best_ts = b[1]
                    if best_ts is not None and best_ts > anchor_ts:
                        peak_hours = round(max(12.0, min(48.0, (best_ts - anchor_ts) / 3600.0)), 2)

        res["vol_amp_ratio"] = vol_amp
        res["peak_hours"] = peak_hours
        return res

    def evaluate(self, symbol: str, anchor_ts: int, as_of_ts: int, direction: int, is_crypto: bool) -> dict[str, Any] | None:
        sym = symbol.upper()
        is_hkex = sym.endswith(".HK")
        # Try 1h closed bars first (precise T+1h/4h/24h/7d)
        h1_res = None
        if sym in self.h1_close_ts:
            max_lag = 4 * 3600 if is_crypto else 5 * 86400
            h1_res = self._evaluate_series(
                self.h1_close_ts[sym],
                self.h1_bars[sym],
                anchor_ts,
                as_of_ts,
                direction,
                max_lag,
                is_hourly=True,
                is_crypto=is_crypto,
                is_hkex=is_hkex,
            )
        # Supplement missing 7d / 24h or older events via 1d closed bars
        d1_res = None
        if sym in self.d1_close_ts:
            d1_res = self._evaluate_series(
                self.d1_close_ts[sym],
                self.d1_bars[sym],
                anchor_ts,
                as_of_ts,
                direction,
                6 * 86400,
                is_hourly=False,
                is_crypto=is_crypto,
                is_hkex=is_hkex,
            )
        if h1_res and d1_res:
            if h1_res.get("ret_7d") is None and d1_res.get("ret_7d") is not None:
                for k in ("raw_7d", "ret_7d", "mfe_7d", "mae_7d", "out_ts_7d"):
                    h1_res[k] = d1_res.get(k)
            if h1_res.get("ret_24h") is None and d1_res.get("ret_24h") is not None:
                for k in ("raw_24h", "ret_24h", "mfe_24h", "mae_24h", "out_ts_24h"):
                    h1_res[k] = d1_res.get(k)
            if h1_res.get("vol_amp_ratio") is None:
                h1_res["vol_amp_ratio"] = d1_res.get("vol_amp_ratio")
            if h1_res.get("peak_hours") is None:
                h1_res["peak_hours"] = d1_res.get("peak_hours")
            return h1_res
        return h1_res or d1_res


def collect_study_events(
    *,
    eq_db: Path,
    intel_db: Path,
    sm_root: Path,
    tg_db: Path,
    valid_symbols: set[str],
    as_of_ts: int,
    lookback_days: int = 180,
    sec_db: Path | None = None,
) -> list[StudyEvent]:
    min_ts = as_of_ts - lookback_days * 86400
    events: list[StudyEvent] = []
    seen_ids: set[str] = set()

    def push(ev: StudyEvent) -> None:
        if ev.event_id in seen_ids:
            return
        if ev.event_ts < min_ts or ev.event_ts >= as_of_ts or ev.available_ts > as_of_ts:
            return
        if ev.symbol not in valid_symbols:
            return
        seen_ids.add(ev.event_id)
        events.append(ev)

    # 1. equities.db calendar_events (Macro, Earnings, Deribit OpEx)
    eq_con = open_ro_db(eq_db)
    if eq_con is not None:
        try:
            for r in eq_con.execute(
                "SELECT event_id, category, swimlane, title, symbols_json, occurred_ts, direction, severity, source "
                "FROM calendar_events WHERE occurred_ts BETWEEN ? AND ? ORDER BY occurred_ts DESC",
                (min_ts, as_of_ts),
            ):
                occ_ts = int(r["occurred_ts"])
                cat = map_calendar_category(str(r["category"]))
                try:
                    syms = [str(s).upper() for s in json.loads(r["symbols_json"] or "[]")]
                except ValueError:
                    syms = []
                # Pick primary tradable symbol (for Macro/OpEx evaluate up to 2 anchors like SPY + BTC)
                primary_syms = [s for s in syms if s in valid_symbols][:2]
                if not primary_syms:
                    primary_syms = ["BTC"] if cat == "CRYPTO_OPEX" else ["SPY"]
                for sym in primary_syms:
                    push(
                        StudyEvent(
                            event_id=f"{r['event_id']}:{sym}",
                            category=cat,
                            swimlane=str(r["swimlane"]),
                            source=str(r["source"]),
                            title=str(r["title"])[:180],
                            symbol=sym,
                            market="crypto" if sym in CORE_CRYPTO_SET else "us_equity",
                            event_ts=occ_ts,
                            available_ts=occ_ts,
                            direction=0,
                            severity=str(r["severity"] or "medium"),
                            sentiment="neutral",
                        )
                    )
            has_hkex_ann = eq_con.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='hkex_announcements'"
            ).fetchone()
            if has_hkex_ann is not None:
                hk_buckets: set[tuple[str, int]] = set()
                for r in eq_con.execute(
                    "SELECT announcement_id, symbol, title, url, published_ts, fetched_ts, sentiment, importance "
                    "FROM hkex_announcements WHERE published_ts BETWEEN ? AND ? ORDER BY published_ts DESC LIMIT 200",
                    (min_ts, as_of_ts),
                ):
                    sym = str(r["symbol"]).upper()
                    pub_ts = int(r["published_ts"])
                    avail_ts = max(pub_ts, int(r["fetched_ts"]))
                    bk = (sym, pub_ts // (6 * 3600))
                    if bk in hk_buckets:
                        continue
                    hk_buckets.add(bk)
                    sent = str(r["sentiment"] or "neutral")
                    push(
                        StudyEvent(
                            event_id=f"hkex:{r['announcement_id']}:{sym}",
                            category="HKEX_EVENT",
                            swimlane="us_equity",
                            source="hkex_public",
                            title=str(r["title"])[:180],
                            symbol=sym,
                            market="hk_equity",
                            event_ts=pub_ts,
                            available_ts=avail_ts,
                            direction=1 if sent == "positive" else -1 if sent == "negative" else 0,
                            severity=str(r["importance"] or "medium"),
                            sentiment=sent if sent in ("positive", "negative", "neutral") else "neutral",
                            url=str(r["url"] or "") or None,
                        )
                    )
        finally:
            eq_con.close()

    # 2. intel_hot.sqlite (Public & commercial news items)
    intel_con = open_ro_db(intel_db)
    if intel_con is not None:
        try:
            for r in intel_con.execute(
                "SELECT item_id, provider, source_name, category, market, title, url, published_ts, fetched_ts, "
                "symbols_json, sentiment, severity FROM news_items WHERE published_ts BETWEEN ? AND ? "
                "ORDER BY published_ts DESC LIMIT 500",
                (min_ts, as_of_ts),
            ):
                pub_ts = int(r["published_ts"])
                avail_ts = max(pub_ts, int(r["fetched_ts"]))
                sent = str(r["sentiment"] or "neutral")
                direction = 1 if sent == "positive" else -1 if sent == "negative" else 0
                try:
                    syms = [str(s).upper() for s in json.loads(r["symbols_json"] or "[]")]
                except ValueError:
                    syms = []
                primary = next((s for s in syms if s in valid_symbols), None)
                if not primary:
                    continue
                primary_market = "crypto" if primary in CORE_CRYPTO_SET else "us_equity"
                cat = map_news_category(str(r["category"]), primary_market)
                push(
                    StudyEvent(
                        event_id=f"news:{r['item_id']}:{primary}",
                        category=cat,
                        swimlane="intel",
                        source=str(r["provider"]),
                        title=str(r["title"])[:180],
                        symbol=primary,
                        market=primary_market,
                        event_ts=pub_ts,
                        available_ts=avail_ts,
                        direction=direction,
                        severity=str(r["severity"] or "low"),
                        sentiment=sent if sent in ("positive", "negative", "neutral") else "neutral",
                        url=str(r["url"] or "") or None,
                    )
                )
        finally:
            intel_con.close()

    # 3. wallets.db (x_posts, large whale fills, large whale ledger moves)
    w_con = open_ro_db(sm_root / "wallets.db")
    if w_con is not None:
        try:
            # 3a. x_posts
            x_buckets: set[tuple[str, int]] = set()
            for r in w_con.execute("SELECT key, source, handle, ts, text, url FROM x_posts ORDER BY ts DESC LIMIT 350"):
                ts = normalize_ts(r["ts"])
                if not ts or ts < min_ts or ts >= as_of_ts:
                    continue
                text = str(r["text"] or "").strip()
                if not text:
                    continue
                syms = extract_symbols(text, valid_symbols)
                sym = syms[0] if syms else "BTC"
                bk = (sym, ts // (2 * 3600))
                if bk in x_buckets:
                    continue
                x_buckets.add(bk)
                lower = text.lower()
                is_neg = any(w in lower for w in ("hack", "exploit", "dump", "sell", "liquidat", "outflow", "short", "crash"))
                is_pos = any(w in lower for w in ("buy", "accumulat", "inflow", "long", "surge", "rally"))
                sent = "negative" if is_neg and not is_pos else "positive" if is_pos and not is_neg else "neutral"
                push(
                    StudyEvent(
                        event_id=f"x:{r['key']}",
                        category="ONCHAIN_ALERT",
                        swimlane="intel",
                        source=str(r["source"] or "xmon"),
                        title=text[:140],
                        symbol=sym,
                        market="crypto" if sym in CORE_CRYPTO_SET else "us_equity",
                        event_ts=ts,
                        available_ts=ts,
                        direction=1 if sent == "positive" else -1 if sent == "negative" else 0,
                        severity="high" if is_neg else "medium",
                        sentiment=sent,
                        url=str(r["url"] or "") or None,
                    )
                )

            # 3b. Significant whale fills (bucketed per 6h per addr+coin)
            fill_buckets: set[tuple[str, str, int]] = set()
            fill_added = 0
            for r in w_con.execute(
                "SELECT tid, addr, ts, coin, dir, sz, px, pnl FROM fills "
                "WHERE ABS(sz * px) >= 150000 OR ABS(pnl) >= 15000 ORDER BY ts DESC LIMIT 1200"
            ):
                ts = normalize_ts(r["ts"])
                if not ts or ts < min_ts or ts >= as_of_ts:
                    continue
                sym = str(r["coin"]).split(":")[-1].upper()
                if sym not in valid_symbols:
                    continue
                bk = (str(r["addr"]).lower(), sym, ts // (6 * 3600))
                if bk in fill_buckets:
                    continue
                fill_buckets.add(bk)
                dir_txt = str(r["dir"] or "")
                ev_dir = 1 if ("Long" in dir_txt and "Close" not in dir_txt) else -1 if ("Short" in dir_txt and "Close" not in dir_txt) else 0
                sent = "positive" if ev_dir > 0 else "negative" if ev_dir < 0 else "neutral"
                notional = abs((safe_float(r["sz"], 0.0) or 0.0) * (safe_float(r["px"], 0.0) or 0.0))
                push(
                    StudyEvent(
                        event_id=f"hl:fill:{r['tid']}",
                        category="WHALE_FILL",
                        swimlane="whale",
                        source="hl_whale",
                        title=f"HL 巨鲸 {dir_txt} {sym} (${notional:,.0f})",
                        symbol=sym,
                        market="crypto",
                        event_ts=ts,
                        available_ts=ts,
                        direction=ev_dir,
                        severity="high" if notional >= 500_000 else "medium",
                        sentiment=sent,
                    )
                )
                fill_added += 1
                if fill_added >= 200:
                    break

            # 3c. Whale ledger transfers >= $500k
            ledger_buckets: set[tuple[str, int]] = set()
            for r in w_con.execute("SELECT hash, addr, ts, kind, usd, token FROM ledger WHERE usd >= 500000 ORDER BY ts DESC LIMIT 150"):
                ts = normalize_ts(r["ts"])
                if not ts or ts < min_ts or ts >= as_of_ts:
                    continue
                tok = str(r["token"] or "USDC").upper()
                sym = tok if tok in valid_symbols else "BTC"
                bk = (sym, ts // (6 * 3600))
                if bk in ledger_buckets:
                    continue
                ledger_buckets.add(bk)
                usd = safe_float(r["usd"], 0.0) or 0.0
                push(
                    StudyEvent(
                        event_id=f"hl:ledger:{str(r['hash'])[:16]}",
                        category="WHALE_LEDGER",
                        swimlane="whale",
                        source="hl_whale",
                        title=f"HL 巨鲸资金划转 {r['kind']} ${usd:,.0f}",
                        symbol=sym,
                        market="crypto",
                        event_ts=ts,
                        available_ts=ts,
                        direction=0,
                        severity="high" if usd >= 1_000_000 else "medium",
                        sentiment="neutral",
                    )
                )
        finally:
            w_con.close()

    # 4. tg-watch/messages.sqlite (public community admin signals — anonymized title, zero chat_id)
    tg_con = open_ro_db(tg_db)
    if tg_con is not None:
        try:
            for r in tg_con.execute("SELECT msg_id, date, trade, conf, text FROM msgs ORDER BY msg_id DESC LIMIT 80"):
                ts = normalize_ts(r["date"])
                if not ts or ts < min_ts or ts >= as_of_ts:
                    continue
                text = str(r["text"] or "").strip()
                if not text:
                    continue
                syms = extract_symbols(text, valid_symbols)
                sym = syms[0] if syms else ("BTC" if r["trade"] else None)
                if not sym:
                    continue
                push(
                    StudyEvent(
                        event_id=f"tg:{r['msg_id']}",
                        category="TG_SIGNAL",
                        swimlane="intel",
                        source="tg_watch",
                        title=f"公开社群信号 ({sym}): {text[:90]}",
                        symbol=sym,
                        market="crypto" if sym in CORE_CRYPTO_SET else "us_equity",
                        event_ts=ts,
                        available_ts=ts,
                        direction=0,
                        severity="high" if r["trade"] else "low",
                        sentiment="neutral",
                    )
                )
        finally:
            tg_con.close()

    # 5. calib.db score_log (total >= 65, bucketed per 4h per coin+dir)
    cal_con = open_ro_db(sm_root / "calib.db")
    if cal_con is not None:
        try:
            sc_buckets: set[tuple[str, str, int]] = set()
            for r in cal_con.execute(
                "SELECT ts, coin, dir, total FROM score_log WHERE total >= 65 ORDER BY ts DESC LIMIT 600"
            ):
                ts = normalize_ts(r["ts"])
                if not ts or ts < min_ts or ts >= as_of_ts:
                    continue
                sym = str(r["coin"]).upper()
                if sym not in valid_symbols:
                    continue
                d_str = str(r["dir"]).lower()
                bk = (sym, d_str, ts // (4 * 3600))
                if bk in sc_buckets:
                    continue
                sc_buckets.add(bk)
                total = safe_float(r["total"], 0.0) or 0.0
                ev_dir = 1 if d_str == "long" else -1
                push(
                    StudyEvent(
                        event_id=f"hunt:score:{sym}:{ts}",
                        category="QUANT_SCORE",
                        swimlane="signal",
                        source="hunt_signal",
                        title=f"{sym} {d_str.upper()} 六维机会评分 {total:.1f}",
                        symbol=sym,
                        market="crypto",
                        event_ts=ts,
                        available_ts=ts,
                        direction=ev_dir,
                        severity="critical" if total >= 85 else "high" if total >= 70 else "medium",
                        sentiment="positive" if ev_dir > 0 else "negative",
                    )
                )
        finally:
            cal_con.close()

    # 6. sec_edgar.sqlite (8-K material events & Form 4 insider transactions, bucketed per 12h per symbol+family)
    if sec_db is not None:
        sec_con = open_ro_db(sec_db)
        if sec_con is not None:
            try:
                sec_buckets: set[tuple[str, str, int]] = set()
                for r in sec_con.execute(
                    "SELECT accession_number, symbol, form, accepted_ts, importance, title, url "
                    "FROM sec_filings WHERE form IN ('8-K','8-K/A','4','4/A') "
                    "AND accepted_ts BETWEEN ? AND ? ORDER BY accepted_ts DESC LIMIT 400",
                    (min_ts, as_of_ts),
                ):
                    sym = str(r["symbol"]).upper()
                    acc_ts = int(r["accepted_ts"])
                    form = str(r["form"]).upper()
                    cat = "SEC_FORM4" if form in ("4", "4/A") else "SEC_8K"
                    bk = (sym, cat, acc_ts // (12 * 3600))
                    if bk in sec_buckets:
                        continue
                    sec_buckets.add(bk)
                    push(
                        StudyEvent(
                            event_id=f"sec:{r['accession_number']}:{sym}",
                            category=cat,
                            swimlane="us_equity",
                            source="sec_edgar_public",
                            title=str(r["title"])[:180],
                            symbol=sym,
                            market="us_equity",
                            event_ts=acc_ts,
                            available_ts=acc_ts,
                            direction=0,
                            severity=str(r["importance"] or "medium"),
                            sentiment="neutral",
                            url=str(r["url"] or "") or None,
                        )
                    )
            finally:
                sec_con.close()

    return events


def init_event_study_db(db_path: Path) -> sqlite3.Connection:
    db_path.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(str(db_path), timeout=15.0)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA journal_mode = WAL")
    con.execute("PRAGMA synchronous = NORMAL")
    con.execute("PRAGMA busy_timeout = 10000")
    con.executescript(
        """
        CREATE TABLE IF NOT EXISTS event_outcomes (
            event_id TEXT PRIMARY KEY,
            category TEXT NOT NULL,
            swimlane TEXT NOT NULL,
            source TEXT NOT NULL,
            title TEXT NOT NULL,
            symbol TEXT NOT NULL,
            market TEXT NOT NULL,
            event_ts INTEGER NOT NULL,
            event_at TEXT NOT NULL,
            available_ts INTEGER NOT NULL,
            direction INTEGER NOT NULL,
            severity TEXT NOT NULL,
            sentiment TEXT NOT NULL,
            url TEXT,
            anchor_price REAL NOT NULL,
            resolution TEXT NOT NULL,
            ret_1h REAL,
            ret_4h REAL,
            ret_24h REAL,
            ret_7d REAL,
            raw_24h REAL,
            raw_7d REAL,
            mfe_1h REAL,
            mae_1h REAL,
            mfe_4h REAL,
            mae_4h REAL,
            mfe_24h REAL,
            mae_24h REAL,
            mfe_7d REAL,
            mae_7d REAL,
            vol_amp_ratio REAL,
            peak_hours REAL,
            out_ts_24h INTEGER,
            out_ts_7d INTEGER,
            as_of_ts INTEGER NOT NULL
        );
        CREATE INDEX IF NOT EXISTS idx_eo_cat_ts ON event_outcomes(category, event_ts DESC);
        CREATE INDEX IF NOT EXISTS idx_eo_sym_ts ON event_outcomes(symbol, event_ts DESC);

        CREATE TABLE IF NOT EXISTS category_stats (
            category TEXT PRIMARY KEY,
            label TEXT NOT NULL,
            swimlane TEXT NOT NULL,
            sample_count INTEGER NOT NULL,
            n_1h INTEGER NOT NULL,
            n_4h INTEGER NOT NULL,
            n_24h INTEGER NOT NULL,
            n_7d INTEGER NOT NULL,
            ret_1h_avg REAL,
            ret_1h_med REAL,
            ret_4h_avg REAL,
            ret_4h_med REAL,
            ret_24h_avg REAL,
            ret_24h_med REAL,
            ret_7d_avg REAL,
            ret_7d_med REAL,
            win_rate_1h REAL,
            win_rate_4h REAL,
            win_rate_24h REAL,
            win_rate_7d REAL,
            mfe_24h_avg REAL,
            mae_24h_avg REAL,
            mfe_7d_avg REAL,
            mae_7d_avg REAL,
            vol_amp_ratio REAL,
            median_peak_hours REAL,
            calibrated_lead_minutes INTEGER NOT NULL,
            calibrated_decay_minutes INTEGER NOT NULL,
            is_calibrated INTEGER NOT NULL,
            updated_ts INTEGER NOT NULL
        );

        CREATE TABLE IF NOT EXISTS meta (
            k TEXT PRIMARY KEY,
            v TEXT NOT NULL
        );
        """
    )
    con.commit()
    return con


def _mean(vals: list[float]) -> float | None:
    return round(sum(vals) / len(vals), 3) if vals else None


def _median(vals: list[float]) -> float | None:
    return round(statistics.median(vals), 3) if vals else None


def _win_rate(vals: list[float]) -> float | None:
    if not vals:
        return None
    return round(sum(1 for v in vals if v > 0) / len(vals) * 100.0, 1)


def emit_phase4_event_study_batch(
    *,
    data_root: Path,
    collected_at: datetime,
    outcomes: list[dict[str, Any]],
    watchlist_symbols: set[str],
    lookback_days: int = 180,
) -> dict[str, Any] | None:
    """Emit audited Phase 4 cold batch (source=sam_event_study_local) passing all 4 DuckDB gates."""
    staging_dir = data_root / "staging" / "incoming"
    receipts_dir = data_root / "receipts" / "incoming"
    if not staging_dir.is_dir() or not receipts_dir.is_dir():
        raise RuntimeError(f"Phase 4 incoming dirs missing under {data_root}")

    collected_iso = iso_z(collected_at)
    collected_ts = int(collected_at.timestamp())
    today_utc = collected_at.date().isoformat()

    def to_duckdb_symbol(sym: str) -> tuple[str, str, str, str] | None:
        s = sym.upper()
        if s in CORE_CRYPTO_SET:
            return (f"{s}/USDT", f"crypto:{s}-USDT", "crypto", "USDT")
        if s.endswith(".HK") and s in watchlist_symbols:
            return (s, f"equity:{s}", "equity", "HKD")
        if s in watchlist_symbols:
            return (s, f"equity:{s}", "equity", "USD")
        return None

    # Filter to matured 1d or 7d outcomes on registered symbols, latest 350 events for microSD thrift
    candidates = [
        o for o in sorted(outcomes, key=lambda x: x["event_ts"], reverse=True)
        if (o["ret_24h"] is not None or o["ret_7d"] is not None) and to_duckdb_symbol(o["symbol"]) is not None
    ][:350]
    if not candidates:
        return None

    envelopes: list[dict[str, Any]] = []
    counts = {"instruments": 0, "news_events": 0, "historical_outcomes": 0, "source_state": 0}
    emitted_symbols: dict[str, tuple[str, str, str]] = {}
    seen_news_ids: set[str] = set()
    seen_outcome_ids: set[str] = set()

    for o in candidates:
        mapped = to_duckdb_symbol(o["symbol"])
        if mapped is None:
            continue
        duck_sym, inst_id, asset_class, currency = mapped
        cat_cfg = CATEGORY_META.get(o["category"], CATEGORY_META["MACRO_OTHER"])
        event_type = str(cat_cfg["duckdbType"])
        anchor_ts = int(o["event_ts"])
        anchor_dt = datetime.fromtimestamp(anchor_ts, tz=UTC)
        anchor_iso = iso_z(anchor_dt)

        # Build valid horizons (strictly closed-bar outcome_time <= collected_at and outcome_time > anchor_time)
        horizon_rows: list[tuple[int, datetime, float, float]] = []
        if o["ret_24h"] is not None and o["mae_24h"] is not None:
            out1 = anchor_dt + timedelta(days=1)
            bar_out1 = o.get("out_ts_24h")
            if out1 <= collected_at and (bar_out1 is None or int(bar_out1) <= collected_ts):
                horizon_rows.append((1, out1, float(o["ret_24h"]), min(0.0, float(o["mae_24h"]))))
        if o["ret_7d"] is not None and o["mae_7d"] is not None:
            out7 = anchor_dt + timedelta(days=7)
            bar_out7 = o.get("out_ts_7d")
            if out7 <= collected_at and (bar_out7 is None or int(bar_out7) <= collected_ts):
                horizon_rows.append((7, out7, float(o["ret_7d"]), min(0.0, float(o["mae_7d"]))))
        if not horizon_rows:
            continue

        news_id = f"es:{hashlib.sha256((o['event_id'] + '|' + duck_sym).encode('utf-8')).hexdigest()[:24]}"
        if news_id not in seen_news_ids:
            seen_news_ids.add(news_id)
            emitted_symbols[duck_sym] = (inst_id, asset_class, currency)
            sev = str(o["severity"] or "medium")
            if sev not in ("low", "medium", "high", "critical"):
                sev = "medium"
            sent = str(o["sentiment"] or "neutral")
            if sent not in ("positive", "negative", "neutral"):
                sent = "neutral"
            news_rec = {
                "news_id": news_id,
                "symbol": duck_sym,
                "entity": str(o["symbol"]).upper(),
                "title": str(o["title"])[:200] or f"{o['category']} {duck_sym}",
                "content": f"Event Study normalized event [{o['category']}] source={o['source']}",
                "published_time": anchor_iso,
                "event_time": anchor_iso,
                "available_at": anchor_iso,
                "event_type": event_type,
                "sentiment": sent,
                "importance": sev,
                "confidence": 0.9 if o["swimlane"] in ("macro", "us_equity") else 0.75,
                "language": "zh",
                "canonical_url": o["url"] if o["url"] else None,
                "source": "sam_event_study_local",
                "source_record_id": f"es-news:{news_id}",
                "ingested_at": collected_iso,
                "schema_version": 1,
            }
            envelopes.append({"dataset": "news_events", "record": news_rec})
            counts["news_events"] += 1

        for h_days, out_dt, ret_val, dd_val in horizon_rows:
            out_iso = iso_z(out_dt)
            outcome_id = f"{news_id}:{h_days}d"
            if outcome_id in seen_outcome_ids:
                continue
            seen_outcome_ids.add(outcome_id)
            out_rec = {
                "outcome_id": outcome_id,
                "origin_event_id": news_id,
                "symbol": duck_sym,
                "event_type": event_type,
                "anchor_time": anchor_iso,
                "horizon_days": h_days,
                "outcome_time": out_iso,
                "event_time": out_iso,
                "available_at": out_iso,
                "return_pct": round(ret_val, 4),
                "max_drawdown_pct": round(dd_val, 4),
                "source": "sam_event_study_local",
                "source_record_id": f"es-outcome:{outcome_id}",
                "ingested_at": collected_iso,
                "schema_version": 1,
            }
            envelopes.append({"dataset": "historical_outcomes", "record": out_rec})
            counts["historical_outcomes"] += 1

    if counts["historical_outcomes"] == 0:
        return None

    # Gate (b): ensure every emitted symbol has a valid instrument row.
    # Use a deterministic baseline effective_time (2026-01-01) so primary Binance/Yahoo records
    # take precedence in read_model.py AND repeated daily batches deduplicate 100% of unchanged instruments.
    eff_iso = "2026-01-01T00:00:00Z"
    for duck_sym in sorted(emitted_symbols):
        inst_id, asset_class, currency = emitted_symbols[duck_sym]
        inst_rec = {
            "instrument_id": inst_id,
            "symbol": duck_sym,
            "name": duck_sym,
            "asset_class": asset_class,
            "exchange": "Binance" if asset_class == "crypto" else ("HKEX" if duck_sym.endswith(".HK") else "US"),
            "currency": currency,
            "active": True,
            "effective_time": eff_iso,
            "event_time": eff_iso,
            "available_at": eff_iso,
            "source": "sam_event_study_local",
            "source_record_id": f"es-inst:{duck_sym}",
            "ingested_at": collected_iso,
            "schema_version": 1,
        }
        envelopes.append({"dataset": "instruments", "record": inst_rec})
        counts["instruments"] += 1

    # Gate (c): set source_state.last_event_time = collected_iso so as_of is never poisoned into staleness.
    for ds_name in ("instruments", "news_events", "historical_outcomes"):
        ss_rec = {
            "source": "sam_event_study_local",
            "dataset_name": ds_name,
            "status": "healthy",
            "observed_at": collected_iso,
            "event_time": collected_iso,
            "available_at": collected_iso,
            "last_success_at": collected_iso,
            "last_event_time": collected_iso,
            "freshness_seconds": 0,
            "error_count": 0,
            "message": f"Event Study local archive emitted {counts[ds_name]} {ds_name} rows",
            "source_record_id": f"es-state:{ds_name}:{today_utc}",
            "ingested_at": collected_iso,
            "schema_version": 1,
        }
        envelopes.append({"dataset": "source_state", "record": ss_rec})
        counts["source_state"] += 1

    envelopes.sort(key=lambda env: (env["dataset"], env["record"]["source"], env["record"]["source_record_id"]))
    batch_bytes = b"".join(canonical_json_bytes(env) + b"\n" for env in envelopes)
    digest = sha256_bytes(batch_bytes)
    batch_name = f"batch-{digest}.ndjson"
    receipt_name = f"receipt-{digest}.json"
    symbols_ordered = sorted(emitted_symbols.keys())

    receipt = {
        "manifest_version": 1,
        "batch_id": f"event-study-local-{digest}",
        "source": "sam_event_study_local",
        "provider": "Sam Trader Event Study",
        "origin": "local://sam-trader/market-intel/event-study",
        "normalization_contract": {"name": "sam-research-core", "schema_version": 1},
        "collected_at": collected_iso,
        "coverage": {
            "symbols": symbols_ordered,
            "normalized_symbols": {s: s for s in symbols_ordered},
            "kline_interval": "1h+1d",
            "lookback_days": lookback_days,
            "ticker_window": "event-study",
        },
        "records": {
            "total": sum(counts.values()),
            "by_dataset": counts,
        },
        "staging": {
            "file": batch_name,
            "sha256": digest,
            "bytes": len(batch_bytes),
        },
        "responses": [
            {
                "endpoint": "/local/event_study",
                "symbol": "ALL",
                "request_path": f"/local/event_study?as_of={collected_ts}&outcomes={counts['historical_outcomes']}",
                "sha256": digest,
                "bytes": len(batch_bytes),
            }
        ],
        "provenance": {
            "authority": "local_quantitative_event_study",
            "authentication": "none",
            "trading_capability": "none",
        },
    }
    receipt_bytes = canonical_json_bytes(receipt) + b"\n"

    # Commit batch first, receipt last
    atomic_write_bytes(staging_dir / batch_name, batch_bytes, mode=0o640)
    atomic_write_bytes(receipts_dir / receipt_name, receipt_bytes, mode=0o640)
    return {
        "batch": batch_name,
        "receipt": receipt_name,
        "totalRows": sum(counts.values()),
        "byDataset": counts,
        "symbols": len(symbols_ordered),
    }


def load_watchlist_symbols(path: Path) -> set[str]:
    if not path.is_file():
        return set()
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
        return {str(s["symbol"]).upper() for s in (doc.get("symbols") or []) if isinstance(s, dict) and s.get("symbol")}
    except (OSError, ValueError):
        return set()


def run_event_study(
    *,
    out_db: Path = DEFAULT_OUT_DB,
    eq_db: Path = DEFAULT_EQUITIES_DB,
    intel_db: Path = DEFAULT_INTEL_DB,
    sec_db: Path = DEFAULT_SEC_DB,
    sm_root: Path = DEFAULT_SM_ROOT,
    tg_db: Path = DEFAULT_TG_DB,
    watchlist_path: Path = DEFAULT_WATCHLIST,
    data_root: Path = DEFAULT_DATA_ROOT,
    emit_phase4: bool = False,
    emit_phase4_daily: bool = False,
    as_of_ts: int | None = None,
) -> dict[str, Any]:
    now_dt = datetime.now(UTC).replace(microsecond=0) if as_of_ts is None else datetime.fromtimestamp(as_of_ts, tz=UTC)
    now_ts_i = int(now_dt.timestamp())
    today_utc = now_dt.date().isoformat()

    prices = PriceStore(eq_db)
    watchlist_syms = load_watchlist_symbols(watchlist_path)
    valid_symbols = prices.symbols | CORE_CRYPTO_SET | watchlist_syms

    events = collect_study_events(
        eq_db=eq_db,
        intel_db=intel_db,
        sm_root=sm_root,
        tg_db=tg_db,
        valid_symbols=valid_symbols,
        as_of_ts=now_ts_i,
        lookback_days=180,
        sec_db=sec_db,
    )

    outcomes: list[dict[str, Any]] = []
    by_cat: dict[str, list[dict[str, Any]]] = collections.defaultdict(list)
    for ev in events:
        eval_res = prices.evaluate(
            ev.symbol,
            ev.event_ts,
            now_ts_i,
            ev.direction,
            is_crypto=(ev.symbol in CORE_CRYPTO_SET),
        )
        if eval_res is None:
            continue
        row = {
            "event_id": ev.event_id,
            "category": ev.category,
            "swimlane": ev.swimlane,
            "source": ev.source,
            "title": ev.title,
            "symbol": ev.symbol,
            "market": ev.market,
            "event_ts": ev.event_ts,
            "event_at": iso_from_ts(ev.event_ts),
            "available_ts": ev.available_ts,
            "direction": ev.direction,
            "severity": ev.severity,
            "sentiment": ev.sentiment,
            "url": ev.url,
            "anchor_price": eval_res["anchorPrice"],
            "resolution": eval_res["resolution"],
            "ret_1h": eval_res.get("ret_1h"),
            "ret_4h": eval_res.get("ret_4h"),
            "ret_24h": eval_res.get("ret_24h"),
            "ret_7d": eval_res.get("ret_7d"),
            "raw_24h": eval_res.get("raw_24h"),
            "raw_7d": eval_res.get("raw_7d"),
            "mfe_1h": eval_res.get("mfe_1h"),
            "mae_1h": eval_res.get("mae_1h"),
            "mfe_4h": eval_res.get("mfe_4h"),
            "mae_4h": eval_res.get("mae_4h"),
            "mfe_24h": eval_res.get("mfe_24h"),
            "mae_24h": eval_res.get("mae_24h"),
            "mfe_7d": eval_res.get("mfe_7d"),
            "mae_7d": eval_res.get("mae_7d"),
            "vol_amp_ratio": eval_res.get("vol_amp_ratio"),
            "peak_hours": eval_res.get("peak_hours"),
            "out_ts_24h": eval_res.get("out_ts_24h"),
            "out_ts_7d": eval_res.get("out_ts_7d"),
            "as_of_ts": now_ts_i,
        }
        outcomes.append(row)
        by_cat[ev.category].append(row)

    con = init_event_study_db(out_db)
    phase4_res: dict[str, Any] | None = None
    calibrated_count = 0

    try:
        prev_meta = {str(r["k"]): str(r["v"]) for r in con.execute("SELECT k, v FROM meta")}
        con.execute("DELETE FROM event_outcomes")
        con.executemany(
            """
            INSERT OR REPLACE INTO event_outcomes (
                event_id, category, swimlane, source, title, symbol, market,
                event_ts, event_at, available_ts, direction, severity, sentiment, url,
                anchor_price, resolution,
                ret_1h, ret_4h, ret_24h, ret_7d, raw_24h, raw_7d,
                mfe_1h, mae_1h, mfe_4h, mae_4h, mfe_24h, mae_24h, mfe_7d, mae_7d,
                vol_amp_ratio, peak_hours, out_ts_24h, out_ts_7d, as_of_ts
            ) VALUES (
                :event_id, :category, :swimlane, :source, :title, :symbol, :market,
                :event_ts, :event_at, :available_ts, :direction, :severity, :sentiment, :url,
                :anchor_price, :resolution,
                :ret_1h, :ret_4h, :ret_24h, :ret_7d, :raw_24h, :raw_7d,
                :mfe_1h, :mae_1h, :mfe_4h, :mae_4h, :mfe_24h, :mae_24h, :mfe_7d, :mae_7d,
                :vol_amp_ratio, :peak_hours, :out_ts_24h, :out_ts_7d, :as_of_ts
            )
            """,
            outcomes,
        )

        con.execute("DELETE FROM category_stats")
        for cat_key, meta_cfg in CATEGORY_META.items():
            rows = by_cat.get(cat_key, [])
            r1 = [x["ret_1h"] for x in rows if x["ret_1h"] is not None]
            r4 = [x["ret_4h"] for x in rows if x["ret_4h"] is not None]
            r24 = [x["ret_24h"] for x in rows if x["ret_24h"] is not None]
            r7 = [x["ret_7d"] for x in rows if x["ret_7d"] is not None]
            mfe24 = [x["mfe_24h"] for x in rows if x["mfe_24h"] is not None]
            mae24 = [x["mae_24h"] for x in rows if x["mae_24h"] is not None]
            mfe7 = [x["mfe_7d"] for x in rows if x["mfe_7d"] is not None]
            mae7 = [x["mae_7d"] for x in rows if x["mae_7d"] is not None]
            vols = [x["vol_amp_ratio"] for x in rows if x["vol_amp_ratio"] is not None]
            peaks = [x["peak_hours"] for x in rows if x["peak_hours"] is not None]

            med_peak = _median(peaks)
            # Require >= 5 matured 24h events so 1h-old news never triggers false calibration
            is_cal = len(r24) >= 5 and med_peak is not None
            max_decay = 2160 if cat_key in ("EARNINGS", "MACRO_FOMC", "MACRO_CPI", "MACRO_NFP", "MACRO_OTHER") else 1440
            if is_cal:
                calibrated_count += 1
                cal_decay = int(max(120, min(max_decay, round(med_peak * 60.0 * 1.4))))
            else:
                cal_decay = int(meta_cfg["defaultDecayMin"])

            con.execute(
                """
                INSERT OR REPLACE INTO category_stats (
                    category, label, swimlane, sample_count,
                    n_1h, n_4h, n_24h, n_7d,
                    ret_1h_avg, ret_1h_med, ret_4h_avg, ret_4h_med,
                    ret_24h_avg, ret_24h_med, ret_7d_avg, ret_7d_med,
                    win_rate_1h, win_rate_4h, win_rate_24h, win_rate_7d,
                    mfe_24h_avg, mae_24h_avg, mfe_7d_avg, mae_7d_avg,
                    vol_amp_ratio, median_peak_hours,
                    calibrated_lead_minutes, calibrated_decay_minutes, is_calibrated, updated_ts
                ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                """,
                (
                    cat_key,
                    str(meta_cfg["label"]),
                    str(meta_cfg["swimlane"]),
                    len(rows),
                    len(r1),
                    len(r4),
                    len(r24),
                    len(r7),
                    _mean(r1),
                    _median(r1),
                    _mean(r4),
                    _median(r4),
                    _mean(r24),
                    _median(r24),
                    _mean(r7),
                    _median(r7),
                    _win_rate(r1),
                    _win_rate(r4),
                    _win_rate(r24),
                    _win_rate(r7),
                    _mean(mfe24),
                    _mean(mae24),
                    _mean(mfe7),
                    _mean(mae7),
                    _median(vols),
                    med_peak,
                    int(meta_cfg["leadMin"]),
                    cal_decay,
                    1 if is_cal else 0,
                    now_ts_i,
                ),
            )

        should_emit = emit_phase4 or (
            emit_phase4_daily
            and prev_meta.get("phase4_last_emit_date") != today_utc
            and (now_dt.hour > 0 or now_dt.minute >= 18)
        )
        if should_emit and outcomes:
            phase4_res = emit_phase4_event_study_batch(
                data_root=data_root,
                collected_at=now_dt,
                outcomes=outcomes,
                watchlist_symbols=watchlist_syms,
            )
            if phase4_res is not None:
                con.execute("INSERT OR REPLACE INTO meta(k, v) VALUES ('phase4_last_emit_date', ?)", (today_utc,))
                con.execute("INSERT OR REPLACE INTO meta(k, v) VALUES ('phase4_last_batch', ?)", (phase4_res["batch"],))

        con.execute("INSERT OR REPLACE INTO meta(k, v) VALUES ('last_run_ts', ?)", (str(now_ts_i),))
        con.execute("INSERT OR REPLACE INTO meta(k, v) VALUES ('as_of_iso', ?)", (iso_z(now_dt),))
        con.execute("INSERT OR REPLACE INTO meta(k, v) VALUES ('events_scanned', ?)", (str(len(events)),))
        con.execute("INSERT OR REPLACE INTO meta(k, v) VALUES ('outcomes_computed', ?)", (str(len(outcomes)),))
        con.execute("INSERT OR REPLACE INTO meta(k, v) VALUES ('calibrated_categories', ?)", (str(calibrated_count),))
        con.commit()
    finally:
        con.close()

    return {
        "status": "ok",
        "asOf": iso_z(now_dt),
        "eventsScanned": len(events),
        "outcomesComputed": len(outcomes),
        "calibratedCategories": calibrated_count,
        "categoriesWithData": sum(1 for v in by_cat.values() if v),
        "phase4": phase4_res,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="Compute point-in-time Event Study statistics and optional Phase 4 cold batch.")
    parser.add_argument("--out-db", type=Path, default=DEFAULT_OUT_DB)
    parser.add_argument("--equities-db", type=Path, default=DEFAULT_EQUITIES_DB)
    parser.add_argument("--intel-db", type=Path, default=DEFAULT_INTEL_DB)
    parser.add_argument("--sec-db", type=Path, default=DEFAULT_SEC_DB)
    parser.add_argument("--smart-money-root", type=Path, default=DEFAULT_SM_ROOT)
    parser.add_argument("--tg-db", type=Path, default=DEFAULT_TG_DB)
    parser.add_argument("--watchlist", type=Path, default=DEFAULT_WATCHLIST)
    parser.add_argument("--data-root", type=Path, default=DEFAULT_DATA_ROOT)
    parser.add_argument("--emit-phase4", action="store_true")
    parser.add_argument("--emit-phase4-daily", action="store_true")
    args = parser.parse_args()

    result = run_event_study(
        out_db=args.out_db,
        eq_db=args.equities_db,
        intel_db=args.intel_db,
        sec_db=args.sec_db,
        sm_root=args.smart_money_root,
        tg_db=args.tg_db,
        watchlist_path=args.watchlist,
        data_root=args.data_root,
        emit_phase4=args.emit_phase4,
        emit_phase4_daily=args.emit_phase4_daily,
    )
    print(json.dumps(result, ensure_ascii=False))


if __name__ == "__main__":
    main()
