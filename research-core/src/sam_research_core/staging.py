"""Offline, receipt-gated ingestion of reviewed worker batches.

The receipt is the commit marker. Staging files without a canonical matching
receipt are intentionally invisible to this consumer.
"""

from __future__ import annotations

import contextlib
import fcntl
import json
import os
import re
import stat
from collections import Counter
from dataclasses import dataclass
from datetime import timedelta
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit

from .errors import DataQualityError, IntegrityError, ManifestError, SchemaError
from .schema import MANIFEST_VERSION, SCHEMA_VERSION
from .storage import FactWriter, StoragePolicy
from .taxonomy import STAGING_DATASETS
from .util import (
    DataLayout,
    atomic_write_json,
    canonical_json_bytes,
    parse_timestamp,
    sha256_bytes,
    utc_now,
)
from .validation import prepare_record

_DIGEST = r"[0-9a-f]{64}"
_RECEIPT_NAME = re.compile(rf"receipt-({_DIGEST})\.json\Z")
_BATCH_NAME = re.compile(rf"batch-({_DIGEST})\.ndjson\Z")
_PROCESSED_NAME = re.compile(rf"processed-({_DIGEST})\.json\Z")

_RECEIPT_KEYS = frozenset(
    {
        "manifest_version",
        "batch_id",
        "source",
        "provider",
        "origin",
        "normalization_contract",
        "collected_at",
        "coverage",
        "records",
        "staging",
        "responses",
        "provenance",
    }
)
_CONTRACT_KEYS = frozenset({"name", "schema_version"})
_COVERAGE_KEYS = frozenset(
    {"symbols", "normalized_symbols", "kline_interval", "lookback_days", "ticker_window"}
)
_RECORD_KEYS = frozenset({"total", "by_dataset"})
_STAGING_KEYS = frozenset({"file", "sha256", "bytes"})
_RESPONSE_KEYS = frozenset({"endpoint", "symbol", "request_path", "sha256", "bytes"})
_PROVENANCE_KEYS = frozenset({"authority", "authentication", "trading_capability"})
_ENVELOPE_KEYS = frozenset({"dataset", "record"})


@dataclass(frozen=True)
class StagingPolicy:
    max_batch_bytes: int = 64 * 1024**2
    max_receipt_bytes: int = 64 * 1024
    max_records: int = 100_000
    max_line_bytes: int = 1024**2
    max_receipts: int = 1_000
    max_future_seconds: int = 300

    def validate(self) -> None:
        for field, value in self.__dict__.items():
            if not isinstance(value, int) or isinstance(value, bool) or value <= 0:
                raise ValueError(f"{field} must be a positive integer")
        if self.max_line_bytes > self.max_batch_bytes:
            raise ValueError("max_line_bytes may not exceed max_batch_bytes")


@dataclass(frozen=True)
class VerifiedBatch:
    digest: str
    receipt_name: str
    batch_name: str
    receipt_sha256: str
    receipt: dict[str, Any]
    records_by_dataset: dict[str, list[dict[str, Any]]]


@dataclass(frozen=True)
class StagingSummary:
    receipts_seen: int
    receipts_processed: int
    receipts_already_processed: int
    accepted_rows: int
    duplicate_rows: int
    files_created: tuple[str, ...]

    def to_dict(self) -> dict[str, Any]:
        return {
            "receipts_seen": self.receipts_seen,
            "receipts_processed": self.receipts_processed,
            "receipts_already_processed": self.receipts_already_processed,
            "accepted_rows": self.accepted_rows,
            "duplicate_rows": self.duplicate_rows,
            "files_created": list(self.files_created),
        }


def _expect_exact_keys(value: Any, expected: frozenset[str], label: str) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise ManifestError(f"{label} must be a JSON object")
    actual = set(value)
    if actual != expected:
        raise ManifestError(
            f"{label} keys differ from the v1 contract: "
            f"missing={sorted(expected - actual)}, extra={sorted(actual - expected)}"
        )
    return value


def _positive_int(value: Any, label: str, maximum: int | None = None) -> int:
    if not isinstance(value, int) or isinstance(value, bool) or value <= 0:
        raise ManifestError(f"{label} must be a positive integer")
    if maximum is not None and value > maximum:
        raise ManifestError(f"{label} exceeds limit {maximum}")
    return value


def _nonblank(value: Any, label: str) -> str:
    if not isinstance(value, str) or not value.strip() or value != value.strip():
        raise ManifestError(f"{label} must be a nonblank, trimmed string")
    return value


def _strict_json(raw: bytes, label: str) -> Any:
    def no_duplicate_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
        result: dict[str, Any] = {}
        for key, value in pairs:
            if key in result:
                raise ManifestError(f"{label} contains duplicate JSON key {key!r}")
            result[key] = value
        return result

    try:
        return json.loads(raw.decode("utf-8"), object_pairs_hook=no_duplicate_keys)
    except UnicodeDecodeError as exc:
        raise ManifestError(f"{label} must be UTF-8") from exc
    except json.JSONDecodeError as exc:
        raise ManifestError(f"{label} is invalid JSON: {exc}") from exc


def _ensure_root(path: Path, label: str) -> Path:
    if path.is_symlink() or not path.is_dir():
        raise IntegrityError(f"{label} must be an existing non-symlink directory: {path}")
    return path.resolve(strict=True)


def _read_regular_file(root: Path, name: str, max_bytes: int, label: str) -> bytes:
    if Path(name).name != name or "/" in name or "\\" in name or name in {".", ".."}:
        raise IntegrityError(f"{label} has an unsafe filename")
    directory_flags = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0)
    file_flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
    directory_fd = os.open(root, directory_flags)
    try:
        try:
            file_fd = os.open(name, file_flags, dir_fd=directory_fd)
        except OSError as exc:
            raise IntegrityError(f"cannot safely open {label} {name}: {exc}") from exc
        try:
            before = os.fstat(file_fd)
            if not stat.S_ISREG(before.st_mode) or before.st_nlink != 1:
                raise IntegrityError(f"{label} must be a regular single-link file")
            if before.st_size > max_bytes:
                raise DataQualityError(
                    f"{label} exceeds byte cap ({before.st_size} > {max_bytes})"
                )
            chunks: list[bytes] = []
            remaining = max_bytes + 1
            while remaining:
                chunk = os.read(file_fd, min(1024 * 1024, remaining))
                if not chunk:
                    break
                chunks.append(chunk)
                remaining -= len(chunk)
            raw = b"".join(chunks)
            after = os.fstat(file_fd)
            if len(raw) > max_bytes:
                raise DataQualityError(f"{label} grew beyond its byte cap while reading")
            if (
                before.st_dev,
                before.st_ino,
                before.st_size,
                before.st_mtime_ns,
            ) != (
                after.st_dev,
                after.st_ino,
                after.st_size,
                after.st_mtime_ns,
            ) or len(raw) != before.st_size:
                raise IntegrityError(f"{label} changed while being verified")
            return raw
        finally:
            os.close(file_fd)
    finally:
        os.close(directory_fd)


class StagingConsumer:
    """Consume only receipt-committed v1 batches, with no network access."""

    def __init__(
        self,
        data_root: str | os.PathLike[str],
        *,
        storage_policy: StoragePolicy | None = None,
        staging_policy: StagingPolicy | None = None,
    ):
        self.layout = DataLayout.from_path(data_root)
        self.storage_policy = storage_policy or StoragePolicy()
        self.staging_policy = staging_policy or StagingPolicy()
        self.storage_policy.validate()
        self.staging_policy.validate()
        self.staging_root = self.layout.root / "staging" / "incoming"
        self.receipts_incoming_root = self.layout.root / "receipts" / "incoming"
        self.processed_root = self.layout.root / "receipts" / "processed"

    def consume(self) -> StagingSummary:
        staging_root = _ensure_root(self.staging_root, "staging root")
        receipts_root = _ensure_root(self.receipts_incoming_root, "receipts incoming root")
        processed_root = self.processed_root
        processed_parent = _ensure_root(processed_root.parent, "receipts root")
        if processed_root.parent.resolve() != processed_parent:
            raise IntegrityError("processed receipt parent changed during validation")
        if processed_root.exists() and (processed_root.is_symlink() or not processed_root.is_dir()):
            raise IntegrityError("receipts/processed must be a non-symlink directory")
        processed_root.mkdir(mode=0o750, exist_ok=True)

        lock_path = processed_root / ".consumer.lock"
        with lock_path.open("a+b") as lock_handle:
            fcntl.flock(lock_handle.fileno(), fcntl.LOCK_EX)
            try:
                batches = self._verify_all(staging_root, receipts_root, processed_root)
                return self._consume_verified(batches, processed_root)
            finally:
                fcntl.flock(lock_handle.fileno(), fcntl.LOCK_UN)

    def _verify_all(
        self, staging_root: Path, receipts_root: Path, processed_root: Path
    ) -> list[tuple[VerifiedBatch, bool]]:
        staged_paths: list[Path] = []
        for entry in sorted(staging_root.iterdir(), key=lambda item: item.name):
            if entry.is_symlink() or not entry.is_file():
                raise IntegrityError(f"unexpected non-regular staging entry: {entry}")
            if not _BATCH_NAME.fullmatch(entry.name):
                raise ManifestError(f"noncanonical staging filename: {entry.name}")
            if entry.stat().st_size > self.staging_policy.max_batch_bytes:
                raise DataQualityError(f"staging file exceeds byte cap: {entry.name}")
            staged_paths.append(entry)
        if len(staged_paths) > self.staging_policy.max_receipts:
            raise DataQualityError("staging file count exceeds cap")

        receipt_paths: list[Path] = []
        for entry in sorted(receipts_root.iterdir(), key=lambda item: item.name):
            if entry.is_symlink() or not entry.is_file():
                raise IntegrityError(f"unexpected non-regular receipt entry: {entry}")
            if not _RECEIPT_NAME.fullmatch(entry.name):
                raise ManifestError(f"noncanonical receipt filename: {entry.name}")
            receipt_paths.append(entry)
        if len(receipt_paths) > self.staging_policy.max_receipts:
            raise DataQualityError(
                f"receipt count exceeds cap {self.staging_policy.max_receipts}"
            )
        self._verify_processed_directory(processed_root)

        verified: list[tuple[VerifiedBatch, bool]] = []
        for path in receipt_paths:
            match = _RECEIPT_NAME.fullmatch(path.name)
            assert match is not None
            digest = match.group(1)
            batch = self._verify_one(staging_root, receipts_root, path.name, digest)
            sidecar = processed_root / f"processed-{digest}.json"
            already_processed = sidecar.exists()
            if already_processed:
                self._verify_sidecar(processed_root, sidecar.name, batch)
            verified.append((batch, already_processed))
        return verified

    def _verify_processed_directory(self, processed_root: Path) -> None:
        for entry in processed_root.iterdir():
            if entry.name == ".consumer.lock":
                if entry.is_symlink() or not entry.is_file():
                    raise IntegrityError("consumer lock must be a regular file")
                continue
            if entry.is_symlink() or not entry.is_file():
                raise IntegrityError(f"unexpected processed receipt entry: {entry}")
            if not _PROCESSED_NAME.fullmatch(entry.name):
                raise ManifestError(f"noncanonical processed receipt filename: {entry.name}")

    def _verify_one(
        self, staging_root: Path, receipts_root: Path, receipt_name: str, digest: str
    ) -> VerifiedBatch:
        raw_receipt = _read_regular_file(
            receipts_root,
            receipt_name,
            self.staging_policy.max_receipt_bytes,
            "receipt",
        )
        receipt = _expect_exact_keys(
            _strict_json(raw_receipt, receipt_name), _RECEIPT_KEYS, receipt_name
        )
        if canonical_json_bytes(receipt) + b"\n" != raw_receipt:
            raise ManifestError(f"{receipt_name} is not canonical JSON plus LF")
        self._validate_receipt(receipt, digest)

        batch_name = receipt["staging"]["file"]
        raw_batch = _read_regular_file(
            staging_root,
            batch_name,
            self.staging_policy.max_batch_bytes,
            "staging batch",
        )
        if len(raw_batch) != receipt["staging"]["bytes"]:
            raise IntegrityError("staging byte count does not match receipt")
        if sha256_bytes(raw_batch) != digest:
            raise IntegrityError("staging SHA-256 does not match receipt and filenames")
        records = self._parse_batch(raw_batch, receipt)
        return VerifiedBatch(
            digest=digest,
            receipt_name=receipt_name,
            batch_name=batch_name,
            receipt_sha256=sha256_bytes(raw_receipt),
            receipt=receipt,
            records_by_dataset=records,
        )

    def _validate_receipt(self, receipt: dict[str, Any], digest: str) -> None:
        if receipt["manifest_version"] != MANIFEST_VERSION:
            raise ManifestError("receipt manifest_version must be 1")
        source = receipt["source"]
        if source == "binance_public_data_api":
            self._validate_binance_receipt(receipt, digest)
        elif source == "yahoo_finance_public":
            self._validate_yahoo_equity_receipt(receipt, digest)
        elif source == "sam_event_study_local":
            self._validate_event_study_receipt(receipt, digest)
        elif source == "sec_edgar_public":
            self._validate_sec_edgar_receipt(receipt, digest)
        elif source == "hkex_public":
            self._validate_hkex_receipt(receipt, digest)
        elif source == "news_public":
            self._validate_news_public_receipt(receipt, digest)
        else:
            raise ManifestError("unexpected v1 source")

    def _validate_binance_receipt(self, receipt: dict[str, Any], digest: str) -> None:
        if receipt["batch_id"] != f"binance-public-{digest}":
            raise ManifestError("batch_id must bind to the staging digest")
        if receipt["provider"] != "Binance":
            raise ManifestError("unexpected v1 provider")
        if receipt["origin"] != "https://data-api.binance.vision":
            raise ManifestError("unexpected v1 origin")
        origin = urlsplit(receipt["origin"])
        if origin.scheme != "https" or not origin.hostname or origin.username or origin.password:
            raise ManifestError("origin must be a credential-free HTTPS origin")

        contract = _expect_exact_keys(
            receipt["normalization_contract"], _CONTRACT_KEYS, "normalization_contract"
        )
        if contract != {"name": "sam-research-core", "schema_version": SCHEMA_VERSION}:
            raise ManifestError("unsupported normalization contract")
        collected_at = parse_timestamp(receipt["collected_at"], "collected_at")
        if not isinstance(receipt["collected_at"], str) or not receipt["collected_at"].endswith("Z"):
            raise ManifestError("collected_at must be a UTC ISO-8601 timestamp ending in Z")
        if collected_at > utc_now() + timedelta(seconds=self.staging_policy.max_future_seconds):
            raise ManifestError("collected_at is materially in the future")

        coverage = _expect_exact_keys(receipt["coverage"], _COVERAGE_KEYS, "coverage")
        symbols = coverage["symbols"]
        normalized = coverage["normalized_symbols"]
        if (
            not isinstance(symbols, list)
            or not symbols
            or any(not isinstance(symbol, str) or not symbol for symbol in symbols)
            or len(symbols) != len(set(symbols))
        ):
            raise ManifestError("coverage.symbols must be a nonempty unique string array")
        if symbols != ["BTCUSDT", "ETHUSDT"]:
            raise ManifestError("v1 coverage.symbols must be BTCUSDT then ETHUSDT")
        if not isinstance(normalized, dict) or list(normalized) != symbols:
            raise ManifestError("normalized_symbols keys must match coverage.symbols in order")
        if normalized != {"BTCUSDT": "BTC/USDT", "ETHUSDT": "ETH/USDT"}:
            raise ManifestError("unexpected v1 symbol normalization")
        if coverage["kline_interval"] != "1d" or coverage["ticker_window"] != "24h-rolling":
            raise ManifestError("unexpected v1 market windows")
        lookback = _positive_int(coverage["lookback_days"], "lookback_days", maximum=7)
        del collected_at

        records = _expect_exact_keys(receipt["records"], _RECORD_KEYS, "records")
        total = _positive_int(records["total"], "records.total", self.staging_policy.max_records)
        by_dataset = records["by_dataset"]
        if not isinstance(by_dataset, dict) or not by_dataset:
            raise ManifestError("records.by_dataset must be a nonempty count object")
        if not set(by_dataset).issubset(STAGING_DATASETS):
            raise ManifestError("records.by_dataset contains a non-allowlisted dataset")
        counts = {
            dataset: _positive_int(count, f"records.by_dataset.{dataset}")
            for dataset, count in by_dataset.items()
        }
        if sum(counts.values()) != total:
            raise ManifestError("records.by_dataset does not sum to records.total")

        staging = _expect_exact_keys(receipt["staging"], _STAGING_KEYS, "staging")
        expected_batch = f"batch-{digest}.ndjson"
        if staging["file"] != expected_batch or staging["sha256"] != digest:
            raise ManifestError("staging fields must bind to the receipt digest")
        _positive_int(staging["bytes"], "staging.bytes", self.staging_policy.max_batch_bytes)
        if not _BATCH_NAME.fullmatch(staging["file"]):
            raise ManifestError("staging.file is not canonical")

        responses = receipt["responses"]
        if not isinstance(responses, list) or len(responses) != len(symbols) * 2:
            raise ManifestError("responses must contain kline and ticker evidence per symbol")
        expected_pairs = [
            (symbol, endpoint)
            for symbol in symbols
            for endpoint in ("/api/v3/klines", "/api/v3/ticker/24hr")
        ]
        actual_pairs: list[tuple[str, str]] = []
        for index, response in enumerate(responses):
            item = _expect_exact_keys(response, _RESPONSE_KEYS, f"responses[{index}]")
            endpoint = _nonblank(item["endpoint"], f"responses[{index}].endpoint")
            symbol = _nonblank(item["symbol"], f"responses[{index}].symbol")
            request_path = _nonblank(
                item["request_path"], f"responses[{index}].request_path"
            )
            parsed_path = urlsplit(request_path)
            if (
                parsed_path.scheme
                or parsed_path.netloc
                or parsed_path.fragment
                or parsed_path.path != endpoint
            ):
                raise ManifestError("response request_path must be an exact relative API path")
            try:
                query = parse_qs(
                    parsed_path.query,
                    keep_blank_values=True,
                    strict_parsing=True,
                )
            except ValueError as exc:
                raise ManifestError("response request_path has an invalid query") from exc
            if endpoint == "/api/v3/klines":
                expected_query = {
                    "symbol": [symbol],
                    "interval": ["1d"],
                    "limit": [str(lookback + 1)],
                }
                expected_path = (
                    f"{endpoint}?symbol={symbol}&interval=1d&limit={lookback + 1}"
                )
            elif endpoint == "/api/v3/ticker/24hr":
                expected_query = {"symbol": [symbol]}
                expected_path = f"{endpoint}?symbol={symbol}"
            else:
                raise ManifestError("response endpoint is not allowlisted")
            if query != expected_query or request_path != expected_path:
                raise ManifestError("response request_path violates the exact public-data contract")
            if not isinstance(item["sha256"], str) or not re.fullmatch(_DIGEST, item["sha256"]):
                raise ManifestError("response sha256 must be lowercase 64-hex")
            _positive_int(item["bytes"], f"responses[{index}].bytes")
            actual_pairs.append((symbol, endpoint))
        if actual_pairs != expected_pairs:
            raise ManifestError("responses are missing or not in deterministic request order")

        provenance = _expect_exact_keys(
            receipt["provenance"], _PROVENANCE_KEYS, "provenance"
        )
        if provenance != {
            "authority": "official_binance_public_data_api",
            "authentication": "none",
            "trading_capability": "none",
        }:
            raise ManifestError("receipt provenance violates the public read-only contract")

    def _validate_yahoo_equity_receipt(self, receipt: dict[str, Any], digest: str) -> None:
        if receipt["batch_id"] != f"yahoo-public-{digest}":
            raise ManifestError("batch_id must bind to the staging digest")
        if receipt["provider"] != "Yahoo Finance":
            raise ManifestError("unexpected yahoo equity provider")
        if receipt["origin"] != "https://query1.finance.yahoo.com":
            raise ManifestError("unexpected yahoo equity origin")

        contract = _expect_exact_keys(
            receipt["normalization_contract"], _CONTRACT_KEYS, "normalization_contract"
        )
        if contract != {"name": "sam-research-core", "schema_version": SCHEMA_VERSION}:
            raise ManifestError("unsupported normalization contract")
        collected_at = parse_timestamp(receipt["collected_at"], "collected_at")
        if not isinstance(receipt["collected_at"], str) or not receipt["collected_at"].endswith("Z"):
            raise ManifestError("collected_at must be a UTC ISO-8601 timestamp ending in Z")
        if collected_at > utc_now() + timedelta(seconds=self.staging_policy.max_future_seconds):
            raise ManifestError("collected_at is materially in the future")

        coverage = _expect_exact_keys(receipt["coverage"], _COVERAGE_KEYS, "coverage")
        symbols = coverage["symbols"]
        normalized = coverage["normalized_symbols"]
        ticker_re = re.compile(r"^[A-Z][A-Z0-9.-]{0,9}\Z")
        if (
            not isinstance(symbols, list)
            or not (1 <= len(symbols) <= 40)
            or any(not isinstance(s, str) or not ticker_re.fullmatch(s) for s in symbols)
            or len(symbols) != len(set(symbols))
        ):
            raise ManifestError("yahoo coverage.symbols must contain 1..40 unique valid US tickers")
        if not isinstance(normalized, dict) or normalized != {s: s for s in symbols}:
            raise ManifestError("yahoo normalized_symbols must map each ticker to itself")
        if coverage["kline_interval"] != "1d" or coverage["ticker_window"] != "1d-close":
            raise ManifestError("unexpected yahoo market windows")
        _positive_int(coverage["lookback_days"], "lookback_days", maximum=30)

        records = _expect_exact_keys(receipt["records"], _RECORD_KEYS, "records")
        total = _positive_int(records["total"], "records.total", self.staging_policy.max_records)
        by_dataset = records["by_dataset"]
        if not isinstance(by_dataset, dict) or not by_dataset or not set(by_dataset).issubset(STAGING_DATASETS):
            raise ManifestError("records.by_dataset contains a non-allowlisted dataset")
        counts = {
            dataset: _positive_int(count, f"records.by_dataset.{dataset}")
            for dataset, count in by_dataset.items()
        }
        if sum(counts.values()) != total:
            raise ManifestError("records.by_dataset does not sum to records.total")

        staging = _expect_exact_keys(receipt["staging"], _STAGING_KEYS, "staging")
        expected_batch = f"batch-{digest}.ndjson"
        if staging["file"] != expected_batch or staging["sha256"] != digest:
            raise ManifestError("staging fields must bind to the receipt digest")
        _positive_int(staging["bytes"], "staging.bytes", self.staging_policy.max_batch_bytes)

        responses = receipt["responses"]
        if not isinstance(responses, list) or len(responses) != len(symbols):
            raise ManifestError("yahoo responses must contain one chart response per symbol")
        seen_symbols: list[str] = []
        for index, response in enumerate(responses):
            item = _expect_exact_keys(response, _RESPONSE_KEYS, f"responses[{index}]")
            symbol = _nonblank(item["symbol"], f"responses[{index}].symbol")
            endpoint = _nonblank(item["endpoint"], f"responses[{index}].endpoint")
            request_path = _nonblank(item["request_path"], f"responses[{index}].request_path")
            expected_ep = f"/v8/finance/chart/{symbol}"
            parsed_path = urlsplit(request_path)
            if (
                endpoint != expected_ep
                or parsed_path.scheme
                or parsed_path.netloc
                or parsed_path.fragment
                or parsed_path.path != expected_ep
            ):
                raise ManifestError("yahoo response endpoint/path violates allowlist")
            query = parse_qs(parsed_path.query, keep_blank_values=True, strict_parsing=True)
            if query.get("interval") != ["1d"]:
                raise ManifestError("yahoo response interval must be 1d")
            if not isinstance(item["sha256"], str) or not re.fullmatch(_DIGEST, item["sha256"]):
                raise ManifestError("response sha256 must be lowercase 64-hex")
            _positive_int(item["bytes"], f"responses[{index}].bytes")
            seen_symbols.append(symbol)
        if seen_symbols != symbols:
            raise ManifestError("yahoo responses must match coverage.symbols in order")

        provenance = _expect_exact_keys(receipt["provenance"], _PROVENANCE_KEYS, "provenance")
        if provenance != {
            "authority": "public_market_data",
            "authentication": "none",
            "trading_capability": "none",
        }:
            raise ManifestError("yahoo receipt provenance violates the public read-only contract")

    def _validate_event_study_receipt(self, receipt: dict[str, Any], digest: str) -> None:
        if receipt["batch_id"] != f"event-study-local-{digest}":
            raise ManifestError("batch_id must bind to the staging digest")
        if receipt["provider"] != "Sam Trader Event Study":
            raise ManifestError("unexpected event study provider")
        if receipt["origin"] != "local://sam-trader/market-intel/event-study":
            raise ManifestError("unexpected event study origin")

        contract = _expect_exact_keys(
            receipt["normalization_contract"], _CONTRACT_KEYS, "normalization_contract"
        )
        if contract != {"name": "sam-research-core", "schema_version": SCHEMA_VERSION}:
            raise ManifestError("unsupported normalization contract")
        collected_at = parse_timestamp(receipt["collected_at"], "collected_at")
        if not isinstance(receipt["collected_at"], str) or not receipt["collected_at"].endswith("Z"):
            raise ManifestError("collected_at must be a UTC ISO-8601 timestamp ending in Z")
        if collected_at > utc_now() + timedelta(seconds=self.staging_policy.max_future_seconds):
            raise ManifestError("collected_at is materially in the future")

        coverage = _expect_exact_keys(receipt["coverage"], _COVERAGE_KEYS, "coverage")
        symbols = coverage["symbols"]
        normalized = coverage["normalized_symbols"]
        symbol_re = re.compile(r"^[A-Z0-9][A-Z0-9./-]{0,19}\Z")
        if (
            not isinstance(symbols, list)
            or not (1 <= len(symbols) <= 80)
            or any(not isinstance(s, str) or not symbol_re.fullmatch(s) for s in symbols)
            or len(symbols) != len(set(symbols))
        ):
            raise ManifestError("event study coverage.symbols must contain 1..80 unique valid symbols")
        if not isinstance(normalized, dict) or normalized != {s: s for s in symbols}:
            raise ManifestError("event study normalized_symbols must map each symbol to itself")
        if coverage["kline_interval"] != "1h+1d" or coverage["ticker_window"] != "event-study":
            raise ManifestError("unexpected event study market windows")
        _positive_int(coverage["lookback_days"], "lookback_days", maximum=365)

        records = _expect_exact_keys(receipt["records"], _RECORD_KEYS, "records")
        total = _positive_int(records["total"], "records.total", self.staging_policy.max_records)
        by_dataset = records["by_dataset"]
        allowed_es_datasets = frozenset({"instruments", "news_events", "historical_outcomes", "source_state"})
        if not isinstance(by_dataset, dict) or not by_dataset or not set(by_dataset).issubset(allowed_es_datasets):
            raise ManifestError("event study records.by_dataset contains a non-allowlisted dataset")
        if "source_state" not in by_dataset:
            raise ManifestError("event study batch must include source_state")
        counts = {
            dataset: _positive_int(count, f"records.by_dataset.{dataset}")
            for dataset, count in by_dataset.items()
        }
        if sum(counts.values()) != total:
            raise ManifestError("records.by_dataset does not sum to records.total")

        staging = _expect_exact_keys(receipt["staging"], _STAGING_KEYS, "staging")
        expected_batch = f"batch-{digest}.ndjson"
        if staging["file"] != expected_batch or staging["sha256"] != digest:
            raise ManifestError("staging fields must bind to the receipt digest")
        _positive_int(staging["bytes"], "staging.bytes", self.staging_policy.max_batch_bytes)

        responses = receipt["responses"]
        if not isinstance(responses, list) or not (1 <= len(responses) <= 20):
            raise ManifestError("event study responses must contain 1..20 local audit evidence items")
        for index, response in enumerate(responses):
            item = _expect_exact_keys(response, _RESPONSE_KEYS, f"responses[{index}]")
            _nonblank(item["symbol"], f"responses[{index}].symbol")
            endpoint = _nonblank(item["endpoint"], f"responses[{index}].endpoint")
            request_path = _nonblank(item["request_path"], f"responses[{index}].request_path")
            parsed_path = urlsplit(request_path)
            if (
                endpoint != "/local/event_study"
                or parsed_path.scheme
                or parsed_path.netloc
                or parsed_path.fragment
                or parsed_path.path != "/local/event_study"
            ):
                raise ManifestError("event study response endpoint/path violates allowlist")
            if not isinstance(item["sha256"], str) or not re.fullmatch(_DIGEST, item["sha256"]):
                raise ManifestError("response sha256 must be lowercase 64-hex")
            _positive_int(item["bytes"], f"responses[{index}].bytes")

        provenance = _expect_exact_keys(receipt["provenance"], _PROVENANCE_KEYS, "provenance")
        if provenance != {
            "authority": "local_quantitative_event_study",
            "authentication": "none",
            "trading_capability": "none",
        }:
            raise ManifestError("event study receipt provenance violates local read-only contract")

    def _validate_sec_edgar_receipt(self, receipt: dict[str, Any], digest: str) -> None:
        if receipt["batch_id"] != f"sec-edgar-public-{digest}":
            raise ManifestError("batch_id must bind to the staging digest")
        if receipt["provider"] != "SEC EDGAR":
            raise ManifestError("unexpected sec_edgar provider")
        if receipt["origin"] != "https://data.sec.gov":
            raise ManifestError("unexpected sec_edgar origin")

        contract = _expect_exact_keys(
            receipt["normalization_contract"], _CONTRACT_KEYS, "normalization_contract"
        )
        if contract != {"name": "sam-research-core", "schema_version": SCHEMA_VERSION}:
            raise ManifestError("unsupported normalization contract")
        collected_at = parse_timestamp(receipt["collected_at"], "collected_at")
        if not isinstance(receipt["collected_at"], str) or not receipt["collected_at"].endswith("Z"):
            raise ManifestError("collected_at must be a UTC ISO-8601 timestamp ending in Z")
        if collected_at > utc_now() + timedelta(seconds=self.staging_policy.max_future_seconds):
            raise ManifestError("collected_at is materially in the future")

        coverage = _expect_exact_keys(receipt["coverage"], _COVERAGE_KEYS, "coverage")
        symbols = coverage["symbols"]
        normalized = coverage["normalized_symbols"]
        ticker_re = re.compile(r"^[A-Z][A-Z0-9.-]{0,9}\Z")
        if (
            not isinstance(symbols, list)
            or not (1 <= len(symbols) <= 60)
            or any(not isinstance(s, str) or not ticker_re.fullmatch(s) for s in symbols)
            or len(symbols) != len(set(symbols))
        ):
            raise ManifestError("sec_edgar coverage.symbols must contain 1..60 unique valid US tickers")
        if not isinstance(normalized, dict) or normalized != {s: s for s in symbols}:
            raise ManifestError("sec_edgar normalized_symbols must map each ticker to itself")
        if coverage["kline_interval"] != "filing" or coverage["ticker_window"] != "edgar-xbrl":
            raise ManifestError("unexpected sec_edgar market windows")
        _positive_int(coverage["lookback_days"], "lookback_days", maximum=1460)

        records = _expect_exact_keys(receipt["records"], _RECORD_KEYS, "records")
        total = _positive_int(records["total"], "records.total", self.staging_policy.max_records)
        by_dataset = records["by_dataset"]
        allowed_sec_datasets = frozenset({"instruments", "fundamentals", "news_events", "source_state"})
        if not isinstance(by_dataset, dict) or not by_dataset or not set(by_dataset).issubset(allowed_sec_datasets):
            raise ManifestError("sec_edgar records.by_dataset contains a non-allowlisted dataset")
        if "source_state" not in by_dataset:
            raise ManifestError("sec_edgar batch must include source_state")
        counts = {
            dataset: _positive_int(count, f"records.by_dataset.{dataset}")
            for dataset, count in by_dataset.items()
        }
        if sum(counts.values()) != total:
            raise ManifestError("records.by_dataset does not sum to records.total")

        staging = _expect_exact_keys(receipt["staging"], _STAGING_KEYS, "staging")
        expected_batch = f"batch-{digest}.ndjson"
        if staging["file"] != expected_batch or staging["sha256"] != digest:
            raise ManifestError("staging fields must bind to the receipt digest")
        _positive_int(staging["bytes"], "staging.bytes", self.staging_policy.max_batch_bytes)

        responses = receipt["responses"]
        if not isinstance(responses, list) or not (1 <= len(responses) <= 120):
            raise ManifestError("sec_edgar responses must contain 1..120 SEC API evidence items")
        sec_path_re = re.compile(r"^/(?:submissions|api/xbrl/companyfacts)/CIK\d{10}\.json\Z")
        symbol_set = set(symbols)
        for index, response in enumerate(responses):
            item = _expect_exact_keys(response, _RESPONSE_KEYS, f"responses[{index}]")
            symbol = _nonblank(item["symbol"], f"responses[{index}].symbol")
            endpoint = _nonblank(item["endpoint"], f"responses[{index}].endpoint")
            request_path = _nonblank(item["request_path"], f"responses[{index}].request_path")
            if symbol not in symbol_set:
                raise ManifestError("sec_edgar response symbol is outside coverage")
            parsed_path = urlsplit(request_path)
            if (
                endpoint != request_path
                or parsed_path.scheme
                or parsed_path.netloc
                or parsed_path.query
                or parsed_path.fragment
                or not sec_path_re.fullmatch(endpoint)
            ):
                raise ManifestError("sec_edgar response endpoint/path violates allowlist")
            if not isinstance(item["sha256"], str) or not re.fullmatch(_DIGEST, item["sha256"]):
                raise ManifestError("response sha256 must be lowercase 64-hex")
            _positive_int(item["bytes"], f"responses[{index}].bytes")

        provenance = _expect_exact_keys(receipt["provenance"], _PROVENANCE_KEYS, "provenance")
        if provenance != {
            "authority": "official_sec_edgar_public_api",
            "authentication": "none",
            "trading_capability": "none",
        }:
            raise ManifestError("sec_edgar receipt provenance violates the public read-only contract")

    def _validate_hkex_receipt(self, receipt: dict[str, Any], digest: str) -> None:
        if receipt["batch_id"] != f"hkex-public-{digest}":
            raise ManifestError("batch_id must bind to the staging digest")
        if receipt["provider"] != "HKEX via Yahoo Finance":
            raise ManifestError("unexpected hkex provider")
        if receipt["origin"] != "https://query1.finance.yahoo.com":
            raise ManifestError("unexpected hkex origin")

        contract = _expect_exact_keys(
            receipt["normalization_contract"], _CONTRACT_KEYS, "normalization_contract"
        )
        if contract != {"name": "sam-research-core", "schema_version": SCHEMA_VERSION}:
            raise ManifestError("unsupported normalization contract")
        collected_at = parse_timestamp(receipt["collected_at"], "collected_at")
        if not isinstance(receipt["collected_at"], str) or not receipt["collected_at"].endswith("Z"):
            raise ManifestError("collected_at must be a UTC ISO-8601 timestamp ending in Z")
        if collected_at > utc_now() + timedelta(seconds=self.staging_policy.max_future_seconds):
            raise ManifestError("collected_at is materially in the future")

        coverage = _expect_exact_keys(receipt["coverage"], _COVERAGE_KEYS, "coverage")
        symbols = coverage["symbols"]
        normalized = coverage["normalized_symbols"]
        hkex_re = re.compile(r"^\d{4}\.HK\Z")
        if (
            not isinstance(symbols, list)
            or not (1 <= len(symbols) <= 40)
            or any(not isinstance(s, str) or not hkex_re.fullmatch(s) for s in symbols)
            or len(symbols) != len(set(symbols))
        ):
            raise ManifestError("hkex coverage.symbols must contain 1..40 unique valid HKEX tickers")
        if not isinstance(normalized, dict) or normalized != {s: s for s in symbols}:
            raise ManifestError("hkex normalized_symbols must map each ticker to itself")
        if coverage["kline_interval"] != "1d" or coverage["ticker_window"] != "1d-close":
            raise ManifestError("unexpected hkex market windows")
        _positive_int(coverage["lookback_days"], "lookback_days", maximum=30)

        records = _expect_exact_keys(receipt["records"], _RECORD_KEYS, "records")
        total = _positive_int(records["total"], "records.total", self.staging_policy.max_records)
        by_dataset = records["by_dataset"]
        allowed_hkex_datasets = frozenset(
            {"instruments", "market_bars", "market_metrics", "news_events", "source_state"}
        )
        if not isinstance(by_dataset, dict) or not by_dataset or not set(by_dataset).issubset(allowed_hkex_datasets):
            raise ManifestError("hkex records.by_dataset contains a non-allowlisted dataset")
        if "source_state" not in by_dataset:
            raise ManifestError("hkex batch must include source_state")
        counts = {
            dataset: _positive_int(count, f"records.by_dataset.{dataset}")
            for dataset, count in by_dataset.items()
        }
        if sum(counts.values()) != total:
            raise ManifestError("records.by_dataset does not sum to records.total")

        staging = _expect_exact_keys(receipt["staging"], _STAGING_KEYS, "staging")
        expected_batch = f"batch-{digest}.ndjson"
        if staging["file"] != expected_batch or staging["sha256"] != digest:
            raise ManifestError("staging fields must bind to the receipt digest")
        _positive_int(staging["bytes"], "staging.bytes", self.staging_policy.max_batch_bytes)

        responses = receipt["responses"]
        if not isinstance(responses, list) or not (len(symbols) <= len(responses) <= len(symbols) * 2):
            raise ManifestError("hkex responses must include chart (and optional RSS) evidence per symbol")
        chart_symbols: list[str] = []
        symbol_set = set(symbols)
        for index, response in enumerate(responses):
            item = _expect_exact_keys(response, _RESPONSE_KEYS, f"responses[{index}]")
            symbol = _nonblank(item["symbol"], f"responses[{index}].symbol")
            endpoint = _nonblank(item["endpoint"], f"responses[{index}].endpoint")
            request_path = _nonblank(item["request_path"], f"responses[{index}].request_path")
            if symbol not in symbol_set:
                raise ManifestError("hkex response symbol is outside coverage")
            parsed_path = urlsplit(request_path)
            if parsed_path.scheme or parsed_path.netloc or parsed_path.fragment or parsed_path.path != endpoint:
                raise ManifestError("hkex response endpoint/path violates allowlist")
            query = parse_qs(parsed_path.query, keep_blank_values=True, strict_parsing=True)
            if endpoint == f"/v8/finance/chart/{symbol}":
                if query.get("interval") != ["1d"]:
                    raise ManifestError("hkex chart response interval must be 1d")
                chart_symbols.append(symbol)
            elif endpoint == "/rss/2.0/headline":
                if query.get("s") != [symbol] or query.get("region") != ["HK"]:
                    raise ManifestError("hkex rss response query violates allowlist")
            else:
                raise ManifestError("hkex response endpoint violates allowlist")
            if not isinstance(item["sha256"], str) or not re.fullmatch(_DIGEST, item["sha256"]):
                raise ManifestError("response sha256 must be lowercase 64-hex")
            _positive_int(item["bytes"], f"responses[{index}].bytes")
        if chart_symbols != symbols:
            raise ManifestError("hkex chart responses must match coverage.symbols in order")

        provenance = _expect_exact_keys(receipt["provenance"], _PROVENANCE_KEYS, "provenance")
        if provenance != {
            "authority": "public_hkex_market_data",
            "authentication": "none",
            "trading_capability": "none",
        }:
            raise ManifestError("hkex receipt provenance violates the public read-only contract")

    def _validate_news_public_receipt(self, receipt: dict[str, Any], digest: str) -> None:
        if receipt["batch_id"] != f"news-public-{digest}":
            raise ManifestError("batch_id must bind to the staging digest")
        if receipt["provider"] != "Sam Trader Public News":
            raise ManifestError("unexpected news_public provider")
        if receipt["origin"] != "local://sam-trader/market-intel/intel-hot":
            raise ManifestError("unexpected news_public origin")

        contract = _expect_exact_keys(
            receipt["normalization_contract"], _CONTRACT_KEYS, "normalization_contract"
        )
        if contract != {"name": "sam-research-core", "schema_version": SCHEMA_VERSION}:
            raise ManifestError("unsupported normalization contract")
        collected_at = parse_timestamp(receipt["collected_at"], "collected_at")
        if not isinstance(receipt["collected_at"], str) or not receipt["collected_at"].endswith("Z"):
            raise ManifestError("collected_at must be a UTC ISO-8601 timestamp ending in Z")
        if collected_at > utc_now() + timedelta(seconds=self.staging_policy.max_future_seconds):
            raise ManifestError("collected_at is materially in the future")

        coverage = _expect_exact_keys(receipt["coverage"], _COVERAGE_KEYS, "coverage")
        symbols = coverage["symbols"]
        normalized = coverage["normalized_symbols"]
        symbol_re = re.compile(r"^[A-Z0-9][A-Z0-9./-]{0,19}\Z")
        if (
            not isinstance(symbols, list)
            or not (1 <= len(symbols) <= 100)
            or any(not isinstance(s, str) or not symbol_re.fullmatch(s) for s in symbols)
            or len(symbols) != len(set(symbols))
        ):
            raise ManifestError("news_public coverage.symbols must contain 1..100 unique valid symbols")
        if not isinstance(normalized, dict) or normalized != {s: s for s in symbols}:
            raise ManifestError("news_public normalized_symbols must map each symbol to itself")
        if coverage["kline_interval"] != "rss" or coverage["ticker_window"] != "public-news":
            raise ManifestError("unexpected news_public market windows")
        _positive_int(coverage["lookback_days"], "lookback_days", maximum=180)

        records = _expect_exact_keys(receipt["records"], _RECORD_KEYS, "records")
        total = _positive_int(records["total"], "records.total", self.staging_policy.max_records)
        by_dataset = records["by_dataset"]
        allowed_news_datasets = frozenset({"instruments", "news_events", "source_state"})
        if not isinstance(by_dataset, dict) or not by_dataset or not set(by_dataset).issubset(allowed_news_datasets):
            raise ManifestError("news_public records.by_dataset contains a non-allowlisted dataset")
        if "source_state" not in by_dataset:
            raise ManifestError("news_public batch must include source_state")
        counts = {
            dataset: _positive_int(count, f"records.by_dataset.{dataset}")
            for dataset, count in by_dataset.items()
        }
        if sum(counts.values()) != total:
            raise ManifestError("records.by_dataset does not sum to records.total")

        staging = _expect_exact_keys(receipt["staging"], _STAGING_KEYS, "staging")
        expected_batch = f"batch-{digest}.ndjson"
        if staging["file"] != expected_batch or staging["sha256"] != digest:
            raise ManifestError("staging fields must bind to the receipt digest")
        _positive_int(staging["bytes"], "staging.bytes", self.staging_policy.max_batch_bytes)

        responses = receipt["responses"]
        if not isinstance(responses, list) or not (1 <= len(responses) <= 20):
            raise ManifestError("news_public responses must contain 1..20 local audit evidence items")
        for index, response in enumerate(responses):
            item = _expect_exact_keys(response, _RESPONSE_KEYS, f"responses[{index}]")
            _nonblank(item["symbol"], f"responses[{index}].symbol")
            endpoint = _nonblank(item["endpoint"], f"responses[{index}].endpoint")
            request_path = _nonblank(item["request_path"], f"responses[{index}].request_path")
            parsed_path = urlsplit(request_path)
            if (
                endpoint != "/local/intel_hot"
                or parsed_path.scheme
                or parsed_path.netloc
                or parsed_path.fragment
                or parsed_path.path != "/local/intel_hot"
            ):
                raise ManifestError("news_public response endpoint/path violates allowlist")
            if not isinstance(item["sha256"], str) or not re.fullmatch(_DIGEST, item["sha256"]):
                raise ManifestError("response sha256 must be lowercase 64-hex")
            _positive_int(item["bytes"], f"responses[{index}].bytes")

        provenance = _expect_exact_keys(receipt["provenance"], _PROVENANCE_KEYS, "provenance")
        if provenance != {
            "authority": "public_rss_news_archive",
            "authentication": "none",
            "trading_capability": "none",
        }:
            raise ManifestError("news_public receipt provenance violates local read-only contract")

    def _parse_batch(
        self, raw_batch: bytes, receipt: dict[str, Any]
    ) -> dict[str, list[dict[str, Any]]]:
        if not raw_batch or not raw_batch.endswith(b"\n") or b"\r" in raw_batch:
            raise ManifestError("batch must be nonempty canonical NDJSON using LF endings")
        lines = raw_batch.splitlines(keepends=True)
        if len(lines) != receipt["records"]["total"]:
            raise ManifestError("NDJSON line count does not match records.total")
        if len(lines) > self.staging_policy.max_records:
            raise DataQualityError("NDJSON record count exceeds cap")

        result: dict[str, list[dict[str, Any]]] = {}
        counts: Counter[str] = Counter()
        previous_key: tuple[str, str, str] | None = None
        collected_at = parse_timestamp(receipt["collected_at"], "collected_at")
        normalized_symbols = set(receipt["coverage"]["normalized_symbols"].values())
        for line_number, raw_line in enumerate(lines, start=1):
            if len(raw_line) > self.staging_policy.max_line_bytes:
                raise DataQualityError(f"NDJSON line {line_number} exceeds byte cap")
            envelope = _expect_exact_keys(
                _strict_json(raw_line[:-1], f"batch line {line_number}"),
                _ENVELOPE_KEYS,
                f"batch line {line_number}",
            )
            if canonical_json_bytes(envelope) + b"\n" != raw_line:
                raise ManifestError(f"batch line {line_number} is not canonical JSON")
            dataset = envelope["dataset"]
            if not isinstance(dataset, str) or dataset not in STAGING_DATASETS:
                raise SchemaError(f"batch line {line_number} uses a non-allowlisted dataset")
            record = envelope["record"]
            if not isinstance(record, dict):
                raise SchemaError(f"batch line {line_number}.record must be an object")
            prepared = prepare_record(dataset, record)
            if prepared["source"] != receipt["source"]:
                raise DataQualityError("record source does not match receipt source")
            if prepared["ingested_at"] != collected_at:
                raise DataQualityError("record ingested_at must equal receipt collected_at")
            if prepared["available_at"] > collected_at:
                raise DataQualityError("record available_at cannot follow receipt collected_at")
            if "symbol" in prepared and prepared["symbol"] not in normalized_symbols:
                raise DataQualityError("record symbol is outside receipt coverage")
            key = (dataset, prepared["source"], prepared["source_record_id"])
            if previous_key is not None and key <= previous_key:
                raise DataQualityError(
                    "NDJSON records must be uniquely sorted by dataset, source, source_record_id"
                )
            previous_key = key
            result.setdefault(dataset, []).append(record)
            counts[dataset] += 1
        if dict(counts) != receipt["records"]["by_dataset"]:
            raise ManifestError("actual dataset counts do not match receipt records.by_dataset")
        return result

    def _verify_sidecar(
        self, processed_root: Path, sidecar_name: str, batch: VerifiedBatch
    ) -> None:
        raw = _read_regular_file(
            processed_root,
            sidecar_name,
            self.staging_policy.max_receipt_bytes,
            "processed sidecar",
        )
        payload = _strict_json(raw, sidecar_name)
        expected_keys = frozenset(
            {
                "manifest_version",
                "status",
                "batch_sha256",
                "receipt_sha256",
                "receipt_file",
                "batch_file",
                "processed_at",
                "result",
            }
        )
        _expect_exact_keys(payload, expected_keys, sidecar_name)
        if canonical_json_bytes(payload) + b"\n" != raw:
            raise ManifestError("processed sidecar is not canonical JSON")
        if (
            payload["manifest_version"] != MANIFEST_VERSION
            or payload["status"] != "processed"
            or payload["batch_sha256"] != batch.digest
            or payload["receipt_sha256"] != batch.receipt_sha256
            or payload["receipt_file"] != batch.receipt_name
            or payload["batch_file"] != batch.batch_name
        ):
            raise IntegrityError("processed sidecar does not match its committed batch")
        parse_timestamp(payload["processed_at"], "processed_at")
        if not isinstance(payload["result"], dict):
            raise ManifestError("processed sidecar result must be an object")

    def _consume_verified(
        self, batches: list[tuple[VerifiedBatch, bool]], processed_root: Path
    ) -> StagingSummary:
        processed = 0
        already = 0
        accepted = 0
        duplicates = 0
        files: list[str] = []
        writer = FactWriter(self.layout.root, self.storage_policy)
        for batch, was_processed in batches:
            if was_processed:
                already += 1
                continue
            result = writer.append_many(batch.records_by_dataset)
            sidecar_payload = {
                "manifest_version": MANIFEST_VERSION,
                "status": "processed",
                "batch_sha256": batch.digest,
                "receipt_sha256": batch.receipt_sha256,
                "receipt_file": batch.receipt_name,
                "batch_file": batch.batch_name,
                "processed_at": utc_now().isoformat().replace("+00:00", "Z"),
                "result": result.to_dict(),
            }
            atomic_write_json(
                processed_root / f"processed-{batch.digest}.json", sidecar_payload
            )
            processed += 1
            accepted += result.accepted_rows
            duplicates += result.duplicate_rows
            files.extend(result.files_created)
        return StagingSummary(
            receipts_seen=len(batches),
            receipts_processed=processed,
            receipts_already_processed=already,
            accepted_rows=accepted,
            duplicate_rows=duplicates,
            files_created=tuple(files),
        )
