#!/usr/bin/env python3
"""Sam Trader Phase 5B Zero-Key SEC EDGAR Filings & XBRL Fundamentals Collector.

Runs on the host as an unprivileged user (pure Python 3.11+ stdlib, zero API keys):
  - Maps US operating companies in watchlist.json to 10-digit CIKs via SEC
    company_tickers.json (cached locally in market-intel/data/).
  - Skips ETFs (SPY/QQQ/IWM/TLT/GLD/UUP/SOXL/IBIT), HKEX (.HK), and non-filers
    gracefully.
  - Fetches recent 8-K, Form 4, 10-Q, 10-K, 20-F, 6-K submissions and XBRL
    companyfacts (revenue, eps_diluted, operating_cash_flow, debt_total,
    gross_margin, operating_margin) with SEC-compliant User-Agent and polite
    rate limiting (<= 5 req/sec).
  - Persists hot SQLite store: /srv/sam-trader/market-intel/data/sec_edgar.sqlite
    (WAL mode: sec_filings, sec_fundamentals, sec_sync_state, meta).
  - Optionally emits an immutable Phase 4 staging batch + receipt
    (source="sec_edgar_public", datasets=["instruments", "fundamentals",
    "news_events", "source_state"]) for offline DuckDB ingestion.
"""
from __future__ import annotations

import argparse
import gzip
import hashlib
import json
import math
import os
import re
import sqlite3
import tempfile
import time
import urllib.error
import urllib.request
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any


BASE_DIR = Path(__file__).resolve().parent
DEFAULT_WATCHLIST = BASE_DIR / "watchlist.json"
DEFAULT_DB = BASE_DIR / "data" / "sec_edgar.sqlite"
DEFAULT_TICKERS_CACHE = BASE_DIR / "data" / "sec_company_tickers.json"
DEFAULT_DATA_ROOT = Path("/srv/sam-trader-data")

SEC_USER_AGENT = "SamTraderResearch/1.0 (contact: local-research@sam-pi.local)"
SEC_TICKERS_URL = "https://www.sec.gov/files/company_tickers.json"
SEC_DATA_ORIGIN = "https://data.sec.gov"
MIN_REQUEST_INTERVAL_S = 0.22  # <= 4.5 req/sec (strictly <= 5 req/sec SEC polite limit)
TICKERS_CACHE_MAX_AGE_S = 7 * 86400

SKIP_TICKERS = frozenset({"SPY", "QQQ", "IWM", "TLT", "GLD", "UUP", "SOXL", "IBIT"})
TARGET_FILING_FORMS = frozenset(
    {"8-K", "8-K/A", "4", "4/A", "10-Q", "10-Q/A", "10-K", "10-K/A", "20-F", "20-F/A", "6-K"}
)
QUARTERLY_FORMS = frozenset({"10-Q", "10-Q/A"})
ANNUAL_FORMS = frozenset({"10-K", "10-K/A", "20-F", "20-F/A"})
FUNDAMENTAL_FORMS = QUARTERLY_FORMS | ANNUAL_FORMS

REVENUE_TAGS: tuple[tuple[str, str], ...] = (
    ("us-gaap", "RevenueFromContractWithCustomerExcludingAssessedTax"),
    ("us-gaap", "RevenueFromContractWithCustomerIncludingAssessedTax"),
    ("us-gaap", "Revenues"),
    ("us-gaap", "SalesRevenueNet"),
    ("us-gaap", "SalesRevenueGoodsNet"),
    ("ifrs-full", "Revenue"),
    ("ifrs-full", "RevenueFromContractsWithCustomers"),
)
EPS_DILUTED_TAGS: tuple[tuple[str, str], ...] = (
    ("us-gaap", "EarningsPerShareDiluted"),
    ("ifrs-full", "DilutedEarningsLossPerShare"),
)
OCF_TAGS: tuple[tuple[str, str], ...] = (
    ("us-gaap", "NetCashProvidedByUsedInOperatingActivities"),
    ("us-gaap", "NetCashProvidedByUsedInOperatingActivitiesContinuingOperations"),
    ("ifrs-full", "CashFlowsFromUsedInOperatingActivities"),
)
GROSS_PROFIT_TAGS: tuple[tuple[str, str], ...] = (
    ("us-gaap", "GrossProfit"),
    ("ifrs-full", "GrossProfit"),
)
COST_OF_REVENUE_TAGS: tuple[tuple[str, str], ...] = (
    ("us-gaap", "CostOfRevenue"),
    ("us-gaap", "CostOfGoodsAndServicesSold"),
    ("us-gaap", "CostOfGoodsAndServiceExcludingDepreciationDepletionAndAmortization"),
    ("ifrs-full", "CostOfSales"),
)
OPERATING_INCOME_TAGS: tuple[tuple[str, str], ...] = (
    ("us-gaap", "OperatingIncomeLoss"),
    ("ifrs-full", "ProfitLossFromOperatingActivities"),
)
DEBT_TOTAL_TAGS: tuple[tuple[str, str], ...] = (
    ("us-gaap", "DebtLongtermAndShorttermCombinedAmount"),
    ("us-gaap", "LongTermDebtAndCapitalLeaseObligations"),
    ("us-gaap", "LongTermDebt"),
    ("us-gaap", "LongTermDebtNoncurrent"),
    ("us-gaap", "ConvertibleLongTermNotesPayable"),
    ("ifrs-full", "Borrowings"),
)
SHORT_TERM_DEBT_TAGS: tuple[tuple[str, str], ...] = (
    ("us-gaap", "LongTermDebtCurrent"),
    ("us-gaap", "ShortTermBorrowings"),
    ("us-gaap", "DebtCurrent"),
)

HIGH_IMPACT_8K_ITEMS = frozenset({"1.01", "1.02", "2.01", "2.02", "2.05", "2.06", "4.02", "5.02", "7.01"})


def utc_now() -> datetime:
    return datetime.now(UTC).replace(microsecond=0)


def iso_z(dt: datetime) -> str:
    return dt.astimezone(UTC).isoformat(timespec="seconds").replace("+00:00", "Z")


def safe_float(val: Any) -> float | None:
    try:
        num = float(val)
        return num if math.isfinite(num) else None
    except (TypeError, ValueError):
        return None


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


class SecHttpClient:
    """Rate-limited SEC EDGAR HTTP client (<= 5 req/sec, gzip-aware, zero keys)."""

    def __init__(self, user_agent: str = SEC_USER_AGENT, min_interval_s: float = MIN_REQUEST_INTERVAL_S) -> None:
        self.user_agent = user_agent
        self.min_interval_s = max(0.20, float(min_interval_s))
        self._last_req_mono = 0.0

    def _throttle(self) -> None:
        now_m = time.monotonic()
        elapsed = now_m - self._last_req_mono
        if elapsed < self.min_interval_s:
            time.sleep(self.min_interval_s - elapsed)
        self._last_req_mono = time.monotonic()

    def get_bytes(self, url: str, timeout: float = 20.0, max_bytes: int = 48 * 1024 * 1024) -> bytes:
        last_err: Exception | None = None
        for attempt in range(3):
            self._throttle()
            req = urllib.request.Request(
                url,
                headers={
                    "User-Agent": self.user_agent,
                    "Accept": "application/json,text/plain,*/*",
                    "Accept-Encoding": "gzip",
                },
            )
            try:
                with urllib.request.urlopen(req, timeout=timeout) as resp:
                    raw = resp.read(max_bytes)
                    if str(resp.headers.get("Content-Encoding", "")).lower() == "gzip" or raw[:2] == b"\x1f\x8b":
                        raw = gzip.decompress(raw)
                    return raw
            except urllib.error.HTTPError as exc:
                if exc.code == 404:
                    raise FileNotFoundError(f"SEC 404 for {url}") from exc
                last_err = exc
                if exc.code in (429, 500, 502, 503, 504):
                    time.sleep(1.0 * (attempt + 1))
                    continue
                raise RuntimeError(f"SEC HTTP {exc.code} for {url}") from exc
            except (urllib.error.URLError, TimeoutError, OSError) as exc:
                last_err = exc
                time.sleep(0.8 * (attempt + 1))
        raise RuntimeError(f"SEC HTTP fetch failed for {url}: {last_err}")


def init_db(db_path: Path) -> sqlite3.Connection:
    db_path.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(str(db_path), timeout=15.0)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA journal_mode = WAL")
    con.execute("PRAGMA synchronous = NORMAL")
    con.execute("PRAGMA busy_timeout = 10000")
    con.executescript(
        """
        CREATE TABLE IF NOT EXISTS sec_filings (
            accession_number TEXT PRIMARY KEY,
            symbol TEXT NOT NULL,
            cik TEXT NOT NULL,
            company_name TEXT NOT NULL,
            form TEXT NOT NULL,
            filing_date TEXT NOT NULL,
            acceptance_at TEXT NOT NULL,
            accepted_ts INTEGER NOT NULL,
            report_date TEXT,
            items TEXT,
            primary_document TEXT,
            primary_doc_description TEXT,
            event_type TEXT NOT NULL,
            importance TEXT NOT NULL,
            title TEXT NOT NULL,
            url TEXT NOT NULL,
            fetched_ts INTEGER NOT NULL
        );
        CREATE INDEX IF NOT EXISTS idx_sec_filings_sym_ts ON sec_filings(symbol, accepted_ts DESC);
        CREATE INDEX IF NOT EXISTS idx_sec_filings_form_ts ON sec_filings(form, accepted_ts DESC);

        CREATE TABLE IF NOT EXISTS sec_fundamentals (
            symbol TEXT NOT NULL,
            cik TEXT NOT NULL,
            metric_name TEXT NOT NULL,
            period_end TEXT NOT NULL,
            period_start TEXT,
            fiscal_year INTEGER NOT NULL,
            fiscal_quarter INTEGER,
            form TEXT NOT NULL,
            accession_number TEXT NOT NULL,
            filed_date TEXT NOT NULL,
            filed_at TEXT NOT NULL,
            filed_ts INTEGER NOT NULL,
            value REAL NOT NULL,
            unit TEXT NOT NULL,
            currency TEXT,
            xbrl_tag TEXT NOT NULL,
            fetched_ts INTEGER NOT NULL,
            PRIMARY KEY (symbol, metric_name, period_end)
        );
        CREATE INDEX IF NOT EXISTS idx_sec_fund_sym_metric ON sec_fundamentals(symbol, metric_name, period_end DESC);
        CREATE INDEX IF NOT EXISTS idx_sec_fund_filed ON sec_fundamentals(filed_ts DESC);

        CREATE TABLE IF NOT EXISTS sec_sync_state (
            symbol TEXT PRIMARY KEY,
            cik TEXT,
            company_name TEXT,
            status TEXT NOT NULL,
            filings_count INTEGER NOT NULL DEFAULT 0,
            fundamentals_count INTEGER NOT NULL DEFAULT 0,
            latest_filing_at TEXT,
            latest_period_end TEXT,
            error_message TEXT,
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


def load_or_fetch_company_tickers(
    cache_path: Path,
    client: SecHttpClient,
    *,
    force_refresh: bool = False,
) -> dict[str, dict[str, str]]:
    """Return mapping TICKER -> {'cik': '0001045810', 'title': 'NVIDIA CORP'}."""
    raw: bytes | None = None
    if not force_refresh and cache_path.is_file():
        age = time.time() - cache_path.stat().st_mtime
        if age < TICKERS_CACHE_MAX_AGE_S:
            raw = cache_path.read_bytes()
    if raw is None:
        raw = client.get_bytes(SEC_TICKERS_URL, timeout=15.0)
        atomic_write_bytes(cache_path, raw, mode=0o644)

    doc = json.loads(raw.decode("utf-8"))
    out: dict[str, dict[str, str]] = {}
    items = doc.values() if isinstance(doc, dict) else []
    for entry in items:
        if not isinstance(entry, dict):
            continue
        ticker = str(entry.get("ticker") or "").strip().upper()
        cik_raw = entry.get("cik_str")
        if not ticker or cik_raw is None:
            continue
        cik_str = str(cik_raw).strip()
        if not cik_str.isdigit():
            continue
        out[ticker] = {
            "cik": cik_str.zfill(10),
            "title": str(entry.get("title") or ticker).strip()[:120],
        }
    return out


def select_us_operating_symbols(watchlist: dict[str, Any]) -> list[dict[str, Any]]:
    """Select US operating company entries from watchlist.json (skip ETFs and non-US)."""
    selected: list[dict[str, Any]] = []
    for item in watchlist.get("symbols") or []:
        if not isinstance(item, dict):
            continue
        sym = str(item.get("symbol") or "").strip().upper()
        grp = str(item.get("group") or "").strip().lower()
        if not sym or sym in SKIP_TICKERS or sym.endswith(".HK") or grp in ("macro_etf", "hkex_tech"):
            continue
        if not re.fullmatch(r"[A-Z][A-Z0-9.-]{0,9}", sym):
            continue
        selected.append(item)
    return selected


def parse_acceptance_datetime(
    acceptance_raw: Any,
    filing_date_str: str,
    collected_at: datetime,
) -> datetime | None:
    """Parse SEC acceptanceDateTime (UTC) or conservative post-close fallback from filingDate."""
    dt: datetime | None = None
    text = str(acceptance_raw or "").strip()
    if text:
        try:
            parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
            if parsed.tzinfo is None:
                parsed = parsed.replace(tzinfo=UTC)
            dt = parsed.astimezone(UTC).replace(microsecond=0)
        except ValueError:
            dt = None
    if dt is None and filing_date_str:
        try:
            d = date.fromisoformat(filing_date_str)
            # Conservative US post-close UTC timestamp when exact acceptance time is omitted
            dt = datetime(d.year, d.month, d.day, 21, 30, 0, tzinfo=UTC)
        except ValueError:
            return None
    if dt is None:
        return None
    if dt > collected_at:
        dt = collected_at
    return dt


def classify_filing(form: str, items_str: str) -> tuple[str, str]:
    """Map SEC form + 8-K item codes to closed taxonomy EVENT_TYPES & IMPORTANCE_LEVELS."""
    f = form.upper().strip()
    items_tokens = {tok.strip() for tok in re.split(r"[,;\s]+", items_str or "") if tok.strip()}
    if f in ("4", "4/A"):
        return "insider_transaction", "medium"
    if f in ("10-K", "10-K/A", "20-F", "20-F/A"):
        return "annual_report", "high"
    if f in ("10-Q", "10-Q/A"):
        return "interim_report", "high"
    if f in ("8-K", "8-K/A"):
        if "2.02" in items_tokens:
            return "earnings", "high"
        if items_tokens & HIGH_IMPACT_8K_ITEMS:
            return "sec_filing", "high"
        return "sec_filing", "medium"
    return "sec_filing", "medium"


def build_edgar_url(cik: str, accession_number: str, primary_document: str) -> str:
    cik_int = int(cik)
    acc_nodash = accession_number.replace("-", "")
    doc = (primary_document or "").strip().lstrip("/")
    if doc:
        # SEC Form 4 primaryDocument often includes an XSLT prefix like xslF345X05/doc.xml
        return f"https://www.sec.gov/Archives/edgar/data/{cik_int}/{acc_nodash}/{doc}"
    return f"https://www.sec.gov/Archives/edgar/data/{cik_int}/{acc_nodash}/{accession_number}-index.htm"


def parse_submissions(
    *,
    symbol: str,
    cik: str,
    company_name: str,
    submissions_doc: dict[str, Any],
    collected_at: datetime,
    lookback_days: int = 365,
    max_filings: int = 60,
) -> tuple[list[dict[str, Any]], dict[str, datetime], str]:
    """Extract normalized recent filings and an accession -> acceptance_dt lookup map."""
    entity_name = str(submissions_doc.get("name") or company_name or symbol).strip()[:120]
    exchanges = submissions_doc.get("exchanges") or []
    exchange = str(exchanges[0] if exchanges and exchanges[0] else "US").strip()[:64] or "US"

    recent = (submissions_doc.get("filings") or {}).get("recent") or {}
    acc_list = recent.get("accessionNumber") or []
    form_list = recent.get("form") or []
    fdate_list = recent.get("filingDate") or []
    accept_list = recent.get("acceptanceDateTime") or []
    rdate_list = recent.get("reportDate") or []
    items_list = recent.get("items") or []
    pdoc_list = recent.get("primaryDocument") or []
    pdesc_list = recent.get("primaryDocDescription") or []

    min_dt = collected_at - timedelta(days=lookback_days)
    now_ts = int(collected_at.timestamp())
    acceptance_by_accn: dict[str, datetime] = {}
    filings: list[dict[str, Any]] = []

    n = min(len(acc_list), len(form_list), len(fdate_list))
    for i in range(n):
        accn = str(acc_list[i] or "").strip()
        form = str(form_list[i] or "").strip().upper()
        fdate = str(fdate_list[i] or "").strip()
        if not accn or not form or not fdate:
            continue
        accept_raw = accept_list[i] if i < len(accept_list) else ""
        accept_dt = parse_acceptance_datetime(accept_raw, fdate, collected_at)
        if accept_dt is None:
            continue
        acceptance_by_accn[accn] = accept_dt

        if form not in TARGET_FILING_FORMS:
            continue
        if accept_dt < min_dt:
            continue

        rdate = str(rdate_list[i] or "").strip() if i < len(rdate_list) else ""
        raw_items = items_list[i] if i < len(items_list) else ""
        if isinstance(raw_items, list):
            items_str = ",".join(str(x).strip() for x in raw_items if str(x).strip())
        else:
            items_str = str(raw_items or "").strip()
        pdoc = str(pdoc_list[i] or "").strip() if i < len(pdoc_list) else ""
        pdesc = str(pdesc_list[i] or "").strip() if i < len(pdesc_list) else ""
        event_type, importance = classify_filing(form, items_str)
        item_suffix = f" (Items {items_str})" if items_str else ""
        desc_suffix = f" - {pdesc}" if pdesc and pdesc.upper() != form else ""
        title = f"{symbol} SEC Form {form}{item_suffix}{desc_suffix}"[:200]
        url = build_edgar_url(cik, accn, pdoc)

        filings.append(
            {
                "accession_number": accn,
                "symbol": symbol,
                "cik": cik,
                "company_name": entity_name,
                "form": form,
                "filing_date": fdate,
                "acceptance_at": iso_z(accept_dt),
                "accepted_ts": int(accept_dt.timestamp()),
                "report_date": rdate or None,
                "items": items_str,
                "primary_document": pdoc,
                "primary_doc_description": pdesc[:120],
                "event_type": event_type,
                "importance": importance,
                "title": title,
                "url": url,
                "fetched_ts": now_ts,
            }
        )

    filings.sort(key=lambda r: (r["accepted_ts"], r["accession_number"]), reverse=True)
    return filings[:max_filings], acceptance_by_accn, exchange


def _parse_iso_date(val: Any) -> date | None:
    text = str(val or "").strip()
    if not text:
        return None
    try:
        return date.fromisoformat(text[:10])
    except ValueError:
        return None


def _parse_fiscal_quarter(fp_raw: Any, form: str) -> int | None:
    if form in ANNUAL_FORMS:
        return None
    fp = str(fp_raw or "").strip().upper()
    if fp in ("Q1", "Q2", "Q3", "Q4"):
        return int(fp[1])
    return None


def _extract_xbrl_series(
    facts_root: dict[str, Any],
    tag_specs: tuple[tuple[str, str], ...],
    *,
    is_instant: bool,
    preferred_units: tuple[str, ...],
    acceptance_by_accn: dict[str, datetime],
    collected_at: datetime,
    cutoff_filed_date: date,
) -> dict[tuple[date, str], dict[str, Any]]:
    """Extract clean point-in-time single-quarter / full-year or instant XBRL facts.

    Returns dict keyed by (period_end, form_family) where form_family is 'Q' or 'FY'
    (or 'I' for instant), preferring earlier tag_specs priority and latest filed_at.
    """
    best: dict[tuple[date, str], dict[str, Any]] = {}
    for priority, (taxonomy, tag_name) in enumerate(tag_specs):
        tax_map = facts_root.get(taxonomy)
        if not isinstance(tax_map, dict):
            continue
        concept = tax_map.get(tag_name)
        if not isinstance(concept, dict):
            continue
        units_map = concept.get("units")
        if not isinstance(units_map, dict):
            continue

        chosen_unit_key: str | None = None
        for u_pref in preferred_units:
            if u_pref in units_map and isinstance(units_map[u_pref], list) and units_map[u_pref]:
                chosen_unit_key = u_pref
                break
        if chosen_unit_key is None:
            continue

        entries = units_map[chosen_unit_key]
        unit_currency = chosen_unit_key.split("/", 1)[0].upper()
        for raw in entries:
            if not isinstance(raw, dict):
                continue
            form = str(raw.get("form") or "").strip().upper()
            if form not in FUNDAMENTAL_FORMS:
                continue
            val = safe_float(raw.get("val"))
            if val is None:
                continue
            end_d = _parse_iso_date(raw.get("end"))
            filed_d = _parse_iso_date(raw.get("filed"))
            if end_d is None or filed_d is None:
                continue
            # Strict point-in-time invariant: filing date cannot precede period_end,
            # and non-amendment filings must be original period filings (not next-year
            # comparative columns filed 365+ days after period_end).
            if filed_d < end_d or filed_d < cutoff_filed_date or end_d < cutoff_filed_date - timedelta(days=120):
                continue
            is_amendment = form.endswith("/A")
            max_filing_lag = 185 if form in ("20-F", "20-F/A") else 150
            if not is_amendment and (filed_d - end_d).days > max_filing_lag:
                continue

            start_d = _parse_iso_date(raw.get("start"))
            if is_instant:
                form_family = "FY" if form in ANNUAL_FORMS else "Q"
                start_d = None
            else:
                if start_d is None or start_d > end_d:
                    continue
                dur_days = (end_d - start_d).days
                if form in QUARTERLY_FORMS:
                    # Strictly single-quarter duration (eliminates 6M/9M YTD rows)
                    if not (60 <= dur_days <= 110):
                        continue
                    form_family = "Q"
                else:
                    # Strictly full fiscal year duration
                    if not (330 <= dur_days <= 390):
                        continue
                    form_family = "FY"

            accn = str(raw.get("accn") or "").strip()
            if not accn:
                continue
            filed_dt = acceptance_by_accn.get(accn)
            if filed_dt is None:
                filed_dt = datetime(filed_d.year, filed_d.month, filed_d.day, 21, 30, 0, tzinfo=UTC)
            if filed_dt > collected_at:
                filed_dt = collected_at
            # Guard against timezone boundary where acceptance_at UTC date < period_end
            if filed_dt.date() < end_d:
                filed_dt = datetime(end_d.year, end_d.month, end_d.day, 21, 30, 0, tzinfo=UTC)
                if filed_dt > collected_at:
                    continue

            fy_raw = raw.get("fy")
            try:
                fy = int(fy_raw) if fy_raw is not None else end_d.year
            except (TypeError, ValueError):
                fy = end_d.year
            if not (1990 <= fy <= 2100):
                fy = end_d.year
            fq = _parse_fiscal_quarter(raw.get("fp"), form)

            key = (end_d, form_family)
            cand = {
                "period_end": end_d,
                "period_start": start_d,
                "fiscal_year": fy,
                "fiscal_quarter": fq,
                "form": form,
                "accession_number": accn,
                "filed_date": filed_d.isoformat(),
                "filed_dt": filed_dt,
                "value": val,
                "unit_key": chosen_unit_key,
                "currency": unit_currency,
                "xbrl_tag": f"{taxonomy}:{tag_name}",
                "priority": priority,
            }
            prev = best.get(key)
            if prev is None:
                best[key] = cand
            else:
                # Prefer higher-priority canonical tag; within same tag prefer amendments if newer,
                # otherwise keep the earliest original point-in-time disclosure date.
                if cand["priority"] < prev["priority"]:
                    best[key] = cand
                elif cand["priority"] == prev["priority"]:
                    cand_amend = cand["form"].endswith("/A")
                    prev_amend = prev["form"].endswith("/A")
                    if cand_amend and (not prev_amend or cand["filed_dt"] > prev["filed_dt"]):
                        best[key] = cand
                    elif not cand_amend and not prev_amend and cand["filed_dt"] < prev["filed_dt"]:
                        best[key] = cand
    return best


def extract_fundamentals(
    *,
    symbol: str,
    cik: str,
    companyfacts_doc: dict[str, Any],
    acceptance_by_accn: dict[str, datetime],
    collected_at: datetime,
    lookback_days: int = 730,
) -> list[dict[str, Any]]:
    """Extract normalized point-in-time fundamentals matching FUNDAMENTAL_METRICS."""
    facts_root = companyfacts_doc.get("facts")
    if not isinstance(facts_root, dict) or not facts_root:
        return []

    cutoff_filed = (collected_at - timedelta(days=lookback_days)).date()
    now_ts = int(collected_at.timestamp())

    rev_map = _extract_xbrl_series(
        facts_root,
        REVENUE_TAGS,
        is_instant=False,
        preferred_units=("USD", "TWD", "EUR", "HKD"),
        acceptance_by_accn=acceptance_by_accn,
        collected_at=collected_at,
        cutoff_filed_date=cutoff_filed,
    )
    eps_map = _extract_xbrl_series(
        facts_root,
        EPS_DILUTED_TAGS,
        is_instant=False,
        preferred_units=("USD/shares", "TWD/shares", "EUR/shares"),
        acceptance_by_accn=acceptance_by_accn,
        collected_at=collected_at,
        cutoff_filed_date=cutoff_filed,
    )
    ocf_map = _extract_xbrl_series(
        facts_root,
        OCF_TAGS,
        is_instant=False,
        preferred_units=("USD", "TWD", "EUR", "HKD"),
        acceptance_by_accn=acceptance_by_accn,
        collected_at=collected_at,
        cutoff_filed_date=cutoff_filed,
    )
    gp_map = _extract_xbrl_series(
        facts_root,
        GROSS_PROFIT_TAGS,
        is_instant=False,
        preferred_units=("USD", "TWD", "EUR", "HKD"),
        acceptance_by_accn=acceptance_by_accn,
        collected_at=collected_at,
        cutoff_filed_date=cutoff_filed,
    )
    cor_map = _extract_xbrl_series(
        facts_root,
        COST_OF_REVENUE_TAGS,
        is_instant=False,
        preferred_units=("USD", "TWD", "EUR", "HKD"),
        acceptance_by_accn=acceptance_by_accn,
        collected_at=collected_at,
        cutoff_filed_date=cutoff_filed,
    )
    oi_map = _extract_xbrl_series(
        facts_root,
        OPERATING_INCOME_TAGS,
        is_instant=False,
        preferred_units=("USD", "TWD", "EUR", "HKD"),
        acceptance_by_accn=acceptance_by_accn,
        collected_at=collected_at,
        cutoff_filed_date=cutoff_filed,
    )
    debt_map = _extract_xbrl_series(
        facts_root,
        DEBT_TOTAL_TAGS,
        is_instant=True,
        preferred_units=("USD", "TWD", "EUR", "HKD"),
        acceptance_by_accn=acceptance_by_accn,
        collected_at=collected_at,
        cutoff_filed_date=cutoff_filed,
    )
    st_debt_map = _extract_xbrl_series(
        facts_root,
        SHORT_TERM_DEBT_TAGS,
        is_instant=True,
        preferred_units=("USD", "TWD", "EUR", "HKD"),
        acceptance_by_accn=acceptance_by_accn,
        collected_at=collected_at,
        cutoff_filed_date=cutoff_filed,
    )

    # Collapse (period_end, 'FY' vs 'Q') to one canonical record per (metric_name, period_end)
    # preferring FY (10-K/20-F) when both share the same period_end.
    by_metric_period: dict[tuple[str, date], dict[str, Any]] = {}

    def put_row(metric_name: str, rec: dict[str, Any], value: float, unit: str, currency: str | None, tag: str) -> None:
        if not math.isfinite(value):
            return
        k = (metric_name, rec["period_end"])
        is_annual = rec["form"] in ANNUAL_FORMS
        prev = by_metric_period.get(k)
        if prev is not None:
            prev_annual = prev["form"] in ANNUAL_FORMS
            if prev_annual and not is_annual:
                return
            if prev_annual == is_annual and prev["filed_ts"] >= int(rec["filed_dt"].timestamp()):
                return
        by_metric_period[k] = {
            "symbol": symbol,
            "cik": cik,
            "metric_name": metric_name,
            "period_end": rec["period_end"].isoformat(),
            "period_start": rec["period_start"].isoformat() if rec["period_start"] else None,
            "fiscal_year": rec["fiscal_year"],
            "fiscal_quarter": rec["fiscal_quarter"],
            "form": rec["form"],
            "accession_number": rec["accession_number"],
            "filed_date": rec["filed_date"],
            "filed_at": iso_z(rec["filed_dt"]),
            "filed_ts": int(rec["filed_dt"].timestamp()),
            "value": round(value, 6),
            "unit": unit,
            "currency": currency,
            "xbrl_tag": tag,
            "fetched_ts": now_ts,
        }

    for rec in rev_map.values():
        put_row("revenue", rec, rec["value"], rec["currency"], rec["currency"], rec["xbrl_tag"])

    for rec in eps_map.values():
        put_row("eps_diluted", rec, rec["value"], f"{rec['currency']}/share", rec["currency"], rec["xbrl_tag"])

    for rec in ocf_map.values():
        put_row("operating_cash_flow", rec, rec["value"], rec["currency"], rec["currency"], rec["xbrl_tag"])

    for key, rec in debt_map.items():
        val = rec["value"]
        tag = rec["xbrl_tag"]
        # If LongTermDebtNoncurrent was picked, add matching current debt portion when available
        if tag.endswith("LongTermDebtNoncurrent") and key in st_debt_map:
            st = st_debt_map[key]
            if st["currency"] == rec["currency"]:
                val = val + st["value"]
                tag = f"{tag}+{st['xbrl_tag']}"
        put_row("debt_total", rec, val, rec["currency"], rec["currency"], tag)

    # Derived margins (strictly matching same period_end, form_family, and currency)
    for key, rev_rec in rev_map.items():
        rev_val = rev_rec["value"]
        if rev_val <= 0:
            continue
        gp_rec = gp_map.get(key)
        if gp_rec is not None and gp_rec["currency"] == rev_rec["currency"]:
            gm = gp_rec["value"] / rev_val
            if -5.0 <= gm <= 1.5:
                filed_dt = max(rev_rec["filed_dt"], gp_rec["filed_dt"])
                merged = {**rev_rec, "filed_dt": filed_dt}
                put_row("gross_margin", merged, gm, "ratio", None, f"{gp_rec['xbrl_tag']}/{rev_rec['xbrl_tag']}")
        elif key in cor_map and cor_map[key]["currency"] == rev_rec["currency"]:
            cor_rec = cor_map[key]
            gm = (rev_val - cor_rec["value"]) / rev_val
            if -5.0 <= gm <= 1.5:
                filed_dt = max(rev_rec["filed_dt"], cor_rec["filed_dt"])
                merged = {**rev_rec, "filed_dt": filed_dt}
                put_row(
                    "gross_margin",
                    merged,
                    gm,
                    "ratio",
                    None,
                    f"({rev_rec['xbrl_tag']}-{cor_rec['xbrl_tag']})/{rev_rec['xbrl_tag']}",
                )

        oi_rec = oi_map.get(key)
        if oi_rec is not None and oi_rec["currency"] == rev_rec["currency"]:
            om = oi_rec["value"] / rev_val
            if -10.0 <= om <= 2.0:
                filed_dt = max(rev_rec["filed_dt"], oi_rec["filed_dt"])
                merged = {**rev_rec, "filed_dt": filed_dt}
                put_row("operating_margin", merged, om, "ratio", None, f"{oi_rec['xbrl_tag']}/{rev_rec['xbrl_tag']}")

    rows = list(by_metric_period.values())
    rows.sort(key=lambda r: (r["period_end"], r["metric_name"]), reverse=True)
    return rows


def emit_phase4_sec_batch(
    *,
    data_root: Path,
    collected_at: datetime,
    instruments_meta: dict[str, dict[str, str]],
    fundamentals_rows: list[dict[str, Any]],
    filings_rows: list[dict[str, Any]],
    responses_evidence: list[dict[str, Any]],
) -> dict[str, Any]:
    """Emit canonical Phase 4 staging NDJSON + audited receipt for sec_edgar_public."""
    staging_dir = data_root / "staging" / "incoming"
    receipts_dir = data_root / "receipts" / "incoming"
    if not staging_dir.is_dir() or not receipts_dir.is_dir():
        raise RuntimeError(f"Phase 4 incoming dirs missing under {data_root}")

    collected_iso = iso_z(collected_at)
    today_utc = collected_at.date().isoformat()
    envelopes: list[dict[str, Any]] = []
    counts = {"instruments": 0, "fundamentals": 0, "news_events": 0, "source_state": 0}

    symbols_ordered = sorted(instruments_meta.keys())
    if not symbols_ordered:
        raise RuntimeError("No SEC EDGAR companies succeeded for Phase 4 emission")

    # Stable baseline effective_time so unchanged instruments deduplicate 100% on subsequent days
    eff_iso = "2026-01-01T00:00:00Z"
    for sym in symbols_ordered:
        meta = instruments_meta[sym]
        inst_rec = {
            "instrument_id": f"equity:{sym}",
            "symbol": sym,
            "name": meta["name"][:100],
            "asset_class": "equity",
            "exchange": meta["exchange"][:64],
            "currency": "USD",
            "active": True,
            "effective_time": eff_iso,
            "event_time": eff_iso,
            "available_at": eff_iso,
            "source": "sec_edgar_public",
            "source_record_id": f"sec-instrument:{sym}",
            "ingested_at": collected_iso,
            "schema_version": 1,
        }
        envelopes.append({"dataset": "instruments", "record": inst_rec})
        counts["instruments"] += 1

    latest_fund_dt: datetime | None = None
    seen_fund_keys: set[str] = set()
    for frow in fundamentals_rows:
        sym = frow["symbol"]
        if sym not in instruments_meta:
            continue
        srid = f"sec-fund:{sym}:{frow['metric_name']}:{frow['period_end']}:{frow['accession_number']}"
        if srid in seen_fund_keys:
            continue
        seen_fund_keys.add(srid)
        filed_dt = datetime.fromisoformat(frow["filed_at"].replace("Z", "+00:00")).astimezone(UTC)
        if filed_dt > collected_at:
            filed_dt = collected_at
        if latest_fund_dt is None or filed_dt > latest_fund_dt:
            latest_fund_dt = filed_dt
        filed_iso = iso_z(filed_dt)
        val_str = f"{float(frow['value']):.6f}" if frow["unit"] == "ratio" else f"{float(frow['value']):.4f}"
        fund_rec = {
            "symbol": sym,
            "asset_class": "equity",
            "exchange": instruments_meta[sym]["exchange"][:64],
            "period_start": frow["period_start"],
            "period_end": frow["period_end"],
            "filed_at": filed_iso,
            "event_time": filed_iso,
            "available_at": filed_iso,
            "fiscal_year": int(frow["fiscal_year"]),
            "fiscal_quarter": frow["fiscal_quarter"],
            "metric_name": frow["metric_name"],
            "value": val_str,
            "unit": frow["unit"],
            "currency": frow["currency"],
            "source": "sec_edgar_public",
            "source_record_id": srid,
            "ingested_at": collected_iso,
            "schema_version": 1,
        }
        envelopes.append({"dataset": "fundamentals", "record": fund_rec})
        counts["fundamentals"] += 1

    # Select high-signal filings for Phase 4 news_events (all 10-K/10-Q/20-F/8-K/6-K within 180d + up to 5 recent Form 4 per company)
    cutoff_news_ts = int((collected_at - timedelta(days=180)).timestamp())
    form4_per_sym: dict[str, int] = {}
    latest_filing_dt: datetime | None = None
    seen_news_ids: set[str] = set()
    for fil in sorted(filings_rows, key=lambda r: (r["accepted_ts"], r["accession_number"]), reverse=True):
        sym = fil["symbol"]
        if sym not in instruments_meta or int(fil["accepted_ts"]) < cutoff_news_ts:
            continue
        if fil["form"] in ("4", "4/A"):
            cnt = form4_per_sym.get(sym, 0)
            if cnt >= 5:
                continue
            form4_per_sym[sym] = cnt + 1
        accn = fil["accession_number"]
        news_id = f"sec:{accn}"
        if news_id in seen_news_ids:
            continue
        seen_news_ids.add(news_id)
        acc_dt = datetime.fromisoformat(fil["acceptance_at"].replace("Z", "+00:00")).astimezone(UTC)
        if acc_dt > collected_at:
            acc_dt = collected_at
        if latest_filing_dt is None or acc_dt > latest_filing_dt:
            latest_filing_dt = acc_dt
        acc_iso = iso_z(acc_dt)
        items_note = f" items={fil['items']}" if fil["items"] else ""
        rdate_note = f" report_date={fil['report_date']}" if fil["report_date"] else ""
        news_rec = {
            "news_id": news_id,
            "symbol": sym,
            "entity": fil["company_name"][:120],
            "title": fil["title"][:200],
            "content": f"SEC EDGAR Form {fil['form']} accession={accn}{rdate_note}{items_note}",
            "published_time": acc_iso,
            "event_time": acc_iso,
            "available_at": acc_iso,
            "event_type": fil["event_type"],
            "sentiment": "neutral",
            "importance": fil["importance"],
            "confidence": 0.95,
            "language": "en",
            "canonical_url": fil["url"],
            "source": "sec_edgar_public",
            "source_record_id": f"sec-filing:{sym}:{accn}",
            "ingested_at": collected_iso,
            "schema_version": 1,
        }
        envelopes.append({"dataset": "news_events", "record": news_rec})
        counts["news_events"] += 1

    if counts["fundamentals"] == 0 and counts["news_events"] == 0:
        raise RuntimeError("No SEC EDGAR fundamentals or filings available for Phase 4 emission")

    state_targets: list[tuple[str, datetime]] = [("instruments", collected_at)]
    if counts["fundamentals"] > 0:
        state_targets.append(("fundamentals", latest_fund_dt or collected_at))
    if counts["news_events"] > 0:
        state_targets.append(("news_events", latest_filing_dt or collected_at))

    for ds_name, event_dt in state_targets:
        event_iso = iso_z(event_dt)
        freshness_s = max(0, int((collected_at - event_dt).total_seconds()))
        ss_rec = {
            "source": "sec_edgar_public",
            "dataset_name": ds_name,
            "status": "healthy",
            "observed_at": collected_iso,
            "event_time": collected_iso,
            "available_at": collected_iso,
            "last_success_at": collected_iso,
            "last_event_time": event_iso,
            "freshness_seconds": freshness_s,
            "error_count": 0,
            "message": f"Collected {counts[ds_name]} SEC EDGAR rows for {ds_name}",
            "source_record_id": f"sec-state:{ds_name}:{today_utc}",
            "ingested_at": collected_iso,
            "schema_version": 1,
        }
        envelopes.append({"dataset": "source_state", "record": ss_rec})
        counts["source_state"] += 1

    # Drop zero-count datasets from receipt by_dataset (StagingConsumer requires positive counts)
    by_dataset = {k: v for k, v in counts.items() if v > 0}
    envelopes.sort(key=lambda env: (env["dataset"], env["record"]["source"], env["record"]["source_record_id"]))
    batch_bytes = b"".join(canonical_json_bytes(env) + b"\n" for env in envelopes)
    digest = sha256_bytes(batch_bytes)
    batch_name = f"batch-{digest}.ndjson"
    receipt_name = f"receipt-{digest}.json"

    filtered_responses = [r for r in responses_evidence if r["symbol"] in instruments_meta]
    receipt = {
        "manifest_version": 1,
        "batch_id": f"sec-edgar-public-{digest}",
        "source": "sec_edgar_public",
        "provider": "SEC EDGAR",
        "origin": SEC_DATA_ORIGIN,
        "normalization_contract": {"name": "sam-research-core", "schema_version": 1},
        "collected_at": collected_iso,
        "coverage": {
            "symbols": symbols_ordered,
            "normalized_symbols": {s: s for s in symbols_ordered},
            "kline_interval": "filing",
            "lookback_days": 730,
            "ticker_window": "edgar-xbrl",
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
            "authority": "official_sec_edgar_public_api",
            "authentication": "none",
            "trading_capability": "none",
        },
    }
    receipt_bytes = canonical_json_bytes(receipt) + b"\n"

    # Commit batch first, receipt last (commit marker)
    atomic_write_bytes(staging_dir / batch_name, batch_bytes, mode=0o640)
    atomic_write_bytes(receipts_dir / receipt_name, receipt_bytes, mode=0o640)
    return {
        "batch": batch_name,
        "receipt": receipt_name,
        "totalRows": sum(by_dataset.values()),
        "byDataset": by_dataset,
        "symbols": len(symbols_ordered),
    }


def collect_sec_edgar(
    *,
    db_path: Path = DEFAULT_DB,
    watchlist_path: Path = DEFAULT_WATCHLIST,
    tickers_cache_path: Path = DEFAULT_TICKERS_CACHE,
    data_root: Path = DEFAULT_DATA_ROOT,
    emit_phase4: bool = False,
    refresh_tickers: bool = False,
    client: SecHttpClient | None = None,
    collected_at: datetime | None = None,
) -> dict[str, Any]:
    now_dt = collected_at or utc_now()
    now_ts = int(now_dt.timestamp())
    http = client or SecHttpClient()

    watchlist = json.loads(watchlist_path.read_text(encoding="utf-8"))
    targets = select_us_operating_symbols(watchlist)
    cik_map = load_or_fetch_company_tickers(tickers_cache_path, http, force_refresh=refresh_tickers)

    con = init_db(db_path)
    all_filings: list[dict[str, Any]] = []
    all_fundamentals: list[dict[str, Any]] = []
    instruments_meta: dict[str, dict[str, str]] = {}
    responses_evidence: list[dict[str, Any]] = []
    company_results: dict[str, dict[str, Any]] = {}

    try:
        for item in targets:
            sym = str(item["symbol"]).strip().upper()
            wl_name = str(item.get("name") or sym).strip()
            ticker_info = cik_map.get(sym)
            if ticker_info is None:
                con.execute(
                    """
                    INSERT OR REPLACE INTO sec_sync_state
                    (symbol, cik, company_name, status, filings_count, fundamentals_count,
                     latest_filing_at, latest_period_end, error_message, updated_ts)
                    VALUES (?,?,?,?,?,?,?,?,?,?)
                    """,
                    (sym, None, wl_name, "skipped_no_cik", 0, 0, None, None, "No SEC CIK mapping", now_ts),
                )
                company_results[sym] = {"status": "skipped_no_cik"}
                continue

            cik = ticker_info["cik"]
            cname = ticker_info["title"] or wl_name
            sub_path = f"/submissions/CIK{cik}.json"
            cf_path = f"/api/xbrl/companyfacts/CIK{cik}.json"

            sym_filings: list[dict[str, Any]] = []
            sym_funds: list[dict[str, Any]] = []
            acceptance_by_accn: dict[str, datetime] = {}
            exchange = "US"
            err_notes: list[str] = []

            try:
                sub_raw = http.get_bytes(f"{SEC_DATA_ORIGIN}{sub_path}", timeout=20.0)
                sub_doc = json.loads(sub_raw.decode("utf-8"))
                sym_filings, acceptance_by_accn, exchange = parse_submissions(
                    symbol=sym,
                    cik=cik,
                    company_name=cname,
                    submissions_doc=sub_doc,
                    collected_at=now_dt,
                )
                responses_evidence.append(
                    {
                        "endpoint": sub_path,
                        "symbol": sym,
                        "request_path": sub_path,
                        "sha256": sha256_bytes(sub_raw),
                        "bytes": len(sub_raw),
                    }
                )
            except FileNotFoundError:
                err_notes.append("submissions_404")
            except Exception as exc:
                err_notes.append(f"submissions:{type(exc).__name__}")

            try:
                cf_raw = http.get_bytes(f"{SEC_DATA_ORIGIN}{cf_path}", timeout=25.0)
                cf_doc = json.loads(cf_raw.decode("utf-8"))
                sym_funds = extract_fundamentals(
                    symbol=sym,
                    cik=cik,
                    companyfacts_doc=cf_doc,
                    acceptance_by_accn=acceptance_by_accn,
                    collected_at=now_dt,
                )
                responses_evidence.append(
                    {
                        "endpoint": cf_path,
                        "symbol": sym,
                        "request_path": cf_path,
                        "sha256": sha256_bytes(cf_raw),
                        "bytes": len(cf_raw),
                    }
                )
            except FileNotFoundError:
                err_notes.append("companyfacts_404")
            except Exception as exc:
                err_notes.append(f"companyfacts:{type(exc).__name__}")

            if sym_filings:
                con.executemany(
                    """
                    INSERT OR REPLACE INTO sec_filings (
                        accession_number, symbol, cik, company_name, form, filing_date,
                        acceptance_at, accepted_ts, report_date, items, primary_document,
                        primary_doc_description, event_type, importance, title, url, fetched_ts
                    ) VALUES (
                        :accession_number, :symbol, :cik, :company_name, :form, :filing_date,
                        :acceptance_at, :accepted_ts, :report_date, :items, :primary_document,
                        :primary_doc_description, :event_type, :importance, :title, :url, :fetched_ts
                    )
                    """,
                    sym_filings,
                )
                all_filings.extend(sym_filings)

            if sym_funds:
                con.executemany(
                    """
                    INSERT OR REPLACE INTO sec_fundamentals (
                        symbol, cik, metric_name, period_end, period_start, fiscal_year,
                        fiscal_quarter, form, accession_number, filed_date, filed_at, filed_ts,
                        value, unit, currency, xbrl_tag, fetched_ts
                    ) VALUES (
                        :symbol, :cik, :metric_name, :period_end, :period_start, :fiscal_year,
                        :fiscal_quarter, :form, :accession_number, :filed_date, :filed_at, :filed_ts,
                        :value, :unit, :currency, :xbrl_tag, :fetched_ts
                    )
                    """,
                    sym_funds,
                )
                all_fundamentals.extend(sym_funds)

            if sym_filings or sym_funds:
                instruments_meta[sym] = {"name": wl_name, "exchange": exchange}
                status_str = "ok" if not err_notes else "partial"
            elif err_notes:
                status_str = "error"
            else:
                status_str = "no_xbrl_facts"

            latest_filing_at = sym_filings[0]["acceptance_at"] if sym_filings else None
            latest_period_end = max((r["period_end"] for r in sym_funds), default=None)
            con.execute(
                """
                INSERT OR REPLACE INTO sec_sync_state
                (symbol, cik, company_name, status, filings_count, fundamentals_count,
                 latest_filing_at, latest_period_end, error_message, updated_ts)
                VALUES (?,?,?,?,?,?,?,?,?,?)
                """,
                (
                    sym,
                    cik,
                    cname,
                    status_str,
                    len(sym_filings),
                    len(sym_funds),
                    latest_filing_at,
                    latest_period_end,
                    "; ".join(err_notes)[:180] if err_notes else "",
                    now_ts,
                ),
            )
            company_results[sym] = {
                "cik": cik,
                "status": status_str,
                "filings": len(sym_filings),
                "fundamentals": len(sym_funds),
            }

        # Prune old hot filings (> 400 days) and out-of-window / comparative fundamentals
        prune_ts = now_ts - 400 * 86400
        con.execute("DELETE FROM sec_filings WHERE accepted_ts < ?", (prune_ts,))
        prune_fund_date = (now_dt - timedelta(days=850)).date().isoformat()
        con.execute("DELETE FROM sec_fundamentals WHERE period_end < ?", (prune_fund_date,))
        con.execute("DELETE FROM sec_fundamentals WHERE form NOT LIKE '%/A' AND (julianday(filed_date) - julianday(period_end)) > 185")
        total_filings = int(con.execute("SELECT COUNT(*) FROM sec_filings").fetchone()[0])
        total_funds = int(con.execute("SELECT COUNT(*) FROM sec_fundamentals").fetchone()[0])
        con.execute("INSERT OR REPLACE INTO meta(k, v) VALUES ('last_sync_ts', ?)", (str(now_ts),))
        con.execute("INSERT OR REPLACE INTO meta(k, v) VALUES ('last_sync_at', ?)", (iso_z(now_dt),))
        con.execute("INSERT OR REPLACE INTO meta(k, v) VALUES ('total_filings', ?)", (str(total_filings),))
        con.execute("INSERT OR REPLACE INTO meta(k, v) VALUES ('total_fundamentals', ?)", (str(total_funds),))
        con.commit()

        phase4_res = None
        if emit_phase4 and instruments_meta:
            phase4_res = emit_phase4_sec_batch(
                data_root=data_root,
                collected_at=now_dt,
                instruments_meta=instruments_meta,
                fundamentals_rows=all_fundamentals,
                filings_rows=all_filings,
                responses_evidence=responses_evidence,
            )
            con.execute("INSERT OR REPLACE INTO meta(k, v) VALUES ('phase4_last_batch', ?)", (phase4_res["batch"],))
            con.execute("INSERT OR REPLACE INTO meta(k, v) VALUES ('phase4_last_emit_date', ?)", (now_dt.date().isoformat(),))
            con.commit()
    finally:
        con.close()

    return {
        "status": "ok",
        "collectedAt": iso_z(now_dt),
        "companiesSynced": len(instruments_meta),
        "filingsStored": total_filings,
        "fundamentalsStored": total_funds,
        "companies": company_results,
        "phase4": phase4_res,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="Collect zero-key SEC EDGAR filings & XBRL fundamentals.")
    parser.add_argument("--db", type=Path, default=DEFAULT_DB)
    parser.add_argument("--watchlist", type=Path, default=DEFAULT_WATCHLIST)
    parser.add_argument("--tickers-cache", type=Path, default=DEFAULT_TICKERS_CACHE)
    parser.add_argument("--data-root", type=Path, default=DEFAULT_DATA_ROOT)
    parser.add_argument("--emit-phase4", action="store_true")
    parser.add_argument("--refresh-tickers", action="store_true")
    args = parser.parse_args()

    result = collect_sec_edgar(
        db_path=args.db,
        watchlist_path=args.watchlist,
        tickers_cache_path=args.tickers_cache,
        data_root=args.data_root,
        emit_phase4=args.emit_phase4,
        refresh_tickers=args.refresh_tickers,
    )
    print(json.dumps(result, ensure_ascii=False))


if __name__ == "__main__":
    main()
