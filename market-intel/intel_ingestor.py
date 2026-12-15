#!/usr/bin/env python3
"""Sam Trader Phase 3A Pluggable News Collector (Zero-Key Public + Commercial Hot-Plug).

Runs on the host as an unprivileged user (pure Python 3.11+ stdlib, zero new containers):
  - Active zero-key public adapters:
      1. yahoo_public  : Yahoo Finance ticker headline RSS (core US equities & BTC/ETH/SOL)
      2. official_rss  : Federal Reserve + SEC official press releases RSS
      3. crypto_rss    : Cointelegraph + Decrypt + The Block public RSS feeds
  - Hot-pluggable commercial adapters (reads /srv/sam-trader/secrets/news-provider.env, 0600, host-only):
      4. benzinga      : BENZINGA_API_KEY
      5. polygon       : POLYGON_API_KEY
      6. newsapi       : NEWSAPI_API_KEY

Writes deduplicated news & honest provider adapter status into:
  /srv/sam-trader/market-intel/data/intel_hot.sqlite (SQLite WAL, 90-day retention).
"""
from __future__ import annotations

import argparse
import email.utils
import hashlib
import html
import json
import os
import re
import sqlite3
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from abc import ABC, abstractmethod
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any


BASE_DIR = Path(__file__).resolve().parent
DEFAULT_DB = BASE_DIR / "data" / "intel_hot.sqlite"
DEFAULT_WATCHLIST = BASE_DIR / "watchlist.json"
DEFAULT_SECRET_ENV = Path("/srv/sam-trader/secrets/news-provider.env")
DEFAULT_DATA_ROOT = Path("/srv/sam-trader-data")
USER_AGENT = "SamTraderMarketIntel/3.0 (RaspberryPi; ResearchOnly; contact=local@sam-trader)"

CORE_CRYPTO = ("BTC", "ETH", "SOL", "HYPE", "ZEC", "DOGE", "SUI", "TRX", "XRP", "BNB")
YAHOO_GROUPS = (
    ("SPY", "QQQ", "TLT", "GLD", "NVDA", "AMD", "AVGO", "TSM"),
    ("AAPL", "MSFT", "META", "AMZN", "GOOGL", "TSLA", "PLTR", "MU"),
    ("MSTR", "COIN", "IBIT", "MARA", "HOOD"),
    ("BTC-USD", "ETH-USD", "SOL-USD"),
)

ENTITY_ALIASES: tuple[tuple[str, str], ...] = (
    ("bitcoin", "BTC"),
    ("ethereum", "ETH"),
    ("ether", "ETH"),
    ("solana", "SOL"),
    ("hyperliquid", "HYPE"),
    ("dogecoin", "DOGE"),
    ("zcash", "ZEC"),
    ("ripple", "XRP"),
    ("nvidia", "NVDA"),
    ("anthropic", "ANT"),
    ("sk hynix", "SKHY"),
    ("apple", "AAPL"),
    ("microsoft", "MSFT"),
    ("tesla", "TSLA"),
    ("amazon", "AMZN"),
    ("alphabet", "GOOGL"),
    ("google", "GOOGL"),
    ("meta platforms", "META"),
    ("broadcom", "AVGO"),
    ("micron", "MU"),
    ("tsmc", "TSM"),
    ("coinbase", "COIN"),
    ("microstrategy", "MSTR"),
    ("palantir", "PLTR"),
    ("robinhood", "HOOD"),
    ("blackrock", "IBIT"),
    ("s&p 500", "SPY"),
    ("nasdaq", "QQQ"),
    ("federal reserve", "SPY"),
    ("fomc", "SPY"),
    ("treasury", "TLT"),
    ("tencent", "0700.HK"),
    ("alibaba", "9988.HK"),
    ("meituan", "3690.HK"),
    ("xiaomi", "1810.HK"),
    ("smic", "0981.HK"),
    ("baidu", "9888.HK"),
    ("jd.com", "9618.HK"),
    ("lenovo", "0992.HK"),
)

URGENT_KEYWORDS = (
    "hack",
    "hacked",
    "exploit",
    "drained",
    "depeg",
    "bankruptcy",
    "insolvent",
    "subpoena",
    "indicted",
    "charges",
    "emergency",
    "rate cut",
    "rate hike",
    "fomc",
    "cpi",
    "payroll",
    "tariff",
    "sanction",
    "etf approved",
    "sec approves",
    "sec sues",
    "sec charges",
    "liquidation",
    "circuit breaker",
    "flash crash",
    "guidance cut",
    "beats estimates",
    "misses estimates",
)

POSITIVE_WORDS = (
    "surge",
    "surges",
    "rally",
    "rallies",
    "beat",
    "beats",
    "raises guidance",
    "upgrade",
    "approved",
    "approves",
    "record high",
    "all-time high",
    "inflow",
    "inflows",
    "expansion",
    "bullish",
    "buyback",
    "partnership",
    "launch",
    "growth",
    "strong demand",
    "rate cut",
)

NEGATIVE_WORDS = (
    "plunge",
    "plunges",
    "drop",
    "drops",
    "crash",
    "hack",
    "hacked",
    "exploit",
    "drained",
    "lawsuit",
    "sues",
    "charges",
    "penalty",
    "fine",
    "downgrade",
    "miss",
    "misses",
    "cuts guidance",
    "outflow",
    "outflows",
    "bankruptcy",
    "depeg",
    "tariff",
    "sanction",
    "bearish",
    "liquidation",
    "warning",
    "rate hike",
    "recession",
)


@dataclass
class NewsItem:
    item_id: str
    provider: str
    provider_tier: str
    source_name: str
    category: str
    market: str
    title: str
    summary: str
    url: str
    published_ts: int
    published_at: str
    symbols: list[str]
    sentiment: str
    severity: str
    urgent: bool
    urgent_matches: list[str]
    dedup_hash: str


def iso_from_ts(ts: int) -> str:
    return datetime.fromtimestamp(ts, tz=UTC).isoformat(timespec="seconds").replace("+00:00", "Z")


def clean_html(raw: str) -> str:
    if not raw:
        return ""
    text = html.unescape(raw)
    text = re.sub(r"<[^>]+>", " ", text)
    text = re.sub(r"\s+", " ", text).strip()
    return text


def parse_pub_ts(raw: str | int | float | None, fallback_ts: int) -> int:
    if raw is None:
        return fallback_ts
    if isinstance(raw, (int, float)):
        val = int(raw)
        if val > 10_000_000_000:
            val //= 1000
        return val if val > 1_000_000_000 else fallback_ts
    text = str(raw).strip()
    if not text:
        return fallback_ts
    if re.fullmatch(r"\d+(\.\d+)?", text):
        return parse_pub_ts(float(text), fallback_ts)
    try:
        dt = email.utils.parsedate_to_datetime(text)
        if dt is not None:
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=UTC)
            return int(dt.astimezone(UTC).timestamp())
    except (TypeError, ValueError):
        pass
    try:
        dt = datetime.fromisoformat(text.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=UTC)
        return int(dt.astimezone(UTC).timestamp())
    except ValueError:
        return fallback_ts


def load_secret_env(path: Path) -> dict[str, str]:
    """Load optional host-only key=value file without ever printing values."""
    env: dict[str, str] = {}
    if not path.is_file() or path.is_symlink():
        return env
    try:
        for line in path.read_text(encoding="utf-8").splitlines():
            stripped = line.strip()
            if not stripped or stripped.startswith("#") or "=" not in stripped:
                continue
            key, val = stripped.split("=", 1)
            key = key.strip()
            val = val.strip().strip('"').strip("'")
            if key and val:
                env[key] = val
    except OSError:
        return {}
    return env


def http_get(url: str, headers: dict[str, str] | None = None, timeout: float = 10.0) -> bytes:
    merged = {
        "User-Agent": USER_AGENT,
        "Accept": "application/rss+xml,application/atom+xml,application/xml,application/json,text/xml,*/*",
    }
    if headers:
        merged.update(headers)
    last_err: Exception | None = None
    for attempt in range(2):
        try:
            req = urllib.request.Request(url, headers=merged)
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return resp.read(2 * 1024 * 1024)
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            last_err = exc
            time.sleep(0.5 * (attempt + 1))
    raise RuntimeError(f"HTTP GET failed ({type(last_err).__name__})")


def extract_symbols_from_text(text: str, watchlist_symbols: set[str], seed: list[str] | None = None) -> list[str]:
    found: list[str] = []
    seen: set[str] = set()

    def add(sym: str) -> None:
        s = sym.upper().replace("-USD", "").replace("USDT", "").strip()
        if s and s not in seen and (s in watchlist_symbols or s in CORE_CRYPTO):
            seen.add(s)
            found.append(s)

    for s in seed or []:
        add(s)

    upper = text.upper()
    lower = text.lower()
    for sym in sorted(watchlist_symbols | set(CORE_CRYPTO)):
        if len(sym) <= 2:
            if re.search(rf"(?<![A-Z0-9])\${sym}(?![A-Z0-9])", upper):
                add(sym)
        elif re.search(rf"(?<![A-Z0-9])\$?{re.escape(sym)}(?![A-Z0-9])", upper):
            add(sym)

    for phrase, sym in ENTITY_ALIASES:
        if _phrase_match(phrase, lower):
            add(sym)

    return found[:6]


_PATTERN_CACHE: dict[str, re.Pattern[str]] = {}


def _phrase_match(phrase: str, lower_text: str) -> bool:
    key = phrase.strip().lower()
    pat = _PATTERN_CACHE.get(key)
    if pat is None:
        pat = re.compile(rf"(?<![a-z0-9]){re.escape(key)}(?![a-z0-9])")
        _PATTERN_CACHE[key] = pat
    return pat.search(lower_text) is not None


def _sanitize_error_message(exc: Exception, secret_env: dict[str, str]) -> str:
    msg = f"{type(exc).__name__}: {str(exc)}"
    for secret_val in secret_env.values():
        if secret_val and len(secret_val) >= 4:
            msg = msg.replace(secret_val, "[REDACTED]")
    msg = re.sub(r"((?:token|apiKey|api_key|key)=)[^&\s]+", r"\1[REDACTED]", msg, flags=re.IGNORECASE)
    return msg[:160]


def classify_item(
    title: str,
    summary: str,
    default_category: str,
    default_market: str,
    symbols: list[str],
) -> tuple[str, str, str, str, bool, list[str]]:
    combined = f"{title} {summary}".lower()
    urgent_matches = [kw for kw in URGENT_KEYWORDS if _phrase_match(kw, combined)][:5]

    category = default_category
    if any(_phrase_match(k, combined) for k in ("hack", "hacked", "exploit", "drained", "depeg", "breach")):
        category = "SECURITY"
    elif any(
        _phrase_match(k, combined)
        for k in ("sec", "cftc", "lawsuit", "sues", "charges", "subpoena", "regulation", "etf approved", "etf approval", "enforcement")
    ):
        category = "REGULATION"
    elif any(
        _phrase_match(k, combined)
        for k in ("fomc", "federal reserve", "powell", "cpi", "inflation", "payroll", "nonfarm", "gdp", "rate cut", "rate hike", "tariff", "treasury")
    ):
        category = "MACRO"
    elif (
        default_category not in ("MACRO", "REGULATION")
        and any(
            _phrase_match(k, combined)
            for k in ("earnings", "eps", "quarterly", "q1", "q2", "q3", "q4", "revenue", "guidance", "beats estimates", "misses estimates")
        )
    ) or any(
        _phrase_match(k, combined)
        for k in ("earnings", "beats estimates", "misses estimates", "raises guidance", "cuts guidance", "quarterly results")
    ):
        category = "EARNINGS"

    pos_hits = sum(1 for w in POSITIVE_WORDS if _phrase_match(w, combined))
    neg_hits = sum(1 for w in NEGATIVE_WORDS if _phrase_match(w, combined))
    if neg_hits > pos_hits:
        sentiment = "negative"
    elif pos_hits > neg_hits:
        sentiment = "positive"
    else:
        sentiment = "neutral"

    urgent = bool(urgent_matches)
    if category == "SECURITY" or len(urgent_matches) >= 2:
        severity = "critical"
    elif urgent or category in ("MACRO", "REGULATION", "EARNINGS"):
        severity = "high" if urgent else "medium"
    else:
        severity = "low"

    market = default_market
    if category == "MACRO":
        market = "macro"
    elif any(s in CORE_CRYPTO for s in symbols) and not any(s not in CORE_CRYPTO for s in symbols):
        market = "crypto"
    elif symbols and all(s not in CORE_CRYPTO for s in symbols):
        market = "us_equity"

    return category, market, sentiment, severity, urgent, urgent_matches


def make_news_item(
    *,
    provider: str,
    provider_tier: str,
    source_name: str,
    default_category: str,
    default_market: str,
    title: str,
    summary: str,
    url: str,
    published_ts: int,
    watchlist_symbols: set[str],
    seed_symbols: list[str] | None = None,
) -> NewsItem | None:
    clean_title = clean_html(title)[:240]
    if not clean_title:
        return None
    clean_summary = clean_html(summary)[:500]
    clean_url = str(url or "").strip()[:500]
    now_i = int(time.time())
    # Clamp slight future clock skew in feeds to now
    pub_ts = min(published_ts, now_i) if published_ts > 0 else now_i

    symbols = extract_symbols_from_text(f"{clean_title} {clean_summary}", watchlist_symbols, seed_symbols)
    category, market, sentiment, severity, urgent, urgent_matches = classify_item(
        clean_title, clean_summary, default_category, default_market, symbols
    )
    if not symbols:
        if market == "macro":
            symbols = ["SPY", "BTC"]
        elif market == "crypto":
            symbols = ["BTC"]
        else:
            symbols = ["SPY"]

    norm_title = re.sub(r"[^a-z0-9]+", " ", clean_title.lower()).strip()
    dedup_key = clean_url.split("?")[0].lower() if clean_url else f"{norm_title}:{pub_ts // 86400}"
    dedup_hash = hashlib.sha256(dedup_key.encode("utf-8")).hexdigest()[:32]
    item_id = f"{provider}:{hashlib.sha256(f'{provider}|{dedup_hash}|{norm_title[:80]}'.encode('utf-8')).hexdigest()[:20]}"

    return NewsItem(
        item_id=item_id,
        provider=provider,
        provider_tier=provider_tier,
        source_name=source_name,
        category=category,
        market=market,
        title=clean_title,
        summary=clean_summary,
        url=clean_url,
        published_ts=pub_ts,
        published_at=iso_from_ts(pub_ts),
        symbols=symbols,
        sentiment=sentiment,
        severity=severity,
        urgent=urgent,
        urgent_matches=urgent_matches,
        dedup_hash=dedup_hash,
    )


def parse_rss_or_atom(raw: bytes) -> list[dict[str, Any]]:
    text = raw.lstrip(b"\xef\xbb\xbf").strip()
    if not text:
        return []
    root = ET.fromstring(text)
    entries: list[dict[str, Any]] = []

    def local(tag: str) -> str:
        return tag.split("}", 1)[-1].lower()

    root_tag = local(root.tag)
    if root_tag == "feed":  # Atom
        for el in root:
            if local(el.tag) != "entry":
                continue
            title = ""
            summary = ""
            link = ""
            pub = ""
            for child in el:
                lt = local(child.tag)
                if lt == "title" and child.text:
                    title = child.text
                elif lt in ("summary", "content") and child.text and not summary:
                    summary = child.text
                elif lt == "link":
                    href = child.attrib.get("href")
                    if href and (not link or child.attrib.get("rel") == "alternate"):
                        link = href
                elif lt in ("published", "updated") and child.text and not pub:
                    pub = child.text
            entries.append({"title": title, "summary": summary, "url": link, "published": pub})
    else:  # RSS 2.0 / RDF
        for item in root.iter():
            if local(item.tag) != "item":
                continue
            title = ""
            summary = ""
            link = ""
            pub = ""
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
            entries.append({"title": title, "summary": summary, "url": link, "published": pub})
    return entries


class NewsProvider(ABC):
    provider_id: str
    display_name: str
    tier: str  # "public" | "commercial"
    env_key_name: str | None = None

    def is_configured(self, secret_env: dict[str, str]) -> bool:
        if self.tier == "public" or not self.env_key_name:
            return True
        return bool(secret_env.get(self.env_key_name) or os.getenv(self.env_key_name))

    def _get_key(self, secret_env: dict[str, str]) -> str:
        if not self.env_key_name:
            return ""
        return secret_env.get(self.env_key_name) or os.getenv(self.env_key_name, "")

    @abstractmethod
    def fetch(self, secret_env: dict[str, str], watchlist_symbols: set[str]) -> list[NewsItem]:
        raise NotImplementedError


class YahooTickerNewsProvider(NewsProvider):
    provider_id = "yahoo_public"
    display_name = "Yahoo Finance 标的快讯"
    tier = "public"

    def fetch(self, secret_env: dict[str, str], watchlist_symbols: set[str]) -> list[NewsItem]:
        del secret_env
        now_i = int(time.time())
        out: list[NewsItem] = []
        seen_urls: set[str] = set()
        for group in YAHOO_GROUPS:
            syms_param = urllib.parse.quote(",".join(group))
            url = f"https://feeds.finance.yahoo.com/rss/2.0/headline?s={syms_param}&region=US&lang=en-US"
            try:
                raw = http_get(url, timeout=10.0)
                entries = parse_rss_or_atom(raw)
            except Exception:
                continue
            for entry in entries[:25]:
                link = str(entry.get("url") or "").strip()
                if link and link in seen_urls:
                    continue
                if link:
                    seen_urls.add(link)
                pub_ts = parse_pub_ts(entry.get("published"), now_i)
                is_crypto_group = any(s.endswith("-USD") for s in group)
                item = make_news_item(
                    provider=self.provider_id,
                    provider_tier=self.tier,
                    source_name="Yahoo Finance",
                    default_category="CRYPTO_NEWS" if is_crypto_group else "EQUITY_NEWS",
                    default_market="crypto" if is_crypto_group else "us_equity",
                    title=str(entry.get("title") or ""),
                    summary=str(entry.get("summary") or ""),
                    url=link,
                    published_ts=pub_ts,
                    watchlist_symbols=watchlist_symbols,
                )
                if item is not None:
                    out.append(item)
            time.sleep(0.15)
        return out


class OfficialMacroRssProvider(NewsProvider):
    provider_id = "official_rss"
    display_name = "Fed / SEC 官方公告 RSS"
    tier = "public"

    FEEDS = (
        ("Federal Reserve", "MACRO", "macro", "https://www.federalreserve.gov/feeds/press_all.xml"),
        ("SEC Press", "REGULATION", "us_equity", "https://www.sec.gov/news/pressreleases.rss"),
    )

    def fetch(self, secret_env: dict[str, str], watchlist_symbols: set[str]) -> list[NewsItem]:
        del secret_env
        now_i = int(time.time())
        out: list[NewsItem] = []
        for source_name, default_cat, default_mkt, feed_url in self.FEEDS:
            try:
                raw = http_get(feed_url, timeout=10.0)
                entries = parse_rss_or_atom(raw)
            except Exception:
                continue
            for entry in entries[:15]:
                pub_ts = parse_pub_ts(entry.get("published"), now_i)
                item = make_news_item(
                    provider=self.provider_id,
                    provider_tier=self.tier,
                    source_name=source_name,
                    default_category=default_cat,
                    default_market=default_mkt,
                    title=str(entry.get("title") or ""),
                    summary=str(entry.get("summary") or ""),
                    url=str(entry.get("url") or ""),
                    published_ts=pub_ts,
                    watchlist_symbols=watchlist_symbols,
                    seed_symbols=["SPY", "BTC"] if default_cat == "MACRO" else None,
                )
                if item is not None:
                    out.append(item)
            time.sleep(0.15)
        return out


class CryptoPublicRssProvider(NewsProvider):
    provider_id = "crypto_rss"
    display_name = "Crypto 官方 RSS (Cointelegraph / Decrypt / The Block)"
    tier = "public"

    FEEDS = (
        ("Cointelegraph", "https://cointelegraph.com/rss"),
        ("Decrypt", "https://decrypt.co/feed"),
        ("The Block", "https://www.theblock.co/rss.xml"),
    )

    def fetch(self, secret_env: dict[str, str], watchlist_symbols: set[str]) -> list[NewsItem]:
        del secret_env
        now_i = int(time.time())
        out: list[NewsItem] = []
        for source_name, feed_url in self.FEEDS:
            try:
                raw = http_get(feed_url, timeout=10.0)
                entries = parse_rss_or_atom(raw)
            except Exception:
                continue
            for entry in entries[:18]:
                pub_ts = parse_pub_ts(entry.get("published"), now_i)
                item = make_news_item(
                    provider=self.provider_id,
                    provider_tier=self.tier,
                    source_name=source_name,
                    default_category="CRYPTO_NEWS",
                    default_market="crypto",
                    title=str(entry.get("title") or ""),
                    summary=str(entry.get("summary") or ""),
                    url=str(entry.get("url") or ""),
                    published_ts=pub_ts,
                    watchlist_symbols=watchlist_symbols,
                )
                if item is not None:
                    out.append(item)
            time.sleep(0.15)
        return out


class BenzingaProvider(NewsProvider):
    provider_id = "benzinga"
    display_name = "Benzinga Real-Time News"
    tier = "commercial"
    env_key_name = "BENZINGA_API_KEY"

    def fetch(self, secret_env: dict[str, str], watchlist_symbols: set[str]) -> list[NewsItem]:
        key = self._get_key(secret_env)
        if not key:
            return []
        tickers = ",".join(sorted(watchlist_symbols)[:20])
        url = (
            f"https://api.benzinga.com/api/v2/news?token={urllib.parse.quote(key)}"
            f"&tickers={urllib.parse.quote(tickers)}&pageSize=30&displayOutput=abstract"
        )
        raw = http_get(url, headers={"Accept": "application/json"}, timeout=10.0)
        rows = json.loads(raw.decode("utf-8"))
        now_i = int(time.time())
        out: list[NewsItem] = []
        for row in (rows if isinstance(rows, list) else []):
            if not isinstance(row, dict):
                continue
            stocks = [str(s.get("name") or "") for s in (row.get("stocks") or []) if isinstance(s, dict)]
            item = make_news_item(
                provider=self.provider_id,
                provider_tier=self.tier,
                source_name="Benzinga",
                default_category="EQUITY_NEWS",
                default_market="us_equity",
                title=str(row.get("title") or ""),
                summary=str(row.get("teaser") or ""),
                url=str(row.get("url") or ""),
                published_ts=parse_pub_ts(row.get("created") or row.get("updated"), now_i),
                watchlist_symbols=watchlist_symbols,
                seed_symbols=stocks,
            )
            if item is not None:
                out.append(item)
        return out


class PolygonNewsProvider(NewsProvider):
    provider_id = "polygon"
    display_name = "Polygon.io Market News"
    tier = "commercial"
    env_key_name = "POLYGON_API_KEY"

    def fetch(self, secret_env: dict[str, str], watchlist_symbols: set[str]) -> list[NewsItem]:
        key = self._get_key(secret_env)
        if not key:
            return []
        url = "https://api.polygon.io/v2/reference/news?limit=30&order=desc&sort=published_utc"
        raw = http_get(
            url,
            headers={"Accept": "application/json", "Authorization": f"Bearer {key}"},
            timeout=10.0,
        )
        payload = json.loads(raw.decode("utf-8"))
        now_i = int(time.time())
        out: list[NewsItem] = []
        for row in (payload.get("results") or []):
            if not isinstance(row, dict):
                continue
            tickers = [str(t) for t in (row.get("tickers") or []) if isinstance(t, str)]
            item = make_news_item(
                provider=self.provider_id,
                provider_tier=self.tier,
                source_name=str((row.get("publisher") or {}).get("name") or "Polygon"),
                default_category="EQUITY_NEWS",
                default_market="us_equity",
                title=str(row.get("title") or ""),
                summary=str(row.get("description") or ""),
                url=str(row.get("article_url") or ""),
                published_ts=parse_pub_ts(row.get("published_utc"), now_i),
                watchlist_symbols=watchlist_symbols,
                seed_symbols=tickers,
            )
            if item is not None:
                out.append(item)
        return out


class NewsApiProvider(NewsProvider):
    provider_id = "newsapi"
    display_name = "NewsAPI Business & Crypto"
    tier = "commercial"
    env_key_name = "NEWSAPI_API_KEY"

    def fetch(self, secret_env: dict[str, str], watchlist_symbols: set[str]) -> list[NewsItem]:
        key = self._get_key(secret_env)
        if not key:
            return []
        q = urllib.parse.quote("Bitcoin OR Ethereum OR NVIDIA OR Federal Reserve OR earnings")
        url = f"https://newsapi.org/v2/everything?q={q}&language=en&sortBy=publishedAt&pageSize=30"
        raw = http_get(url, headers={"Accept": "application/json", "X-Api-Key": key}, timeout=10.0)
        payload = json.loads(raw.decode("utf-8"))
        now_i = int(time.time())
        out: list[NewsItem] = []
        for row in (payload.get("articles") or []):
            if not isinstance(row, dict):
                continue
            src = str((row.get("source") or {}).get("name") or "NewsAPI")
            item = make_news_item(
                provider=self.provider_id,
                provider_tier=self.tier,
                source_name=f"NewsAPI · {src}",
                default_category="EQUITY_NEWS",
                default_market="macro",
                title=str(row.get("title") or ""),
                summary=str(row.get("description") or ""),
                url=str(row.get("url") or ""),
                published_ts=parse_pub_ts(row.get("publishedAt"), now_i),
                watchlist_symbols=watchlist_symbols,
            )
            if item is not None:
                out.append(item)
        return out


ALL_PROVIDERS: tuple[NewsProvider, ...] = (
    YahooTickerNewsProvider(),
    OfficialMacroRssProvider(),
    CryptoPublicRssProvider(),
    BenzingaProvider(),
    PolygonNewsProvider(),
    NewsApiProvider(),
)


def init_db(db_path: Path) -> sqlite3.Connection:
    db_path.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(str(db_path), timeout=15.0)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA journal_mode = WAL")
    con.execute("PRAGMA synchronous = NORMAL")
    con.execute("PRAGMA busy_timeout = 10000")
    con.executescript(
        """
        CREATE TABLE IF NOT EXISTS news_items (
            item_id TEXT PRIMARY KEY,
            provider TEXT NOT NULL,
            provider_tier TEXT NOT NULL,
            source_name TEXT NOT NULL,
            category TEXT NOT NULL,
            market TEXT NOT NULL,
            title TEXT NOT NULL,
            summary TEXT,
            url TEXT,
            published_ts INTEGER NOT NULL,
            published_at TEXT NOT NULL,
            fetched_ts INTEGER NOT NULL,
            symbols_json TEXT NOT NULL,
            sentiment TEXT NOT NULL,
            severity TEXT NOT NULL,
            urgent INTEGER NOT NULL DEFAULT 0,
            urgent_matches_json TEXT NOT NULL,
            dedup_hash TEXT NOT NULL
        );
        CREATE UNIQUE INDEX IF NOT EXISTS idx_news_dedup_hash ON news_items(dedup_hash);
        CREATE INDEX IF NOT EXISTS idx_news_published_ts ON news_items(published_ts DESC);
        CREATE INDEX IF NOT EXISTS idx_news_provider ON news_items(provider);

        CREATE TABLE IF NOT EXISTS provider_status (
            provider TEXT PRIMARY KEY,
            display_name TEXT NOT NULL,
            tier TEXT NOT NULL,
            env_key_name TEXT,
            configured INTEGER NOT NULL,
            active INTEGER NOT NULL,
            status TEXT NOT NULL,
            last_run_ts INTEGER NOT NULL,
            last_success_ts INTEGER,
            items_fetched INTEGER NOT NULL DEFAULT 0,
            error_message TEXT
        );

        CREATE TABLE IF NOT EXISTS meta (
            k TEXT PRIMARY KEY,
            v TEXT NOT NULL
        );
        """
    )
    con.commit()
    return con


def load_watchlist_symbols(path: Path) -> set[str]:
    if not path.is_file():
        return {"SPY", "QQQ", "NVDA", "TSLA", "AAPL", "MSFT", "MSTR", "COIN", "IBIT", "ANT", "SKHY"}
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
        return {str(s["symbol"]).upper() for s in (doc.get("symbols") or []) if isinstance(s, dict) and s.get("symbol")}
    except (OSError, ValueError):
        return {"SPY", "QQQ", "NVDA", "TSLA", "AAPL", "MSFT", "MSTR", "COIN", "IBIT"}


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


def _map_news_event_type(category: str, duck_sym: str) -> str:
    cat = str(category or "").upper().strip()
    if cat in ("SECURITY", "REGULATION"):
        return "regulation"
    if cat == "MACRO":
        return "macro_event"
    if cat == "EARNINGS":
        return "earnings"
    if cat == "CRYPTO_NEWS":
        return "industry_news"
    if duck_sym.endswith(".HK"):
        return "hkex_announcement"
    if cat == "EQUITY_NEWS":
        return "company_news"
    return "industry_news"


def emit_phase4_news_batch(
    *,
    con: sqlite3.Connection,
    data_root: Path,
    collected_at: datetime,
    watchlist_symbols: set[str],
    lookback_days: int = 60,
    max_items: int = 250,
) -> dict[str, Any] | None:
    """Emit canonical Phase 4 staging NDJSON + audited receipt for news_public."""
    staging_dir = data_root / "staging" / "incoming"
    receipts_dir = data_root / "receipts" / "incoming"
    if not staging_dir.is_dir() or not receipts_dir.is_dir():
        raise RuntimeError(f"Phase 4 incoming dirs missing under {data_root}")

    collected_ts = int(collected_at.timestamp())
    collected_iso = iso_from_ts(collected_ts)
    today_utc = collected_at.date().isoformat()
    min_ts = collected_ts - lookback_days * 86400

    rows = [
        dict(r)
        for r in con.execute(
            """
            SELECT item_id, provider, provider_tier, source_name, category, market,
                   title, summary, url, published_ts, fetched_ts, symbols_json,
                   sentiment, severity, dedup_hash
            FROM news_items
            WHERE provider_tier = 'public' AND published_ts BETWEEN ? AND ?
            ORDER BY published_ts DESC, item_id ASC
            LIMIT ?
            """,
            (min_ts, collected_ts, max_items),
        )
    ]
    if not rows:
        return None

    core_crypto_set = set(CORE_CRYPTO)

    def map_symbol(raw_syms: list[str], market: str) -> tuple[str, str, str, str, str]:
        for s in raw_syms:
            sym = str(s).upper().strip()
            if sym in core_crypto_set:
                return (f"{sym}/USDT", f"crypto:{sym}-USDT", "crypto", "Binance", "USDT")
            if sym.endswith(".HK"):
                return (sym, f"equity:{sym}", "equity", "HKEX", "HKD")
            if sym in watchlist_symbols:
                return (sym, f"equity:{sym}", "equity", "US", "USD")
        if market == "crypto":
            return ("BTC/USDT", "crypto:BTC-USDT", "crypto", "Binance", "USDT")
        return ("SPY", "equity:SPY", "equity", "US", "USD")

    envelopes: list[dict[str, Any]] = []
    counts = {"instruments": 0, "news_events": 0, "source_state": 0}
    emitted_instruments: dict[str, tuple[str, str, str, str]] = {}
    seen_news_ids: set[str] = set()
    latest_pub_ts = 0

    for row in rows:
        dedup_hash = str(row["dedup_hash"] or "").strip()
        if not dedup_hash:
            continue
        news_id = f"np:{dedup_hash}"
        if news_id in seen_news_ids:
            continue
        try:
            raw_syms = [str(s) for s in json.loads(row["symbols_json"] or "[]")]
        except ValueError:
            raw_syms = []
        duck_sym, inst_id, asset_class, exchange, currency = map_symbol(raw_syms, str(row["market"] or ""))
        pub_ts = min(int(row["published_ts"]), collected_ts)
        fetched_ts = int(row["fetched_ts"]) if row["fetched_ts"] else pub_ts
        avail_ts = min(collected_ts, max(pub_ts, fetched_ts))
        pub_iso = iso_from_ts(pub_ts)
        avail_iso = iso_from_ts(avail_ts)
        if pub_ts > latest_pub_ts:
            latest_pub_ts = pub_ts

        sent = str(row["sentiment"] or "neutral").lower()
        if sent not in ("positive", "negative", "neutral"):
            sent = "neutral"
        imp = str(row["severity"] or "low").lower()
        if imp not in ("low", "medium", "high", "critical"):
            imp = "low"

        seen_news_ids.add(news_id)
        emitted_instruments[duck_sym] = (inst_id, asset_class, exchange, currency)
        news_rec = {
            "news_id": news_id,
            "symbol": duck_sym,
            "entity": str(row["source_name"] or row["provider"] or "Public News")[:120],
            "title": str(row["title"])[:200],
            "content": str(row["summary"] or row["title"])[:500],
            "published_time": pub_iso,
            "event_time": pub_iso,
            "available_at": avail_iso,
            "event_type": _map_news_event_type(str(row["category"] or ""), duck_sym),
            "sentiment": sent,
            "importance": imp,
            "confidence": 0.85 if row["provider"] == "official_rss" else 0.75,
            "language": "en",
            "canonical_url": str(row["url"] or "") or None,
            "source": "news_public",
            "source_record_id": f"news-public:{dedup_hash}",
            "ingested_at": collected_iso,
            "schema_version": 1,
        }
        envelopes.append({"dataset": "news_events", "record": news_rec})
        counts["news_events"] += 1

    if counts["news_events"] == 0:
        return None

    # Stable baseline instruments so fact_symbols_have_instruments always holds and unchanged rows deduplicate 100%
    eff_iso = "2026-01-01T00:00:00Z"
    for duck_sym in sorted(emitted_instruments):
        inst_id, asset_class, exchange, currency = emitted_instruments[duck_sym]
        inst_rec = {
            "instrument_id": inst_id,
            "symbol": duck_sym,
            "name": duck_sym,
            "asset_class": asset_class,
            "exchange": exchange,
            "currency": currency,
            "active": True,
            "effective_time": eff_iso,
            "event_time": eff_iso,
            "available_at": eff_iso,
            "source": "news_public",
            "source_record_id": f"news-inst:{duck_sym}",
            "ingested_at": collected_iso,
            "schema_version": 1,
        }
        envelopes.append({"dataset": "instruments", "record": inst_rec})
        counts["instruments"] += 1

    latest_pub_iso = iso_from_ts(latest_pub_ts) if latest_pub_ts > 0 else collected_iso
    latest_pub_fresh = max(0, collected_ts - latest_pub_ts) if latest_pub_ts > 0 else 0
    for ds_name, last_ev_iso, fresh_s in (
        ("instruments", collected_iso, 0),
        ("news_events", latest_pub_iso, latest_pub_fresh),
    ):
        ss_rec = {
            "source": "news_public",
            "dataset_name": ds_name,
            "status": "healthy",
            "observed_at": collected_iso,
            "event_time": collected_iso,
            "available_at": collected_iso,
            "last_success_at": collected_iso,
            "last_event_time": last_ev_iso,
            "freshness_seconds": fresh_s,
            "error_count": 0,
            "message": f"Archived {counts[ds_name]} public news rows for {ds_name}",
            "source_record_id": f"news-public-state:{ds_name}:{today_utc}",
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
    symbols_ordered = sorted(emitted_instruments.keys())

    receipt = {
        "manifest_version": 1,
        "batch_id": f"news-public-{digest}",
        "source": "news_public",
        "provider": "Sam Trader Public News",
        "origin": "local://sam-trader/market-intel/intel-hot",
        "normalization_contract": {"name": "sam-research-core", "schema_version": 1},
        "collected_at": collected_iso,
        "coverage": {
            "symbols": symbols_ordered,
            "normalized_symbols": {s: s for s in symbols_ordered},
            "kline_interval": "rss",
            "lookback_days": lookback_days,
            "ticker_window": "public-news",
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
                "endpoint": "/local/intel_hot",
                "symbol": "ALL",
                "request_path": f"/local/intel_hot?items={counts['news_events']}&lookback_days={lookback_days}",
                "sha256": digest,
                "bytes": len(batch_bytes),
            }
        ],
        "provenance": {
            "authority": "public_rss_news_archive",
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


def run_ingest(
    db_path: Path,
    watchlist_path: Path,
    secret_env_path: Path,
    providers: tuple[NewsProvider, ...] = ALL_PROVIDERS,
    *,
    emit_phase4: bool = False,
    emit_phase4_daily: bool = False,
    data_root: Path = DEFAULT_DATA_ROOT,
) -> dict[str, Any]:
    now_dt = datetime.now(UTC).replace(microsecond=0)
    now_i = int(now_dt.timestamp())
    today_utc = now_dt.date().isoformat()
    watchlist_symbols = load_watchlist_symbols(watchlist_path)
    secret_env = load_secret_env(secret_env_path)
    con = init_db(db_path)

    total_upserted = 0
    provider_results: dict[str, dict[str, Any]] = {}
    phase4_res: dict[str, Any] | None = None

    try:
        prev_meta = {str(r["k"]): str(r["v"]) for r in con.execute("SELECT k, v FROM meta")}
        prev_success = {
            str(r["provider"]): r["last_success_ts"]
            for r in con.execute("SELECT provider, last_success_ts FROM provider_status")
        }

        for provider in providers:
            configured = provider.is_configured(secret_env)
            if not configured:
                con.execute(
                    """
                    INSERT OR REPLACE INTO provider_status
                    (provider, display_name, tier, env_key_name, configured, active, status,
                     last_run_ts, last_success_ts, items_fetched, error_message)
                    VALUES (?,?,?,?,?,?,?,?,?,?,?)
                    """,
                    (
                        provider.provider_id,
                        provider.display_name,
                        provider.tier,
                        provider.env_key_name or "",
                        0,
                        0,
                        "awaiting_key",
                        now_i,
                        prev_success.get(provider.provider_id),
                        0,
                        f"未配置 {provider.env_key_name}（宿主机 {secret_env_path} 热插拔）",
                    ),
                )
                provider_results[provider.provider_id] = {"status": "awaiting_key", "fetched": 0}
                continue

            try:
                items = provider.fetch(secret_env, watchlist_symbols)
                saved = 0
                for item in items:
                    con.execute(
                        """
                        INSERT INTO news_items
                        (item_id, provider, provider_tier, source_name, category, market, title, summary, url,
                         published_ts, published_at, fetched_ts, symbols_json, sentiment, severity, urgent,
                         urgent_matches_json, dedup_hash)
                        VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                        ON CONFLICT(dedup_hash) DO UPDATE SET
                            fetched_ts = MIN(news_items.fetched_ts, excluded.fetched_ts),
                            category = excluded.category,
                            market = excluded.market,
                            sentiment = excluded.sentiment,
                            symbols_json = excluded.symbols_json,
                            severity = excluded.severity,
                            urgent = excluded.urgent,
                            urgent_matches_json = excluded.urgent_matches_json
                        """,
                        (
                            item.item_id,
                            item.provider,
                            item.provider_tier,
                            item.source_name,
                            item.category,
                            item.market,
                            item.title,
                            item.summary,
                            item.url,
                            item.published_ts,
                            item.published_at,
                            now_i,
                            json.dumps(item.symbols, ensure_ascii=False),
                            item.sentiment,
                            item.severity,
                            1 if item.urgent else 0,
                            json.dumps(item.urgent_matches, ensure_ascii=False),
                            item.dedup_hash,
                        ),
                    )
                    saved += 1
                total_upserted += saved
                status_str = "active" if saved > 0 else "degraded"
                err_msg = "" if saved > 0 else "上游接口本轮返回 0 条新闻"
                con.execute(
                    """
                    INSERT OR REPLACE INTO provider_status
                    (provider, display_name, tier, env_key_name, configured, active, status,
                     last_run_ts, last_success_ts, items_fetched, error_message)
                    VALUES (?,?,?,?,?,?,?,?,?,?,?)
                    """,
                    (
                        provider.provider_id,
                        provider.display_name,
                        provider.tier,
                        provider.env_key_name or "",
                        1,
                        1 if saved > 0 else 0,
                        status_str,
                        now_i,
                        now_i if saved > 0 else prev_success.get(provider.provider_id),
                        saved,
                        err_msg,
                    ),
                )
                provider_results[provider.provider_id] = {"status": status_str, "fetched": saved}
            except Exception as exc:
                err_text = _sanitize_error_message(exc, secret_env)
                con.execute(
                    """
                    INSERT OR REPLACE INTO provider_status
                    (provider, display_name, tier, env_key_name, configured, active, status,
                     last_run_ts, last_success_ts, items_fetched, error_message)
                    VALUES (?,?,?,?,?,?,?,?,?,?,?)
                    """,
                    (
                        provider.provider_id,
                        provider.display_name,
                        provider.tier,
                        provider.env_key_name or "",
                        1,
                        0,
                        "error",
                        now_i,
                        prev_success.get(provider.provider_id),
                        0,
                        err_text,
                    ),
                )
                provider_results[provider.provider_id] = {"status": "error", "fetched": 0, "error": err_text}

        # Retain 90 days of hot news items
        cutoff = now_i - 90 * 86400
        con.execute("DELETE FROM news_items WHERE published_ts < ?", (cutoff,))
        total_stored = int(con.execute("SELECT COUNT(*) FROM news_items").fetchone()[0])
        con.execute("INSERT OR REPLACE INTO meta(k, v) VALUES ('last_ingest_ts', ?)", (str(now_i),))
        con.execute("INSERT OR REPLACE INTO meta(k, v) VALUES ('total_stored', ?)", (str(total_stored),))
        con.commit()

        should_emit = emit_phase4 or (
            emit_phase4_daily
            and prev_meta.get("phase4_last_emit_date") != today_utc
            and (now_dt.hour > 0 or now_dt.minute >= 12)
        )
        if should_emit and total_stored > 0:
            phase4_res = emit_phase4_news_batch(
                con=con,
                data_root=data_root,
                collected_at=now_dt,
                watchlist_symbols=watchlist_symbols,
            )
            if phase4_res is not None:
                con.execute("INSERT OR REPLACE INTO meta(k, v) VALUES ('phase4_last_emit_date', ?)", (today_utc,))
                con.execute("INSERT OR REPLACE INTO meta(k, v) VALUES ('phase4_last_batch', ?)", (phase4_res["batch"],))
                con.commit()
    finally:
        con.close()

    return {
        "status": "ok",
        "ts": now_i,
        "upserted": total_upserted,
        "totalStored": total_stored,
        "providers": provider_results,
        "phase4": phase4_res,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="Collect zero-key public & hot-plug commercial news into intel_hot.sqlite.")
    parser.add_argument("--db", type=Path, default=DEFAULT_DB)
    parser.add_argument("--watchlist", type=Path, default=DEFAULT_WATCHLIST)
    parser.add_argument("--secret-env", type=Path, default=DEFAULT_SECRET_ENV)
    parser.add_argument("--data-root", type=Path, default=DEFAULT_DATA_ROOT)
    parser.add_argument("--emit-phase4", action="store_true")
    parser.add_argument("--emit-phase4-daily", action="store_true")
    args = parser.parse_args()
    summary = run_ingest(
        args.db,
        args.watchlist,
        args.secret_env,
        emit_phase4=args.emit_phase4,
        emit_phase4_daily=args.emit_phase4_daily,
        data_root=args.data_root,
    )
    print(json.dumps(summary, ensure_ascii=False))


if __name__ == "__main__":
    main()
