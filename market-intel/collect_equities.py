#!/usr/bin/env python3
"""Sam Trader Phase 2 US Equities + Cross-Market 1H + Macro/Earnings/Deribit Collector.

Runs on the host as unprivileged user (pure Python 3.11+ standard library, zero API keys):
  - Hot store: /srv/sam-trader/market-intel/data/equities.db (SQLite WAL, ~3 MB)
    * intraday mode (every 15m): 1h bars for overlay equities + 8 core crypto coins + latest quotes
    * daily mode (daily 08:15 CST): 6mo 1d bars for 26 watchlist equities, technical & cross-market
      metrics (1D/5D/20D, RSI14, SMA20/50, 20D vol, VolRatio, RS vs SPY, 30D BTC corr),
      Nasdaq earnings calendar (past 7d + next 14d, watchlist + >=$50B), official US macro
      calendar, and Deribit weekly/monthly BTC/ETH options expiries.
  - Cold archive (--emit-phase4): writes canonical staging/incoming/batch-<sha256>.ndjson
    and receipts/incoming/receipt-<sha256>.json (source=yahoo_finance_public) for offline
    ingestion by sam-research-ingest -> DuckDB snapshot.
"""
from __future__ import annotations

import argparse
import email.utils
import hashlib
import html
import json
import math
import os
import re
import sqlite3
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo


BASE_DIR = Path(__file__).resolve().parent
WATCHLIST_PATH = BASE_DIR / "watchlist.json"
MACRO_PATH = BASE_DIR / "macro_calendar.json"
DEFAULT_DB = BASE_DIR / "data" / "equities.db"
USER_AGENT = "Mozilla/5.0 (X11; Linux aarch64) SamTraderMarketIntel/2.0"

YAHOO_ORIGIN = "https://query1.finance.yahoo.com"
YAHOO_RSS_ORIGIN = "https://feeds.finance.yahoo.com"
NASDAQ_ORIGIN = "https://api.nasdaq.com"
BINANCE_ORIGIN = "https://data-api.binance.vision"
HYPERLIQUID_API = "https://api.hyperliquid.xyz/info"
ET_TZ = ZoneInfo("America/New_York")
HKT_TZ = ZoneInfo("Asia/Hong_Kong")
CORE_CRYPTO_COINS = ("BTC", "ETH", "SOL", "HYPE", "ZEC", "DOGE", "SUI", "TRX")


def is_hkex_symbol(symbol: str, group: str = "") -> bool:
    return str(symbol or "").strip().upper().endswith(".HK") or str(group or "").strip().lower() == "hkex_tech"


def utc_now() -> datetime:
    return datetime.now(UTC).replace(microsecond=0)


def iso_z(dt: datetime) -> str:
    return dt.astimezone(UTC).isoformat().replace("+00:00", "Z")


def iso_from_ts(ts: float) -> str:
    return datetime.fromtimestamp(ts, tz=UTC).isoformat(timespec="seconds").replace("+00:00", "Z")


def safe_float(val: Any) -> float | None:
    try:
        num = float(val)
        return num if math.isfinite(num) else None
    except (TypeError, ValueError):
        return None


def http_get_bytes(url: str, timeout: float = 10.0) -> bytes:
    last_err: Exception | None = None
    for attempt in range(3):
        try:
            req = urllib.request.Request(
                url,
                headers={"User-Agent": USER_AGENT, "Accept": "application/json,text/plain,*/*"},
            )
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return resp.read(2 * 1024 * 1024)
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            last_err = exc
            time.sleep(0.6 * (attempt + 1))
    raise RuntimeError(f"HTTP fetch failed for {url}: {last_err}")


def canonical_json_bytes(value: Any) -> bytes:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), sort_keys=True, allow_nan=False).encode("utf-8")


def sha256_bytes(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def atomic_write_bytes(path: Path, data: bytes, mode: int = 0o644) -> None:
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


def init_db(db_path: Path) -> sqlite3.Connection:
    db_path.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(str(db_path), timeout=15.0)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA journal_mode = WAL")
    con.execute("PRAGMA synchronous = NORMAL")
    con.execute("PRAGMA busy_timeout = 10000")
    con.executescript(
        """
        CREATE TABLE IF NOT EXISTS bars_1d (
            symbol TEXT NOT NULL,
            bar_date TEXT NOT NULL,
            open REAL NOT NULL,
            high REAL NOT NULL,
            low REAL NOT NULL,
            close REAL NOT NULL,
            volume REAL NOT NULL,
            currency TEXT NOT NULL DEFAULT 'USD',
            exchange TEXT NOT NULL DEFAULT 'US',
            updated_ts INTEGER NOT NULL,
            PRIMARY KEY (symbol, bar_date)
        );
        CREATE TABLE IF NOT EXISTS bars_1h (
            symbol TEXT NOT NULL,
            market TEXT NOT NULL,
            ts INTEGER NOT NULL,
            open REAL NOT NULL,
            high REAL NOT NULL,
            low REAL NOT NULL,
            close REAL NOT NULL,
            volume REAL NOT NULL,
            PRIMARY KEY (symbol, ts)
        );
        CREATE INDEX IF NOT EXISTS idx_bars_1h_ts ON bars_1h(ts);
        CREATE TABLE IF NOT EXISTS latest_quotes (
            symbol TEXT PRIMARY KEY,
            name TEXT NOT NULL,
            sector_group TEXT NOT NULL,
            exchange TEXT NOT NULL,
            currency TEXT NOT NULL,
            price REAL NOT NULL,
            prev_close REAL,
            change_1d_pct REAL,
            market_state TEXT,
            updated_ts INTEGER NOT NULL
        );
        CREATE TABLE IF NOT EXISTS equity_metrics (
            symbol TEXT PRIMARY KEY,
            as_of_date TEXT NOT NULL,
            price REAL NOT NULL,
            change_1d_pct REAL,
            change_5d_pct REAL,
            change_20d_pct REAL,
            rsi_14 REAL,
            sma_20 REAL,
            sma_50 REAL,
            volatility_20d_pct REAL,
            volume_ratio_20d REAL,
            rs_vs_spy_20d_pct REAL,
            corr_btc_30d REAL,
            bar_count INTEGER NOT NULL,
            updated_ts INTEGER NOT NULL
        );
        CREATE TABLE IF NOT EXISTS earnings_calendar (
            symbol TEXT NOT NULL,
            report_date TEXT NOT NULL,
            session TEXT NOT NULL,
            company_name TEXT NOT NULL,
            eps_forecast TEXT,
            market_cap_usd REAL,
            is_watchlist INTEGER NOT NULL DEFAULT 0,
            updated_ts INTEGER NOT NULL,
            PRIMARY KEY (symbol, report_date)
        );
        CREATE TABLE IF NOT EXISTS calendar_events (
            event_id TEXT PRIMARY KEY,
            category TEXT NOT NULL,
            swimlane TEXT NOT NULL,
            title TEXT NOT NULL,
            summary TEXT,
            symbols_json TEXT NOT NULL,
            occurred_ts INTEGER NOT NULL,
            occurred_at TEXT NOT NULL,
            direction TEXT NOT NULL,
            severity TEXT NOT NULL,
            lead_minutes INTEGER NOT NULL,
            decay_minutes INTEGER NOT NULL,
            source TEXT NOT NULL,
            updated_ts INTEGER NOT NULL
        );
        CREATE TABLE IF NOT EXISTS hkex_announcements (
            announcement_id TEXT PRIMARY KEY,
            symbol TEXT NOT NULL,
            company_name TEXT NOT NULL,
            title TEXT NOT NULL,
            summary TEXT,
            url TEXT,
            published_ts INTEGER NOT NULL,
            published_at TEXT NOT NULL,
            event_type TEXT NOT NULL,
            sentiment TEXT NOT NULL,
            importance TEXT NOT NULL,
            source TEXT NOT NULL,
            fetched_ts INTEGER NOT NULL
        );
        CREATE INDEX IF NOT EXISTS idx_hkex_ann_sym_ts ON hkex_announcements(symbol, published_ts DESC);
        CREATE INDEX IF NOT EXISTS idx_hkex_ann_pub_ts ON hkex_announcements(published_ts DESC);
        CREATE TABLE IF NOT EXISTS meta (
            k TEXT PRIMARY KEY,
            v TEXT NOT NULL
        );
        """
    )
    con.commit()
    return con


def parse_yahoo_chart(raw: bytes, bar_tz: ZoneInfo | None = None) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    doc = json.loads(raw.decode("utf-8"))
    results = doc.get("chart", {}).get("result") or []
    if not results:
        raise ValueError("Empty Yahoo chart result")
    res = results[0]
    meta = res.get("meta") or {}
    timestamps = res.get("timestamp") or []
    quotes = (res.get("indicators", {}).get("quote") or [{}])[0]
    opens = quotes.get("open") or []
    highs = quotes.get("high") or []
    lows = quotes.get("low") or []
    closes = quotes.get("close") or []
    volumes = quotes.get("volume") or []

    tz_ref = bar_tz or UTC
    bars: list[dict[str, Any]] = []
    for idx, ts in enumerate(timestamps):
        if ts is None:
            continue
        o = safe_float(opens[idx] if idx < len(opens) else None)
        h = safe_float(highs[idx] if idx < len(highs) else None)
        l = safe_float(lows[idx] if idx < len(lows) else None)
        c = safe_float(closes[idx] if idx < len(closes) else None)
        v = safe_float(volumes[idx] if idx < len(volumes) else None) or 0.0
        if o is None or h is None or l is None or c is None or c <= 0 or o <= 0:
            continue
        high_v = max(h, o, c)
        low_v = min(l, o, c)
        bars.append(
            {
                "ts": int(ts),
                "date": datetime.fromtimestamp(int(ts), tz=UTC).astimezone(tz_ref).strftime("%Y-%m-%d"),
                "open": o,
                "high": high_v,
                "low": low_v,
                "close": c,
                "volume": max(0.0, v),
            }
        )
    return meta, bars


def _clean_html(raw: str) -> str:
    if not raw:
        return ""
    text = html.unescape(raw)
    text = re.sub(r"<[^>]+>", " ", text)
    return re.sub(r"\s+", " ", text).strip()


def _parse_rss_pub_ts(raw: Any, fallback_ts: int) -> int:
    text = str(raw or "").strip()
    if not text:
        return fallback_ts
    try:
        dt = email.utils.parsedate_to_datetime(text)
        if dt is not None:
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=UTC)
            return min(int(dt.astimezone(UTC).timestamp()), fallback_ts)
    except (TypeError, ValueError):
        pass
    try:
        dt = datetime.fromisoformat(text.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=UTC)
        return min(int(dt.astimezone(UTC).timestamp()), fallback_ts)
    except ValueError:
        return fallback_ts


def parse_yahoo_hk_rss(raw: bytes) -> list[dict[str, str]]:
    text = raw.lstrip(b"\xef\xbb\xbf").strip()
    if not text:
        return []
    root = ET.fromstring(text)

    def local(tag: str) -> str:
        return tag.split("}", 1)[-1].lower()

    entries: list[dict[str, str]] = []
    for item in root.iter():
        if local(item.tag) != "item":
            continue
        title = summary = link = pub = ""
        for child in item:
            lt = local(child.tag)
            if lt == "title" and child.text:
                title = child.text
            elif lt in ("description", "summary") and child.text and not summary:
                summary = child.text
            elif lt == "link" and child.text:
                link = child.text
            elif lt in ("pubdate", "date", "published") and child.text and not pub:
                pub = child.text
        if title.strip():
            entries.append({"title": title, "summary": summary, "url": link, "published": pub})
    return entries


def classify_hkex_announcement(title: str, summary: str) -> tuple[str, str, str]:
    """Classify Yahoo HKEX headline into closed taxonomy (event_type, sentiment, importance)."""
    combined = f"{title} {summary}".lower()

    def has_word(*words: str) -> bool:
        return any(re.search(rf"(?<![a-z0-9]){re.escape(w)}(?![a-z0-9])", combined) for w in words)

    if has_word("buyback", "repurchase", "share repurchase"):
        event_type = "buyback"
        importance = "high"
    elif has_word("annual report", "full-year results", "full year results"):
        event_type = "annual_report"
        importance = "high"
    elif has_word("interim report", "interim results", "half-year results"):
        event_type = "interim_report"
        importance = "high"
    elif has_word("earnings", "quarterly results", "q1", "q2", "q3", "q4", "revenue", "profit", "guidance"):
        event_type = "earnings"
        importance = "high"
    elif has_word("stock split", "share split"):
        event_type = "stock_split"
        importance = "high"
    elif has_word("dividend", "spin-off", "spinoff", "merger", "acquisition"):
        event_type = "corporate_action"
        importance = "medium"
    elif has_word("regulator", "antitrust", "sanction", "tariff", "ban", "probe", "lawsuit"):
        event_type = "regulation"
        importance = "high"
    else:
        event_type = "hkex_announcement"
        importance = "medium"

    pos_hits = sum(
        1
        for w in ("surge", "rally", "beat", "beats", "growth", "profit", "upgrade", "buyback", "record", "launch", "ai")
        if has_word(w)
    )
    neg_hits = sum(
        1
        for w in ("plunge", "drop", "slump", "miss", "misses", "loss", "downgrade", "cut", "tariff", "sanction", "probe", "lawsuit", "warning")
        if has_word(w)
    )
    sentiment = "positive" if pos_hits > neg_hits else "negative" if neg_hits > pos_hits else "neutral"
    return event_type, sentiment, importance


def collect_hkex_announcements(
    con: sqlite3.Connection,
    hkex_items: list[dict[str, Any]],
    collected_at: datetime,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Fetch Yahoo HK announcements/headlines for HKEX watchlist stocks into hkex_announcements."""
    now_i = int(collected_at.timestamp())
    rss_evidence: list[dict[str, Any]] = []
    for item in hkex_items:
        sym = str(item["symbol"]).strip().upper()
        cname = str(item.get("name") or sym).strip()[:120]
        req_path = f"/rss/2.0/headline?s={urllib.parse.quote(sym)}&region=HK&lang=en-US"
        url = f"{YAHOO_RSS_ORIGIN}{req_path}"
        try:
            raw = http_get_bytes(url, timeout=10.0)
            entries = parse_yahoo_hk_rss(raw)
        except Exception:
            continue
        rss_evidence.append(
            {
                "endpoint": "/rss/2.0/headline",
                "symbol": sym,
                "request_path": req_path,
                "sha256": sha256_bytes(raw),
                "bytes": len(raw),
            }
        )
        for entry in entries[:12]:
            title = _clean_html(entry.get("title", ""))[:220]
            if not title:
                continue
            summary = _clean_html(entry.get("summary", ""))[:400]
            link = str(entry.get("url") or "").strip()[:500]
            pub_ts = _parse_rss_pub_ts(entry.get("published"), now_i)
            event_type, sentiment, importance = classify_hkex_announcement(title, summary)
            dedup_base = f"{sym}|{link.split('?')[0].lower() if link else re.sub(r'[^a-z0-9]+', ' ', title.lower()).strip()}"
            ann_id = hashlib.sha256(dedup_base.encode("utf-8")).hexdigest()[:24]
            con.execute(
                """
                INSERT INTO hkex_announcements
                (announcement_id, symbol, company_name, title, summary, url,
                 published_ts, published_at, event_type, sentiment, importance, source, fetched_ts)
                VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)
                ON CONFLICT(announcement_id) DO UPDATE SET
                    fetched_ts = MIN(hkex_announcements.fetched_ts, excluded.fetched_ts),
                    title = excluded.title,
                    summary = excluded.summary,
                    event_type = excluded.event_type,
                    sentiment = excluded.sentiment,
                    importance = excluded.importance
                """,
                (
                    ann_id,
                    sym,
                    cname,
                    title,
                    summary,
                    link,
                    pub_ts,
                    iso_from_ts(pub_ts),
                    event_type,
                    sentiment,
                    importance,
                    "yahoo_hk_rss",
                    now_i,
                ),
            )
        time.sleep(0.08)

    cutoff = now_i - 120 * 86400
    con.execute("DELETE FROM hkex_announcements WHERE published_ts < ?", (cutoff,))
    con.commit()

    recent_cutoff = now_i - 90 * 86400
    rows = [
        dict(r)
        for r in con.execute(
            """
            SELECT announcement_id, symbol, company_name, title, summary, url,
                   published_ts, published_at, event_type, sentiment, importance, source, fetched_ts
            FROM hkex_announcements
            WHERE published_ts >= ? AND published_ts <= ?
            ORDER BY published_ts DESC, announcement_id ASC
            LIMIT 60
            """,
            (recent_cutoff, now_i),
        )
    ]
    return rows, rss_evidence


def compute_rsi14(closes: list[float]) -> float | None:
    if len(closes) < 15:
        return None
    gains: list[float] = []
    losses: list[float] = []
    for i in range(1, len(closes)):
        delta = closes[i] - closes[i - 1]
        gains.append(max(0.0, delta))
        losses.append(max(0.0, -delta))
    avg_gain = sum(gains[:14]) / 14.0
    avg_loss = sum(losses[:14]) / 14.0
    for i in range(14, len(gains)):
        avg_gain = (avg_gain * 13.0 + gains[i]) / 14.0
        avg_loss = (avg_loss * 13.0 + losses[i]) / 14.0
    if avg_loss == 0:
        return 100.0
    rs = avg_gain / avg_loss
    return round(100.0 - (100.0 / (1.0 + rs)), 2)


def compute_vol20d_pct(closes: list[float]) -> float | None:
    if len(closes) < 21:
        return None
    sub = closes[-21:]
    rets = [math.log(sub[i] / sub[i - 1]) for i in range(1, len(sub)) if sub[i - 1] > 0 and sub[i] > 0]
    if len(rets) < 10:
        return None
    mean = sum(rets) / len(rets)
    var = sum((r - mean) ** 2 for r in rets) / len(rets)
    return round(math.sqrt(var) * math.sqrt(252.0) * 100.0, 2)


def compute_pearson_corr(series_a: dict[str, float], series_b: dict[str, float], min_obs: int = 12) -> float | None:
    dates = sorted(set(series_a.keys()) & set(series_b.keys()))[-31:]
    if len(dates) < min_obs + 1:
        return None
    ra: list[float] = []
    rb: list[float] = []
    for i in range(1, len(dates)):
        a0, a1 = series_a[dates[i - 1]], series_a[dates[i]]
        b0, b1 = series_b[dates[i - 1]], series_b[dates[i]]
        if a0 > 0 and a1 > 0 and b0 > 0 and b1 > 0:
            ra.append((a1 / a0) - 1.0)
            rb.append((b1 / b0) - 1.0)
    if len(ra) < min_obs:
        return None
    ma = sum(ra) / len(ra)
    mb = sum(rb) / len(rb)
    cov = sum((x - ma) * (y - mb) for x, y in zip(ra, rb))
    va = math.sqrt(sum((x - ma) ** 2 for x in ra))
    vb = math.sqrt(sum((y - mb) ** 2 for y in rb))
    if va <= 0 or vb <= 0:
        return None
    return round(max(-1.0, min(1.0, cov / (va * vb))), 3)


def parse_market_cap(raw: str | None) -> float | None:
    if not raw:
        return None
    cleaned = re.sub(r"[^0-9.]", "", str(raw))
    val = safe_float(cleaned)
    return val


def fetch_hyperliquid_candles(coin: str, interval: str, days: int) -> list[dict[str, Any]]:
    now_ms = int(time.time() * 1000)
    payload = json.dumps(
        {
            "type": "candleSnapshot",
            "req": {
                "coin": coin,
                "interval": interval,
                "startTime": now_ms - days * 86400_000,
                "endTime": now_ms,
            },
        }
    ).encode("utf-8")
    req = urllib.request.Request(
        HYPERLIQUID_API,
        data=payload,
        headers={"Content-Type": "application/json", "User-Agent": USER_AGENT},
    )
    with urllib.request.urlopen(req, timeout=12.0) as resp:
        data = json.loads(resp.read(4 * 1024 * 1024).decode("utf-8"))
    return data if isinstance(data, list) else []


def collect_crypto_1h(con: sqlite3.Connection) -> int:
    inserted = 0
    for sym in CORE_CRYPTO_COINS:
        pair = f"{sym}USDT"
        batch = []
        url = f"{BINANCE_ORIGIN}/api/v3/klines?symbol={pair}&interval=1h&limit=1000"
        try:
            raw = http_get_bytes(url, timeout=10.0)
            rows = json.loads(raw.decode("utf-8"))
            if isinstance(rows, list):
                for k in rows:
                    if not isinstance(k, list) or len(k) < 6:
                        continue
                    ts = int(k[0]) // 1000
                    o, h, l, c, v = (safe_float(k[1]), safe_float(k[2]), safe_float(k[3]), safe_float(k[4]), safe_float(k[5]))
                    if None in (o, h, l, c, v):
                        continue
                    batch.append((sym, "crypto", ts, o, h, l, c, v))
        except Exception:
            batch = []

        if not batch:
            try:
                hl_rows = fetch_hyperliquid_candles(sym, "1h", days=60)
                for k in hl_rows:
                    if not isinstance(k, dict):
                        continue
                    ts = int(k.get("t", 0)) // 1000
                    o, h, l, c, v = (
                        safe_float(k.get("o")),
                        safe_float(k.get("h")),
                        safe_float(k.get("l")),
                        safe_float(k.get("c")),
                        safe_float(k.get("v")),
                    )
                    if ts <= 0 or None in (o, h, l, c, v):
                        continue
                    batch.append((sym, "crypto", ts, o, h, l, c, v))
            except Exception:
                continue

        if batch:
            con.executemany(
                "INSERT OR REPLACE INTO bars_1h(symbol, market, ts, open, high, low, close, volume) VALUES (?,?,?,?,?,?,?,?)",
                batch,
            )
            inserted += len(batch)
    # Retain up to 90 days of 1h bars for historical Timetable zooming & Event Study
    cutoff = int(time.time()) - 90 * 86400
    con.execute("DELETE FROM bars_1h WHERE ts < ?", (cutoff,))
    con.commit()
    return inserted


def collect_crypto_1d(con: sqlite3.Connection) -> dict[str, float]:
    """Fetch 200d daily candles for all 8 core crypto coins into bars_1d and return BTC close map."""
    now_i = int(time.time())
    btc_out: dict[str, float] = {}
    for sym in CORE_CRYPTO_COINS:
        pair = f"{sym}USDT"
        batch = []
        url = f"{BINANCE_ORIGIN}/api/v3/klines?symbol={pair}&interval=1d&limit=200"
        try:
            raw = http_get_bytes(url, timeout=10.0)
            rows = json.loads(raw.decode("utf-8"))
            if isinstance(rows, list):
                for k in rows:
                    if not isinstance(k, list) or len(k) < 6:
                        continue
                    dt_str = datetime.fromtimestamp(int(k[0]) // 1000, tz=UTC).strftime("%Y-%m-%d")
                    o, h, l, c, v = (safe_float(k[1]), safe_float(k[2]), safe_float(k[3]), safe_float(k[4]), safe_float(k[5]))
                    if None in (o, h, l, c, v) or c <= 0:
                        continue
                    batch.append((sym, dt_str, o, h, l, c, v, "USD", "Binance", now_i))
                    if sym == "BTC":
                        btc_out[dt_str] = c
        except Exception:
            batch = []

        if not batch:
            try:
                hl_rows = fetch_hyperliquid_candles(sym, "1d", days=200)
                for k in hl_rows:
                    if not isinstance(k, dict):
                        continue
                    ts = int(k.get("t", 0)) // 1000
                    o, h, l, c, v = (
                        safe_float(k.get("o")),
                        safe_float(k.get("h")),
                        safe_float(k.get("l")),
                        safe_float(k.get("c")),
                        safe_float(k.get("v")),
                    )
                    if ts <= 0 or None in (o, h, l, c, v) or c <= 0:
                        continue
                    dt_str = datetime.fromtimestamp(ts, tz=UTC).strftime("%Y-%m-%d")
                    batch.append((sym, dt_str, o, h, l, c, v, "USD", "Hyperliquid", now_i))
                    if sym == "BTC":
                        btc_out[dt_str] = c
            except Exception:
                continue

        if batch:
            con.executemany(
                """
                INSERT OR REPLACE INTO bars_1d
                (symbol, bar_date, open, high, low, close, volume, currency, exchange, updated_ts)
                VALUES (?,?,?,?,?,?,?,?,?,?)
                """,
                batch,
            )
    con.commit()
    return btc_out


def collect_intraday(con: sqlite3.Connection, watchlist: dict[str, Any]) -> dict[str, Any]:
    now_dt = utc_now()
    now_i = int(now_dt.timestamp())
    overlay_set = set(watchlist.get("overlaySymbols") or ["SPY", "QQQ", "NVDA", "ANT", "SKHY", "TSLA", "MSTR", "COIN", "GLD"])
    symbols_cfg = watchlist.get("symbols") or []
    quotes_ok = 0
    bars_1h_rows = 0
    hkex_1h_rows = 0
    hkex_items: list[dict[str, Any]] = []

    for item in symbols_cfg:
        sym = str(item["symbol"]).upper()
        grp = str(item.get("group") or "other")
        hkex = is_hkex_symbol(sym, grp)
        if hkex:
            hkex_items.append(item)
        want_1h = hkex or (sym in overlay_set)
        rng = "60d" if want_1h else "5d"
        url = f"{YAHOO_ORIGIN}/v8/finance/chart/{sym}?range={rng}&interval=1h"
        try:
            raw = http_get_bytes(url, timeout=8.0)
            meta, bars = parse_yahoo_chart(raw, bar_tz=HKT_TZ if hkex else None)
        except Exception:
            continue
        if want_1h and bars:
            market_tag = "hk_equity" if hkex else "us_equity"
            con.executemany(
                "INSERT OR REPLACE INTO bars_1h(symbol, market, ts, open, high, low, close, volume) VALUES (?,?,?,?,?,?,?,?)",
                [(sym, market_tag, b["ts"], b["open"], b["high"], b["low"], b["close"], b["volume"]) for b in bars],
            )
            bars_1h_rows += len(bars)
            if hkex:
                hkex_1h_rows += len(bars)
        price = safe_float(meta.get("regularMarketPrice")) or (bars[-1]["close"] if bars else None)
        prev = safe_float(meta.get("previousClose"))
        if prev is None and bars:
            latest_date = bars[-1]["date"]
            prev_day_bars = [b for b in bars if b["date"] < latest_date]
            if prev_day_bars:
                prev = prev_day_bars[-1]["close"]
        if prev is None:
            prev = safe_float(meta.get("chartPreviousClose"))
        chg = round(((price / prev) - 1.0) * 100.0, 2) if price and prev and prev > 0 else None
        exchange = "HKEX" if hkex else str(meta.get("fullExchangeName") or meta.get("exchangeName") or "US")
        currency = "HKD" if hkex else str(meta.get("currency") or "USD")
        if price:
            con.execute(
                """
                INSERT OR REPLACE INTO latest_quotes
                (symbol, name, sector_group, exchange, currency, price, prev_close, change_1d_pct, market_state, updated_ts)
                VALUES (?,?,?,?,?,?,?,?,?,?)
                """,
                (
                    sym,
                    str(item.get("name") or meta.get("shortName") or sym),
                    grp,
                    exchange,
                    currency,
                    round(price, 4),
                    round(prev, 4) if prev else None,
                    chg,
                    str(meta.get("marketState") or ""),
                    now_i,
                ),
            )
            quotes_ok += 1
        time.sleep(0.08)

    hkex_ann_count = 0
    if hkex_items:
        hkex_anns, _ = collect_hkex_announcements(con, hkex_items, now_dt)
        hkex_ann_count = len(hkex_anns)

    crypto_1h = collect_crypto_1h(con)
    con.execute("INSERT OR REPLACE INTO meta(k, v) VALUES ('last_intraday_ts', ?)", (str(now_i),))
    con.commit()
    return {
        "mode": "intraday",
        "quotesOk": quotes_ok,
        "equity1hRows": bars_1h_rows,
        "hkex1hRows": hkex_1h_rows,
        "hkexAnnouncements": hkex_ann_count,
        "crypto1hRows": crypto_1h,
    }


def collect_earnings(con: sqlite3.Connection, watchlist_symbols: set[str]) -> int:
    now_i = int(time.time())
    today = utc_now().date()
    saved = 0
    for offset in range(-21, 18):
        target_day = today + timedelta(days=offset)
        if target_day.weekday() >= 5:
            continue
        day_str = target_day.isoformat()
        url = f"{NASDAQ_ORIGIN}/api/calendar/earnings?date={day_str}"
        try:
            raw = http_get_bytes(url, timeout=8.0)
            payload = json.loads(raw.decode("utf-8"))
        except Exception:
            continue
        rows = (payload.get("data") or {}).get("rows") or []
        for row in rows:
            if not isinstance(row, dict):
                continue
            sym = str(row.get("symbol") or "").strip().upper()
            if not sym or not re.fullmatch(r"[A-Z0-9.-]{1,10}", sym):
                continue
            is_wl = sym in watchlist_symbols
            mcap = parse_market_cap(row.get("marketCap"))
            if not is_wl and (mcap is None or mcap < 50_000_000_000):
                continue
            raw_time = str(row.get("time") or "")
            session = (
                "pre-market"
                if "pre" in raw_time.lower()
                else "after-hours"
                if "after" in raw_time.lower()
                else "tbd"
            )
            con.execute(
                """
                INSERT OR REPLACE INTO earnings_calendar
                (symbol, report_date, session, company_name, eps_forecast, market_cap_usd, is_watchlist, updated_ts)
                VALUES (?,?,?,?,?,?,?,?)
                """,
                (
                    sym,
                    day_str,
                    session,
                    str(row.get("name") or sym)[:120],
                    str(row.get("epsForecast") or ""),
                    mcap,
                    1 if is_wl else 0,
                    now_i,
                ),
            )
            saved += 1
        time.sleep(0.1)
    # Prune > 120 days old earnings so historical timetable stays rich
    old_cutoff = (today - timedelta(days=120)).isoformat()
    con.execute("DELETE FROM earnings_calendar WHERE report_date < ?", (old_cutoff,))
    con.commit()
    return saved


def rebuild_calendar_events(con: sqlite3.Connection, macro_path: Path) -> int:
    now_i = int(time.time())
    today = utc_now().date()
    con.execute("DELETE FROM calendar_events")
    count = 0

    # 1. Official Macro Calendar
    if macro_path.is_file():
        macro_doc = json.loads(macro_path.read_text(encoding="utf-8"))
        for ev in macro_doc.get("events", []):
            occ_at = str(ev["occurredAt"])
            dt = datetime.fromisoformat(occ_at.replace("Z", "+00:00")).astimezone(UTC)
            con.execute(
                """
                INSERT OR REPLACE INTO calendar_events
                (event_id, category, swimlane, title, summary, symbols_json, occurred_ts, occurred_at,
                 direction, severity, lead_minutes, decay_minutes, source, updated_ts)
                VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                """,
                (
                    str(ev["id"]),
                    str(ev.get("category") or "MACRO"),
                    "macro",
                    str(ev["title"]),
                    str(ev.get("summary") or ""),
                    json.dumps(ev.get("symbols") or ["SPY", "BTC"]),
                    int(dt.timestamp()),
                    iso_z(dt),
                    "volatility",
                    str(ev.get("severity") or "high"),
                    int(ev.get("leadMinutes") or 120),
                    int(ev.get("decayMinutes") or 720),
                    "official_macro_calendar",
                    now_i,
                ),
            )
            count += 1

    # 2. Earnings Calendar -> us_equity swimlane
    for row in con.execute("SELECT * FROM earnings_calendar"):
        day = date.fromisoformat(str(row["report_date"]))
        session = str(row["session"])
        # Approximate US pre-market 12:30 UTC, after-hours 21:05 UTC, tbd 21:00 UTC
        hour, minute = (12, 30) if session == "pre-market" else (21, 5) if session == "after-hours" else (21, 0)
        dt = datetime(day.year, day.month, day.day, hour, minute, tzinfo=UTC)
        sym = str(row["symbol"])
        is_wl = bool(row["is_watchlist"])
        session_cn = "盘前" if session == "pre-market" else "盘后" if session == "after-hours" else "待定"
        eps = str(row["eps_forecast"] or "—")
        mcap_b = f" · 市值 ${row['market_cap_usd'] / 1e9:.0f}B" if row["market_cap_usd"] else ""
        con.execute(
            """
            INSERT OR REPLACE INTO calendar_events
            (event_id, category, swimlane, title, summary, symbols_json, occurred_ts, occurred_at,
             direction, severity, lead_minutes, decay_minutes, source, updated_ts)
            VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)
            """,
            (
                f"earnings:{sym}:{row['report_date']}",
                "EARNINGS",
                "us_equity",
                f"{sym} 财报发布（{session_cn}）",
                f"{row['company_name']} · EPS 预期 {eps}{mcap_b}",
                json.dumps([sym, "QQQ" if is_wl else "SPY"]),
                int(dt.timestamp()),
                iso_z(dt),
                "volatility",
                "high" if is_wl else "medium",
                120,
                2880 if is_wl else 1440,
                "nasdaq_earnings_calendar",
                now_i,
            ),
        )
        count += 1

    # 3. Deribit weekly/monthly BTC & ETH options expiry (Fridays 08:00 UTC, past 120d to +45d)
    for offset in range(-120, 46):
        day = today + timedelta(days=offset)
        if day.weekday() != 4:  # Friday
            continue
        next_week = day + timedelta(days=7)
        is_monthly = next_week.month != day.month
        is_quarterly = is_monthly and day.month in (3, 6, 9, 12)
        dt = datetime(day.year, day.month, day.day, 8, 0, tzinfo=UTC)
        kind = "季度大交割" if is_quarterly else "月度大交割" if is_monthly else "周度期权交割"
        con.execute(
            """
            INSERT OR REPLACE INTO calendar_events
            (event_id, category, swimlane, title, summary, symbols_json, occurred_ts, occurred_at,
             direction, severity, lead_minutes, decay_minutes, source, updated_ts)
            VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)
            """,
            (
                f"deribit:expiry:{day.isoformat()}",
                "CRYPTO_OPEX",
                "macro",
                f"Deribit BTC/ETH {kind} (08:00 UTC)",
                "加密期权集中交割窗口，最大痛点与 Gamma 挤压常在交割前 4–8h 放大波动",
                json.dumps(["BTC", "ETH"]),
                int(dt.timestamp()),
                iso_z(dt),
                "volatility",
                "critical" if is_quarterly else "high" if is_monthly else "medium",
                240 if is_monthly else 120,
                360 if is_monthly else 180,
                "deribit_expiry_schedule",
                now_i,
            ),
        )
        count += 1

    con.commit()
    return count


def emit_phase4_staging_batch(
    data_root: Path,
    collected_at: datetime,
    symbols_ordered: list[str],
    meta_by_sym: dict[str, dict[str, Any]],
    bars_by_sym: dict[str, list[dict[str, Any]]],
    metrics_by_sym: dict[str, dict[str, Any]],
    responses_evidence: list[dict[str, Any]],
) -> dict[str, Any]:
    """Emit canonical Phase 4 staging NDJSON + audited receipt for yahoo_finance_public."""
    staging_dir = data_root / "staging" / "incoming"
    receipts_dir = data_root / "receipts" / "incoming"
    if not staging_dir.is_dir() or not receipts_dir.is_dir():
        raise RuntimeError(f"Phase 4 incoming dirs missing under {data_root}")

    collected_iso = iso_z(collected_at)
    today_utc = collected_at.date()
    envelopes: list[dict[str, Any]] = []
    counts = {"instruments": 0, "market_bars": 0, "market_metrics": 0, "source_state": 0}
    last_bar_close_dt: datetime | None = None

    for sym in symbols_ordered:
        meta = meta_by_sym.get(sym, {})
        bars = bars_by_sym.get(sym, [])
        # Keep strictly closed US regular session daily bars (close_dt <= collected_at) up to last 14 sessions
        closed_bars: list[tuple[dict[str, Any], datetime, datetime]] = []
        for b in bars:
            d = date.fromisoformat(b["date"])
            open_dt = datetime(d.year, d.month, d.day, 9, 30, tzinfo=ET_TZ).astimezone(UTC)
            close_dt = datetime(d.year, d.month, d.day, 16, 0, tzinfo=ET_TZ).astimezone(UTC)
            if close_dt <= collected_at:
                closed_bars.append((b, open_dt, close_dt))
        closed_bars = closed_bars[-14:]
        if not closed_bars:
            continue
        exchange = str(meta.get("fullExchangeName") or meta.get("exchangeName") or "US")[:64]
        name = str(meta.get("displayName") or meta.get("shortName") or sym)[:100]

        inst_rec = {
            "instrument_id": f"equity:{sym}",
            "symbol": sym,
            "name": name,
            "asset_class": "equity",
            "exchange": exchange,
            "currency": "USD",
            "active": True,
            "effective_time": collected_iso,
            "event_time": collected_iso,
            "available_at": collected_iso,
            "source": "yahoo_finance_public",
            "source_record_id": f"yahoo-instrument:{sym}:{today_utc.isoformat()}",
            "ingested_at": collected_iso,
            "schema_version": 1,
        }
        envelopes.append({"dataset": "instruments", "record": inst_rec})
        counts["instruments"] += 1

        for b, open_dt, close_dt in closed_bars:
            d_iso = b["date"]
            open_iso = iso_z(open_dt)
            close_iso = iso_z(close_dt)
            if last_bar_close_dt is None or close_dt > last_bar_close_dt:
                last_bar_close_dt = close_dt
            bar_rec = {
                "symbol": sym,
                "asset_class": "equity",
                "exchange": exchange,
                "interval": "1d",
                "open_time": open_iso,
                "close_time": close_iso,
                "event_time": close_iso,
                "available_at": collected_iso,
                "currency": "USD",
                "open": f"{b['open']:.4f}",
                "high": f"{b['high']:.4f}",
                "low": f"{b['low']:.4f}",
                "close": f"{b['close']:.4f}",
                "volume": f"{b['volume']:.2f}",
                "source": "yahoo_finance_public",
                "source_record_id": f"yahoo-bar-1d:{sym}:{d_iso}",
                "ingested_at": collected_iso,
                "schema_version": 1,
            }
            envelopes.append({"dataset": "market_bars", "record": bar_rec})
            counts["market_bars"] += 1

        m = metrics_by_sym.get(sym, {})
        metric_specs = [
            ("last_price", m.get("price"), "USD"),
            ("price_change_pct_24h", m.get("change_1d_pct"), "pct"),
            ("volatility_20d", m.get("volatility_20d_pct"), "pct"),
            ("sma_20", m.get("sma_20"), "USD"),
            ("rsi_14", m.get("rsi_14"), "index"),
        ]
        for metric_name, val, unit in metric_specs:
            if val is None or not math.isfinite(float(val)):
                continue
            m_rec = {
                "symbol": sym,
                "asset_class": "equity",
                "exchange": exchange,
                "metric_time": collected_iso,
                "event_time": collected_iso,
                "available_at": collected_iso,
                "metric_name": metric_name,
                "value": f"{float(val):.4f}",
                "unit": unit,
                "interval": "1d",
                "source": "yahoo_finance_public",
                "source_record_id": f"yahoo-metric:{sym}:{metric_name}:{today_utc.isoformat()}",
                "ingested_at": collected_iso,
                "schema_version": 1,
            }
            envelopes.append({"dataset": "market_metrics", "record": m_rec})
            counts["market_metrics"] += 1

    if counts["market_bars"] == 0:
        raise RuntimeError("No closed US equity bars available for Phase 4 emission")

    for ds_name, event_dt in (
        ("instruments", collected_at),
        ("market_bars", last_bar_close_dt or collected_at),
        ("market_metrics", collected_at),
    ):
        event_iso = iso_z(event_dt)
        freshness_s = max(0, int((collected_at - event_dt).total_seconds()))
        ss_rec = {
            "source": "yahoo_finance_public",
            "dataset_name": ds_name,
            "status": "healthy",
            "observed_at": collected_iso,
            "event_time": collected_iso,
            "available_at": collected_iso,
            "last_success_at": collected_iso,
            "last_event_time": event_iso,
            "freshness_seconds": freshness_s,
            "error_count": 0,
            "message": f"Collected {counts[ds_name]} US equity rows for {ds_name}",
            "source_record_id": f"yahoo-state:{ds_name}:{today_utc.isoformat()}",
            "ingested_at": collected_iso,
            "schema_version": 1,
        }
        envelopes.append({"dataset": "source_state", "record": ss_rec})
        counts["source_state"] += 1

    envelopes.sort(key=lambda env: (env["dataset"], env["record"]["source"], env["record"]["source_record_id"]))
    lines = [canonical_json_bytes(env) for env in envelopes]
    batch_bytes = b"\n".join(lines) + b"\n"
    digest = sha256_bytes(batch_bytes)
    batch_name = f"batch-{digest}.ndjson"
    receipt_name = f"receipt-{digest}.json"

    receipt = {
        "manifest_version": 1,
        "batch_id": f"yahoo-public-{digest}",
        "source": "yahoo_finance_public",
        "provider": "Yahoo Finance",
        "origin": YAHOO_ORIGIN,
        "normalization_contract": {"name": "sam-research-core", "schema_version": 1},
        "collected_at": collected_iso,
        "coverage": {
            "symbols": symbols_ordered,
            "normalized_symbols": {s: s for s in symbols_ordered},
            "kline_interval": "1d",
            "lookback_days": 14,
            "ticker_window": "1d-close",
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
        "responses": responses_evidence,
        "provenance": {
            "authority": "public_market_data",
            "authentication": "none",
            "trading_capability": "none",
        },
    }
    receipt_bytes = canonical_json_bytes(receipt) + b"\n"

    # Commit batch first, receipt last (commit marker)
    atomic_write_bytes(staging_dir / batch_name, batch_bytes, mode=0o640)
    atomic_write_bytes(receipts_dir / receipt_name, receipt_bytes, mode=0o640)
    return {"batch": batch_name, "receipt": receipt_name, "totalRows": sum(counts.values()), "byDataset": counts}


def emit_phase4_hkex_batch(
    data_root: Path,
    collected_at: datetime,
    symbols_ordered: list[str],
    meta_by_sym: dict[str, dict[str, Any]],
    bars_by_sym: dict[str, list[dict[str, Any]]],
    announcements: list[dict[str, Any]],
    responses_evidence: list[dict[str, Any]],
) -> dict[str, Any]:
    """Emit canonical Phase 4 staging NDJSON + audited receipt for hkex_public."""
    staging_dir = data_root / "staging" / "incoming"
    receipts_dir = data_root / "receipts" / "incoming"
    if not staging_dir.is_dir() or not receipts_dir.is_dir():
        raise RuntimeError(f"Phase 4 incoming dirs missing under {data_root}")

    collected_iso = iso_z(collected_at)
    today_utc = collected_at.date().isoformat()
    envelopes: list[dict[str, Any]] = []
    counts = {"instruments": 0, "market_bars": 0, "news_events": 0, "source_state": 0}
    last_bar_close_dt: datetime | None = None
    latest_news_dt: datetime | None = None
    emitted_syms: set[str] = set()
    eff_iso = "2026-01-01T00:00:00Z"

    for sym in symbols_ordered:
        meta = meta_by_sym.get(sym, {})
        bars = bars_by_sym.get(sym, [])
        # Strictly closed HKEX regular trading sessions (09:30–16:00 HKT) up to last 14 sessions
        closed_bars: list[tuple[dict[str, Any], datetime, datetime]] = []
        for b in bars:
            d = date.fromisoformat(b["date"])
            open_dt = datetime(d.year, d.month, d.day, 9, 30, tzinfo=HKT_TZ).astimezone(UTC)
            close_dt = datetime(d.year, d.month, d.day, 16, 0, tzinfo=HKT_TZ).astimezone(UTC)
            if close_dt <= collected_at:
                closed_bars.append((b, open_dt, close_dt))
        closed_bars = closed_bars[-14:]
        if not closed_bars:
            continue

        emitted_syms.add(sym)
        name = str(meta.get("displayName") or meta.get("shortName") or sym)[:100]
        inst_rec = {
            "instrument_id": f"equity:{sym}",
            "symbol": sym,
            "name": name,
            "asset_class": "equity",
            "exchange": "HKEX",
            "currency": "HKD",
            "active": True,
            "effective_time": eff_iso,
            "event_time": eff_iso,
            "available_at": eff_iso,
            "source": "hkex_public",
            "source_record_id": f"hkex-instrument:{sym}",
            "ingested_at": collected_iso,
            "schema_version": 1,
        }
        envelopes.append({"dataset": "instruments", "record": inst_rec})
        counts["instruments"] += 1

        for b, open_dt, close_dt in closed_bars:
            d_iso = b["date"]
            open_iso = iso_z(open_dt)
            close_iso = iso_z(close_dt)
            if last_bar_close_dt is None or close_dt > last_bar_close_dt:
                last_bar_close_dt = close_dt
            bar_rec = {
                "symbol": sym,
                "asset_class": "equity",
                "exchange": "HKEX",
                "interval": "1d",
                "open_time": open_iso,
                "close_time": close_iso,
                "event_time": close_iso,
                "available_at": close_iso,
                "currency": "HKD",
                "open": f"{b['open']:.4f}",
                "high": f"{b['high']:.4f}",
                "low": f"{b['low']:.4f}",
                "close": f"{b['close']:.4f}",
                "volume": f"{b['volume']:.2f}",
                "source": "hkex_public",
                "source_record_id": f"hkex-bar-1d:{sym}:{d_iso}",
                "ingested_at": collected_iso,
                "schema_version": 1,
            }
            envelopes.append({"dataset": "market_bars", "record": bar_rec})
            counts["market_bars"] += 1

    if counts["market_bars"] == 0:
        raise RuntimeError("No closed HKEX bars available for Phase 4 emission")

    seen_news_ids: set[str] = set()
    for ann in announcements:
        sym = str(ann["symbol"]).strip().upper()
        if sym not in emitted_syms:
            continue
        ann_id = str(ann["announcement_id"])
        news_id = f"hkex:{ann_id}"
        if news_id in seen_news_ids:
            continue
        seen_news_ids.add(news_id)
        pub_dt = datetime.fromtimestamp(int(ann["published_ts"]), tz=UTC)
        if pub_dt > collected_at:
            pub_dt = collected_at
        if latest_news_dt is None or pub_dt > latest_news_dt:
            latest_news_dt = pub_dt
        pub_iso = iso_z(pub_dt)
        news_rec = {
            "news_id": news_id,
            "symbol": sym,
            "entity": str(ann.get("company_name") or sym)[:120],
            "title": str(ann["title"])[:200],
            "content": str(ann.get("summary") or ann["title"])[:400],
            "published_time": pub_iso,
            "event_time": pub_iso,
            "available_at": pub_iso,
            "event_type": str(ann.get("event_type") or "hkex_announcement"),
            "sentiment": str(ann.get("sentiment") or "neutral"),
            "importance": str(ann.get("importance") or "medium"),
            "confidence": 0.85,
            "language": "zh" if re.search(r"[\u4e00-\u9fff]", str(ann["title"])) else "en",
            "canonical_url": str(ann.get("url") or "") or None,
            "source": "hkex_public",
            "source_record_id": f"hkex-ann:{sym}:{ann_id}",
            "ingested_at": collected_iso,
            "schema_version": 1,
        }
        envelopes.append({"dataset": "news_events", "record": news_rec})
        counts["news_events"] += 1

    state_targets: list[tuple[str, datetime]] = [
        ("instruments", collected_at),
        ("market_bars", last_bar_close_dt or collected_at),
    ]
    if counts["news_events"] > 0:
        state_targets.append(("news_events", latest_news_dt or collected_at))

    for ds_name, event_dt in state_targets:
        event_iso = iso_z(event_dt)
        freshness_s = max(0, int((collected_at - event_dt).total_seconds()))
        ss_rec = {
            "source": "hkex_public",
            "dataset_name": ds_name,
            "status": "healthy",
            "observed_at": collected_iso,
            "event_time": collected_iso,
            "available_at": collected_iso,
            "last_success_at": collected_iso,
            "last_event_time": event_iso,
            "freshness_seconds": freshness_s,
            "error_count": 0,
            "message": f"Collected {counts[ds_name]} HKEX rows for {ds_name}",
            "source_record_id": f"hkex-state:{ds_name}:{today_utc}",
            "ingested_at": collected_iso,
            "schema_version": 1,
        }
        envelopes.append({"dataset": "source_state", "record": ss_rec})
        counts["source_state"] += 1

    by_dataset = {k: v for k, v in counts.items() if v > 0}
    ordered_emitted = [s for s in symbols_ordered if s in emitted_syms]
    filtered_responses = [r for r in responses_evidence if r["symbol"] in emitted_syms]
    envelopes.sort(key=lambda env: (env["dataset"], env["record"]["source"], env["record"]["source_record_id"]))
    batch_bytes = b"".join(canonical_json_bytes(env) + b"\n" for env in envelopes)
    digest = sha256_bytes(batch_bytes)
    batch_name = f"batch-{digest}.ndjson"
    receipt_name = f"receipt-{digest}.json"

    receipt = {
        "manifest_version": 1,
        "batch_id": f"hkex-public-{digest}",
        "source": "hkex_public",
        "provider": "HKEX via Yahoo Finance",
        "origin": YAHOO_ORIGIN,
        "normalization_contract": {"name": "sam-research-core", "schema_version": 1},
        "collected_at": collected_iso,
        "coverage": {
            "symbols": ordered_emitted,
            "normalized_symbols": {s: s for s in ordered_emitted},
            "kline_interval": "1d",
            "lookback_days": 14,
            "ticker_window": "1d-close",
        },
        "records": {
            "total": sum(by_dataset.values()),
            "by_dataset": by_dataset,
        },
        "staging": {
            "file": batch_name,
            "sha256": digest,
            "bytes": len(batch_bytes),
        },
        "responses": filtered_responses,
        "provenance": {
            "authority": "public_hkex_market_data",
            "authentication": "none",
            "trading_capability": "none",
        },
    }
    receipt_bytes = canonical_json_bytes(receipt) + b"\n"

    # Commit batch first, receipt last (commit marker)
    atomic_write_bytes(staging_dir / batch_name, batch_bytes, mode=0o640)
    atomic_write_bytes(receipts_dir / receipt_name, receipt_bytes, mode=0o640)
    return {"batch": batch_name, "receipt": receipt_name, "totalRows": sum(by_dataset.values()), "byDataset": by_dataset}


def collect_daily(con: sqlite3.Connection, watchlist: dict[str, Any], emit_phase4: bool, data_root: Path) -> dict[str, Any]:
    collected_at = utc_now()
    now_i = int(collected_at.timestamp())
    symbols_cfg = watchlist.get("symbols") or []
    watchlist_set = {str(item["symbol"]).upper() for item in symbols_cfg if not is_hkex_symbol(str(item["symbol"]), str(item.get("group") or ""))}
    hkex_items = [item for item in symbols_cfg if is_hkex_symbol(str(item["symbol"]), str(item.get("group") or ""))]

    btc_1d = collect_crypto_1d(con)
    bars_by_sym: dict[str, list[dict[str, Any]]] = {}
    meta_by_sym: dict[str, dict[str, Any]] = {}
    us_responses_evidence: list[dict[str, Any]] = []
    hkex_responses_evidence: list[dict[str, Any]] = []
    us_symbols_succeeded: list[str] = []
    hkex_symbols_succeeded: list[str] = []

    for item in symbols_cfg:
        sym = str(item["symbol"]).upper()
        grp = str(item.get("group") or "other")
        hkex = is_hkex_symbol(sym, grp)
        req_path = f"/v8/finance/chart/{sym}?range=6mo&interval=1d"
        url = f"{YAHOO_ORIGIN}{req_path}"
        try:
            raw = http_get_bytes(url, timeout=10.0)
            meta, bars = parse_yahoo_chart(raw, bar_tz=HKT_TZ if hkex else None)
        except Exception:
            continue
        if not bars:
            continue
        # Deduplicate by date keeping last bar
        by_date: dict[str, dict[str, Any]] = {}
        for b in bars:
            by_date[b["date"]] = b
        dedup_bars = [by_date[d] for d in sorted(by_date.keys())]
        meta["displayName"] = str(item.get("name") or meta.get("shortName") or sym)
        meta["sectorGroup"] = grp
        meta_by_sym[sym] = meta
        bars_by_sym[sym] = dedup_bars
        resp_ev = {
            "endpoint": f"/v8/finance/chart/{sym}",
            "symbol": sym,
            "request_path": req_path,
            "sha256": sha256_bytes(raw),
            "bytes": len(raw),
        }
        if hkex:
            hkex_symbols_succeeded.append(sym)
            hkex_responses_evidence.append(resp_ev)
        else:
            us_symbols_succeeded.append(sym)
            us_responses_evidence.append(resp_ev)

        exchange = "HKEX" if hkex else str(meta.get("fullExchangeName") or meta.get("exchangeName") or "US")
        currency = "HKD" if hkex else str(meta.get("currency") or "USD")
        con.executemany(
            """
            INSERT OR REPLACE INTO bars_1d
            (symbol, bar_date, open, high, low, close, volume, currency, exchange, updated_ts)
            VALUES (?,?,?,?,?,?,?,?,?,?)
            """,
            [(sym, b["date"], b["open"], b["high"], b["low"], b["close"], b["volume"], currency, exchange, now_i) for b in dedup_bars],
        )

        price = safe_float(meta.get("regularMarketPrice")) or dedup_bars[-1]["close"]
        prev = dedup_bars[-2]["close"] if len(dedup_bars) >= 2 else safe_float(meta.get("chartPreviousClose"))
        chg_1d = round(((price / prev) - 1.0) * 100.0, 2) if prev and prev > 0 else None
        con.execute(
            """
            INSERT OR REPLACE INTO latest_quotes
            (symbol, name, sector_group, exchange, currency, price, prev_close, change_1d_pct, market_state, updated_ts)
            VALUES (?,?,?,?,?,?,?,?,?,?)
            """,
            (sym, meta["displayName"], meta["sectorGroup"], exchange, currency, round(price, 4), round(prev, 4) if prev else None, chg_1d, str(meta.get("marketState") or ""), now_i),
        )
        time.sleep(0.1)

    hkex_announcements: list[dict[str, Any]] = []
    hkex_rss_evidence: list[dict[str, Any]] = []
    if hkex_items:
        hkex_announcements, hkex_rss_evidence = collect_hkex_announcements(con, hkex_items, collected_at)

    # Compute SPY 20d return for Relative Strength
    spy_bars = bars_by_sym.get("SPY") or []
    spy_20d_ret: float | None = None
    if len(spy_bars) >= 21 and spy_bars[-21]["close"] > 0:
        spy_20d_ret = ((spy_bars[-1]["close"] / spy_bars[-21]["close"]) - 1.0) * 100.0

    metrics_by_sym: dict[str, dict[str, Any]] = {}
    for sym, bars in bars_by_sym.items():
        closes = [b["close"] for b in bars]
        vols = [b["volume"] for b in bars]
        last_close = closes[-1]
        c1d = round(((closes[-1] / closes[-2]) - 1.0) * 100.0, 2) if len(closes) >= 2 and closes[-2] > 0 else None
        c5d = round(((closes[-1] / closes[-6]) - 1.0) * 100.0, 2) if len(closes) >= 6 and closes[-6] > 0 else None
        c20d = round(((closes[-1] / closes[-21]) - 1.0) * 100.0, 2) if len(closes) >= 21 and closes[-21] > 0 else None
        rsi14 = compute_rsi14(closes)
        sma20 = round(sum(closes[-20:]) / 20.0, 4) if len(closes) >= 20 else None
        sma50 = round(sum(closes[-50:]) / 50.0, 4) if len(closes) >= 50 else None
        vol20 = compute_vol20d_pct(closes)
        vol_ratio = None
        if len(vols) >= 20:
            avg20 = sum(vols[-20:]) / 20.0
            if avg20 > 0:
                vol_ratio = round(vols[-1] / avg20, 2)
        rs_spy = round(c20d - spy_20d_ret, 2) if c20d is not None and spy_20d_ret is not None else None
        sym_close_map = {b["date"]: b["close"] for b in bars}
        corr_btc = compute_pearson_corr(sym_close_map, btc_1d) if btc_1d else None

        m_row = {
            "as_of_date": bars[-1]["date"],
            "price": round(last_close, 4),
            "change_1d_pct": c1d,
            "change_5d_pct": c5d,
            "change_20d_pct": c20d,
            "rsi_14": rsi14,
            "sma_20": sma20,
            "sma_50": sma50,
            "volatility_20d_pct": vol20,
            "volume_ratio_20d": vol_ratio,
            "rs_vs_spy_20d_pct": rs_spy,
            "corr_btc_30d": corr_btc,
            "bar_count": len(bars),
        }
        metrics_by_sym[sym] = m_row
        con.execute(
            """
            INSERT OR REPLACE INTO equity_metrics
            (symbol, as_of_date, price, change_1d_pct, change_5d_pct, change_20d_pct,
             rsi_14, sma_20, sma_50, volatility_20d_pct, volume_ratio_20d,
             rs_vs_spy_20d_pct, corr_btc_30d, bar_count, updated_ts)
            VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
            """,
            (
                sym,
                m_row["as_of_date"],
                m_row["price"],
                c1d,
                c5d,
                c20d,
                rsi14,
                sma20,
                sma50,
                vol20,
                vol_ratio,
                rs_spy,
                corr_btc,
                len(bars),
                now_i,
            ),
        )

    earnings_saved = collect_earnings(con, watchlist_set)
    calendar_total = rebuild_calendar_events(con, MACRO_PATH)
    con.execute("INSERT OR REPLACE INTO meta(k, v) VALUES ('last_daily_ts', ?)", (str(now_i),))
    con.commit()

    phase4_res = None
    phase4_hkex_res = None
    if emit_phase4 and us_symbols_succeeded:
        phase4_res = emit_phase4_staging_batch(
            data_root=data_root,
            collected_at=collected_at,
            symbols_ordered=us_symbols_succeeded,
            meta_by_sym=meta_by_sym,
            bars_by_sym=bars_by_sym,
            metrics_by_sym=metrics_by_sym,
            responses_evidence=us_responses_evidence,
        )
    if emit_phase4 and hkex_symbols_succeeded:
        phase4_hkex_res = emit_phase4_hkex_batch(
            data_root=data_root,
            collected_at=collected_at,
            symbols_ordered=hkex_symbols_succeeded,
            meta_by_sym=meta_by_sym,
            bars_by_sym=bars_by_sym,
            announcements=hkex_announcements,
            responses_evidence=hkex_responses_evidence + hkex_rss_evidence,
        )

    return {
        "mode": "daily",
        "symbolsOk": len(us_symbols_succeeded) + len(hkex_symbols_succeeded),
        "usSymbolsOk": len(us_symbols_succeeded),
        "hkexSymbolsOk": len(hkex_symbols_succeeded),
        "hkexAnnouncements": len(hkex_announcements),
        "earningsSaved": earnings_saved,
        "calendarEvents": calendar_total,
        "phase4": phase4_res,
        "phase4Hkex": phase4_hkex_res,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="Collect US equities, 1h overlays, and macro/earnings calendars.")
    parser.add_argument("--mode", choices=("intraday", "daily", "all"), default="all")
    parser.add_argument("--db", type=Path, default=DEFAULT_DB)
    parser.add_argument("--watchlist", type=Path, default=WATCHLIST_PATH)
    parser.add_argument("--emit-phase4", action="store_true")
    parser.add_argument("--data-root", type=Path, default=Path("/srv/sam-trader-data"))
    args = parser.parse_args()

    watchlist = json.loads(args.watchlist.read_text(encoding="utf-8"))
    con = init_db(args.db)
    try:
        out: dict[str, Any] = {}
        if args.mode in ("daily", "all"):
            out["daily"] = collect_daily(con, watchlist, args.emit_phase4, args.data_root)
        if args.mode in ("intraday", "all"):
            out["intraday"] = collect_intraday(con, watchlist)
        print(json.dumps(out, ensure_ascii=False))
    finally:
        con.close()


if __name__ == "__main__":
    main()
