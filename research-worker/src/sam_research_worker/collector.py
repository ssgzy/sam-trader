"""Collect a tiny, auditable slice of Binance public market data.

This process has network egress but can write only staging and receipt roots.
It never sees facts, snapshots, Freqtrade, exchange credentials, or order APIs.
"""

from __future__ import annotations

import hashlib
import json
import math
import os
import ssl
import sys
import tempfile
from collections import Counter
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any, Callable, NoReturn
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qs, urlencode, urlsplit
from urllib.request import HTTPRedirectHandler, HTTPSHandler, Request, build_opener


ORIGIN = "https://data-api.binance.vision"
SOURCE = "binance_public_data_api"
SYMBOLS = ("BTCUSDT", "ETHUSDT")
NORMALIZED = {"BTCUSDT": "BTC/USDT", "ETHUSDT": "ETH/USDT"}
INSTRUMENT_IDS = {
    "BTCUSDT": "crypto:BTC-USDT",
    "ETHUSDT": "crypto:ETH-USDT",
}
NAMES = {"BTCUSDT": "Bitcoin / Tether", "ETHUSDT": "Ethereum / Tether"}
ALLOWED_PATHS = frozenset({"/api/v3/klines", "/api/v3/ticker/24hr"})
SCHEMA_VERSION = 1
MAX_BATCH_BYTES = 64 * 1024 * 1024
DAY_MILLISECONDS = 86_400_000


class CollectorError(RuntimeError):
    """A fail-closed collection or publication error."""


class NoRedirects(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):  # noqa: ANN001
        raise CollectorError(f"HTTP redirect rejected ({code})")


def canonical_json(value: Any) -> bytes:
    try:
        return json.dumps(
            value,
            ensure_ascii=False,
            allow_nan=False,
            sort_keys=True,
            separators=(",", ":"),
        ).encode("utf-8")
    except (TypeError, ValueError) as exc:
        raise CollectorError(f"value cannot be encoded canonically: {exc}") from exc


def iso_utc(value: datetime) -> str:
    if value.tzinfo is None:
        raise CollectorError("timestamp must include a timezone")
    return value.astimezone(UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def from_millis(value: Any, label: str) -> datetime:
    if isinstance(value, bool):
        raise CollectorError(f"{label} must be an epoch millisecond integer")
    try:
        milliseconds = int(value)
        parsed = datetime.fromtimestamp(milliseconds / 1000, tz=UTC)
    except (TypeError, ValueError, OverflowError, OSError) as exc:
        raise CollectorError(f"invalid {label}") from exc
    if milliseconds <= 0:
        raise CollectorError(f"invalid {label}")
    return parsed


def decimal_text(value: Any, label: str, *, nonnegative: bool = False) -> str:
    try:
        number = Decimal(str(value))
    except (InvalidOperation, ValueError) as exc:
        raise CollectorError(f"invalid decimal {label}") from exc
    if not number.is_finite() or (nonnegative and number < 0):
        raise CollectorError(f"invalid decimal {label}")
    decimal_tuple = number.as_tuple()
    if not isinstance(decimal_tuple.exponent, int):
        raise CollectorError(f"invalid decimal {label}")
    scale = max(0, -decimal_tuple.exponent)
    integer_digits = max(0, number.adjusted() + 1) if number else 0
    if len(decimal_tuple.digits) > 38 or scale > 10 or integer_digits > 28:
        raise CollectorError(f"decimal {label} exceeds the DECIMAL(38,10) contract")
    return format(number, "f")


def bounded_int(name: str, default: int, minimum: int, maximum: int) -> int:
    raw = os.environ.get(name, str(default))
    try:
        value = int(raw)
    except ValueError as exc:
        raise CollectorError(f"{name} must be an integer") from exc
    if not minimum <= value <= maximum:
        raise CollectorError(f"{name} must be between {minimum} and {maximum}")
    return value


def validate_request_url(url: str) -> tuple[str, dict[str, list[str]]]:
    parsed = urlsplit(url)
    if (
        parsed.scheme != "https"
        or parsed.hostname != "data-api.binance.vision"
        or parsed.port not in {None, 443}
        or parsed.username is not None
        or parsed.password is not None
        or parsed.fragment
        or parsed.path not in ALLOWED_PATHS
    ):
        raise CollectorError("request is outside the exact public-data allowlist")
    query = parse_qs(parsed.query, keep_blank_values=True, strict_parsing=True)
    if parsed.path == "/api/v3/klines":
        if set(query) != {"symbol", "interval", "limit"}:
            raise CollectorError("unexpected kline query parameters")
        if query["symbol"] != [query["symbol"][0]] or query["symbol"][0] not in SYMBOLS:
            raise CollectorError("unexpected kline symbol")
        if query["interval"] != ["1d"]:
            raise CollectorError("unexpected kline interval")
        try:
            limit = int(query["limit"][0])
        except (ValueError, IndexError) as exc:
            raise CollectorError("invalid kline limit") from exc
        if query["limit"] != [str(limit)] or not 2 <= limit <= 8:
            raise CollectorError("kline limit is outside the bounded range")
    else:
        if set(query) != {"symbol"} or len(query["symbol"]) != 1 or query["symbol"][0] not in SYMBOLS:
            raise CollectorError("unexpected ticker query")
    return parsed.path, query


def request_path(endpoint: str, params: dict[str, str | int]) -> str:
    if endpoint not in ALLOWED_PATHS:
        raise CollectorError("endpoint is not allowlisted")
    path = f"{endpoint}?{urlencode(params)}"
    validate_request_url(ORIGIN + path)
    return path


def fetch_public_json(
    path: str,
    *,
    timeout_seconds: int,
    max_response_bytes: int,
) -> tuple[Any, bytes]:
    url = ORIGIN + path
    validate_request_url(url)
    context = ssl.create_default_context()
    opener = build_opener(NoRedirects(), HTTPSHandler(context=context))
    request = Request(
        url,
        method="GET",
        headers={
            "Accept": "application/json",
            "User-Agent": "SamTraderResearch/1.0 (+https://dashboard.sammier.com)",
        },
    )
    try:
        with opener.open(request, timeout=timeout_seconds) as response:
            if response.status != 200 or response.geturl() != url:
                raise CollectorError("provider response did not match the exact request")
            content_type = response.headers.get_content_type()
            if content_type != "application/json":
                raise CollectorError(f"unexpected provider content type {content_type!r}")
            raw = response.read(max_response_bytes + 1)
    except CollectorError:
        raise
    except (HTTPError, URLError, TimeoutError, OSError) as exc:
        raise CollectorError(f"public data request failed: {type(exc).__name__}") from exc
    if not raw or len(raw) > max_response_bytes:
        raise CollectorError("provider response is empty or exceeds the byte cap")

    def reject_constant(value: str) -> NoReturn:
        raise CollectorError(f"non-finite JSON number rejected: {value}")

    try:
        payload = json.loads(raw.decode("utf-8"), parse_constant=reject_constant)
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise CollectorError("provider returned invalid UTF-8 JSON") from exc
    return payload, raw


Fetcher = Callable[[str], tuple[Any, bytes]]


def provenance(source_record_id: str, collected_at: str) -> dict[str, Any]:
    return {
        "source": SOURCE,
        "source_record_id": source_record_id,
        "ingested_at": collected_at,
        "schema_version": SCHEMA_VERSION,
    }


def instrument_record(raw_symbol: str, collected_at: str) -> dict[str, Any]:
    return {
        "instrument_id": INSTRUMENT_IDS[raw_symbol],
        "symbol": NORMALIZED[raw_symbol],
        "name": NAMES[raw_symbol],
        "asset_class": "crypto",
        "exchange": "BINANCE",
        "currency": "USDT",
        "active": True,
        "effective_time": collected_at,
        "event_time": collected_at,
        "available_at": collected_at,
        **provenance(f"instrument:{raw_symbol}:{collected_at}", collected_at),
    }


def kline_records(
    raw_symbol: str,
    payload: Any,
    *,
    collected_at: datetime,
    lookback_days: int,
) -> list[dict[str, Any]]:
    if not isinstance(payload, list):
        raise CollectorError("kline response must be an array")
    collected_text = iso_utc(collected_at)
    closed: list[tuple[int, list[Any]]] = []
    for item in payload:
        if not isinstance(item, list) or len(item) != 12:
            raise CollectorError("kline row has an invalid shape")
        try:
            open_milliseconds = int(item[0])
            close_milliseconds = int(item[6])
        except (TypeError, ValueError) as exc:
            raise CollectorError("kline time fields must be epoch millisecond integers") from exc
        if (
            isinstance(item[0], bool)
            or isinstance(item[6], bool)
            or open_milliseconds % DAY_MILLISECONDS != 0
            or close_milliseconds - open_milliseconds != DAY_MILLISECONDS - 1
        ):
            raise CollectorError("kline is not an exact UTC-aligned Binance 1d interval")
        open_time = from_millis(item[0], "kline open time")
        close_time = from_millis(item[6], "kline close time")
        if open_time >= close_time:
            raise CollectorError("kline open time must precede close time")
        if close_time <= collected_at:
            closed.append((open_milliseconds, item))
    closed.sort(key=lambda pair: pair[0])
    closed = closed[-lookback_days:]
    if not closed:
        raise CollectorError(f"no closed 1d klines available for {raw_symbol}")
    open_times = [item[0] for item in closed]
    if len(open_times) != len(set(open_times)) or any(
        later - earlier != DAY_MILLISECONDS
        for earlier, later in zip(open_times, open_times[1:])
    ):
        raise CollectorError("closed 1d klines must be unique and contiguous")

    result: list[dict[str, Any]] = []
    for _, item in closed:
        open_time = from_millis(item[0], "kline open time")
        close_time = from_millis(item[6], "kline close time")
        opening = decimal_text(item[1], "open", nonnegative=True)
        high = decimal_text(item[2], "high", nonnegative=True)
        low = decimal_text(item[3], "low", nonnegative=True)
        closing = decimal_text(item[4], "close", nonnegative=True)
        volume = decimal_text(item[5], "volume", nonnegative=True)
        values = [Decimal(opening), Decimal(high), Decimal(low), Decimal(closing)]
        if min(values) <= 0 or Decimal(high) < max(values) or Decimal(low) > min(values):
            raise CollectorError("kline violates the positive OHLC envelope")
        close_text = iso_utc(close_time)
        result.append(
            {
                "symbol": NORMALIZED[raw_symbol],
                "asset_class": "crypto",
                "exchange": "BINANCE",
                "interval": "1d",
                "open_time": iso_utc(open_time),
                "close_time": close_text,
                "event_time": close_text,
                "available_at": collected_text,
                "currency": "USDT",
                "open": opening,
                "high": high,
                "low": low,
                "close": closing,
                "volume": volume,
                **provenance(f"kline:{raw_symbol}:1d:{int(item[0])}", collected_text),
            }
        )
    return result


def ticker_metric_records(
    raw_symbol: str,
    payload: Any,
    *,
    collected_at: datetime,
) -> list[dict[str, Any]]:
    if not isinstance(payload, dict) or payload.get("symbol") != raw_symbol:
        raise CollectorError("ticker response has an invalid symbol or shape")
    close_time = from_millis(payload.get("closeTime"), "ticker close time")
    if close_time > collected_at:
        raise CollectorError("ticker close time is later than collection time")
    close_text = iso_utc(close_time)
    collected_text = iso_utc(collected_at)
    values = (
        ("last_price", payload.get("lastPrice"), "USDT", None, True),
        ("price_change_pct_24h", payload.get("priceChangePercent"), "percent", "24h", False),
        ("quote_volume_24h", payload.get("quoteVolume"), "USDT", "24h", True),
    )
    result = []
    for metric_name, raw_value, unit, interval, nonnegative in values:
        value = decimal_text(raw_value, metric_name, nonnegative=nonnegative)
        if metric_name == "last_price" and Decimal(value) <= 0:
            raise CollectorError("last_price must be positive")
        result.append(
            {
                "symbol": NORMALIZED[raw_symbol],
                "asset_class": "crypto",
                "exchange": "BINANCE",
                "metric_time": close_text,
                "event_time": close_text,
                "available_at": collected_text,
                "metric_name": metric_name,
                "value": value,
                "unit": unit,
                "interval": interval,
                **provenance(
                    f"ticker24h:{raw_symbol}:{int(payload['closeTime'])}:{metric_name}",
                    collected_text,
                ),
            }
        )
    return result


def source_state_record(
    dataset: str,
    *,
    collected_at: datetime,
    last_event_at: datetime,
    max_freshness_seconds: int,
) -> dict[str, Any]:
    collected_text = iso_utc(collected_at)
    last_event_text = iso_utc(last_event_at)
    freshness = max(0, math.floor((collected_at - last_event_at).total_seconds()))
    status = "healthy" if freshness <= max_freshness_seconds else "stale"
    return {
        "dataset_name": dataset,
        "status": status,
        "observed_at": collected_text,
        "event_time": collected_text,
        "available_at": collected_text,
        "last_success_at": collected_text,
        "last_event_time": last_event_text,
        "freshness_seconds": freshness,
        "error_count": 0,
        "message": (
            "Official Binance public Data API; authentication none; trading capability none; "
            f"freshness threshold {max_freshness_seconds}s"
        ),
        **provenance(f"source-state:{dataset}:{collected_text}", collected_text),
    }


def safe_root(path: Path, label: str) -> Path:
    if path.is_symlink() or not path.is_dir():
        raise CollectorError(f"{label} must be an existing non-symlink directory")
    resolved = path.resolve(strict=True)
    if not resolved.is_absolute():
        raise CollectorError(f"{label} must be absolute")
    return resolved


def directory_bytes(root: Path) -> int:
    total = 0
    for entry in root.iterdir():
        if entry.is_symlink() or not entry.is_file():
            raise CollectorError(f"unexpected non-regular publication entry: {entry.name}")
        total += entry.stat().st_size
    return total


def publish_immutable(root: Path, name: str, raw: bytes) -> None:
    if Path(name).name != name or "/" in name or "\\" in name:
        raise CollectorError("unsafe publication filename")
    destination = root / name
    if destination.exists():
        if destination.is_symlink() or not destination.is_file() or destination.read_bytes() != raw:
            raise CollectorError(f"immutable publication collision: {name}")
        return
    descriptor, temporary_name = tempfile.mkstemp(prefix=f".{name}.", dir=root)
    temporary = Path(temporary_name)
    try:
        with os.fdopen(descriptor, "wb") as handle:
            handle.write(raw)
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(temporary, 0o640)
        try:
            os.link(temporary, destination)
        except FileExistsError:
            if destination.is_symlink() or destination.read_bytes() != raw:
                raise CollectorError(f"immutable publication collision: {name}")
        directory_fd = os.open(root, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
        try:
            os.fsync(directory_fd)
        finally:
            os.close(directory_fd)
    finally:
        try:
            temporary.unlink()
        except FileNotFoundError:
            pass


def collect(
    *,
    staging_root: Path,
    receipt_root: Path,
    lookback_days: int,
    fetcher: Fetcher,
    collected_at: datetime | None = None,
    max_staging_bytes: int = 256 * 1024 * 1024,
) -> dict[str, Any]:
    staging = safe_root(staging_root, "staging root")
    receipts = safe_root(receipt_root, "receipt root")
    if staging == receipts:
        raise CollectorError("staging and receipt roots must differ")
    if not 1 <= lookback_days <= 7:
        raise CollectorError("lookback_days must be between 1 and 7")
    if not 1024 * 1024 <= max_staging_bytes <= 256 * 1024 * 1024:
        raise CollectorError("max_staging_bytes must be between 1 MiB and 256 MiB")
    existing_publication_bytes = directory_bytes(staging) + directory_bytes(receipts)
    if existing_publication_bytes > max_staging_bytes:
        raise CollectorError("existing staging and receipts exceed the aggregate byte cap")

    response_evidence: list[dict[str, Any]] = []
    fetched: dict[tuple[str, str], Any] = {}
    for symbol in SYMBOLS:
        for endpoint, params in (
            ("/api/v3/klines", {"symbol": symbol, "interval": "1d", "limit": lookback_days + 1}),
            ("/api/v3/ticker/24hr", {"symbol": symbol}),
        ):
            path = request_path(endpoint, params)
            payload, raw = fetcher(path)
            if not raw:
                raise CollectorError("fetcher returned an empty response")
            fetched[(symbol, endpoint)] = payload
            response_evidence.append(
                {
                    "endpoint": endpoint,
                    "symbol": symbol,
                    "request_path": path,
                    "sha256": hashlib.sha256(raw).hexdigest(),
                    "bytes": len(raw),
                }
            )

    now = collected_at or datetime.now(UTC)
    if now.tzinfo is None:
        raise CollectorError("collected_at must include a timezone")
    now = now.astimezone(UTC)
    collected_text = iso_utc(now)

    records: list[dict[str, Any]] = []
    bars: list[dict[str, Any]] = []
    metrics: list[dict[str, Any]] = []
    for symbol in SYMBOLS:
        records.append({"dataset": "instruments", "record": instrument_record(symbol, collected_text)})
        bars.extend(
            kline_records(
                symbol,
                fetched[(symbol, "/api/v3/klines")],
                collected_at=now,
                lookback_days=lookback_days,
            )
        )
        metrics.extend(
            ticker_metric_records(
                symbol,
                fetched[(symbol, "/api/v3/ticker/24hr")],
                collected_at=now,
            )
        )
    records.extend({"dataset": "market_bars", "record": item} for item in bars)
    records.extend({"dataset": "market_metrics", "record": item} for item in metrics)
    last_bar = max(from_millis(int(datetime.fromisoformat(item["close_time"].replace("Z", "+00:00")).timestamp() * 1000), "bar time") for item in bars)
    last_metric = max(datetime.fromisoformat(item["metric_time"].replace("Z", "+00:00")) for item in metrics)
    states = (
        source_state_record(
            "instruments", collected_at=now, last_event_at=now, max_freshness_seconds=3_600
        ),
        source_state_record(
            "market_bars",
            collected_at=now,
            last_event_at=last_bar,
            max_freshness_seconds=108_000,
        ),
        source_state_record(
            "market_metrics",
            collected_at=now,
            last_event_at=last_metric,
            max_freshness_seconds=3_600,
        ),
    )
    records.extend({"dataset": "source_state", "record": item} for item in states)
    records.sort(key=lambda item: (item["dataset"], item["record"]["source"], item["record"]["source_record_id"]))

    ndjson = b"".join(canonical_json(item) + b"\n" for item in records)
    if not ndjson or len(ndjson) > MAX_BATCH_BYTES:
        raise CollectorError("normalized batch is empty or exceeds its byte cap")
    digest = hashlib.sha256(ndjson).hexdigest()
    batch_name = f"batch-{digest}.ndjson"
    counts = Counter(item["dataset"] for item in records)
    receipt = {
        "manifest_version": 1,
        "batch_id": f"binance-public-{digest}",
        "source": SOURCE,
        "provider": "Binance",
        "origin": ORIGIN,
        "normalization_contract": {"name": "sam-research-core", "schema_version": 1},
        "collected_at": collected_text,
        "coverage": {
            "symbols": list(SYMBOLS),
            "normalized_symbols": dict(NORMALIZED),
            "kline_interval": "1d",
            "lookback_days": lookback_days,
            "ticker_window": "24h-rolling",
        },
        "records": {"total": len(records), "by_dataset": dict(sorted(counts.items()))},
        "staging": {"file": batch_name, "sha256": digest, "bytes": len(ndjson)},
        "responses": response_evidence,
        "provenance": {
            "authority": "official_binance_public_data_api",
            "authentication": "none",
            "trading_capability": "none",
        },
    }
    receipt_raw = canonical_json(receipt) + b"\n"
    new_bytes = 0
    if not (staging / batch_name).exists():
        new_bytes += len(ndjson)
    receipt_name = f"receipt-{digest}.json"
    if not (receipts / receipt_name).exists():
        new_bytes += len(receipt_raw)
    if existing_publication_bytes + new_bytes > max_staging_bytes:
        raise CollectorError("publication would exceed the aggregate staging byte cap")
    publish_immutable(staging, batch_name, ndjson)
    publish_immutable(receipts, receipt_name, receipt_raw)
    return {
        "status": "collected",
        "source": SOURCE,
        "batchSha256": digest,
        "recordCount": len(records),
        "datasets": dict(sorted(counts.items())),
        "authentication": "none",
        "tradingCapability": "none",
    }


def main() -> int:
    try:
        if os.environ.get("SAM_RESEARCH_BACKFILL_ENABLED", "0") != "0":
            raise CollectorError("broad backfill is disabled")
        lookback = bounded_int("SAM_RESEARCH_MAX_LOOKBACK_DAYS", 7, 1, 7)
        timeout = bounded_int("SAM_RESEARCH_HTTP_TIMEOUT_SECONDS", 5, 1, 10)
        response_cap = bounded_int(
            "SAM_RESEARCH_MAX_RESPONSE_BYTES", 262_144, 1_024, 262_144
        )
        staging_cap = bounded_int(
            "SAM_RESEARCH_STAGING_MAX_BYTES",
            256 * 1024 * 1024,
            1024 * 1024,
            256 * 1024 * 1024,
        )
        staging = Path(os.environ.get("SAM_RESEARCH_STAGING_ROOT", "/staging"))
        receipts = Path(os.environ.get("SAM_RESEARCH_RECEIPT_ROOT", "/receipts"))

        def fetcher(path: str) -> tuple[Any, bytes]:
            return fetch_public_json(
                path,
                timeout_seconds=timeout,
                max_response_bytes=response_cap,
            )

        result = collect(
            staging_root=staging,
            receipt_root=receipts,
            lookback_days=lookback,
            fetcher=fetcher,
            max_staging_bytes=staging_cap,
        )
        print(json.dumps(result, sort_keys=True, separators=(",", ":")))
        return 0
    except (CollectorError, ValueError) as exc:
        print(
            json.dumps(
                {"status": "error", "error": str(exc)},
                sort_keys=True,
                separators=(",", ":"),
            ),
            file=sys.stderr,
        )
        return 2
