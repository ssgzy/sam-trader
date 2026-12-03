"""Normalization and data-quality invariants for incoming facts."""

from __future__ import annotations

import hashlib
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from typing import Any, Iterable

from .errors import DataQualityError, SchemaError
from .schema import SCHEMA_VERSION, SCHEMAS, Column
from .taxonomy import (
    ASSET_CLASSES,
    DATASETS,
    EVENT_TYPES,
    FUNDAMENTAL_METRICS,
    IMPORTANCE_LEVELS,
    MARKET_METRICS,
    SENTIMENTS,
    SOURCE_STATUSES,
)
from .util import canonical_json_bytes, parse_date, parse_timestamp, sha256_bytes

_AUTO_COLUMNS = frozenset({"fact_id", "payload_sha256"})


def _coerce(column: Column, value: Any) -> Any:
    if value is None:
        if column.nullable:
            return None
        raise SchemaError(f"{column.name} may not be null")

    sql_type = column.sql_type.upper()
    try:
        if sql_type == "TIMESTAMPTZ":
            return parse_timestamp(value, column.name)
        if sql_type == "DATE":
            return parse_date(value, column.name)
        if sql_type.startswith("DECIMAL"):
            parsed = Decimal(str(value))
            if not parsed.is_finite():
                raise ValueError("must be finite")
            return parsed
        if sql_type in {"INTEGER", "BIGINT"}:
            if isinstance(value, bool):
                raise ValueError("boolean is not an integer")
            return int(value)
        if sql_type == "DOUBLE":
            parsed_float = float(value)
            if parsed_float != parsed_float or parsed_float in {float("inf"), float("-inf")}:
                raise ValueError("must be finite")
            return parsed_float
        if sql_type == "BOOLEAN":
            if not isinstance(value, bool):
                raise ValueError("must be boolean")
            return value
        if sql_type == "VARCHAR":
            if not isinstance(value, str):
                raise ValueError("must be a string")
            if not value.strip() and not column.nullable:
                raise ValueError("must not be blank")
            return value.strip()
    except (ValueError, TypeError, InvalidOperation) as exc:
        raise SchemaError(f"invalid {column.name}: {exc}") from exc
    raise SchemaError(f"unsupported SQL type {column.sql_type}")


def prepare_record(dataset: str, incoming: dict[str, Any]) -> dict[str, Any]:
    if dataset not in SCHEMAS:
        raise SchemaError(f"unknown dataset: {dataset}")
    if not isinstance(incoming, dict):
        raise SchemaError("incoming fact must be a mapping")

    schema = SCHEMAS[dataset]
    expected = set(schema.column_names) - _AUTO_COLUMNS
    supplied = set(incoming)
    missing = expected - supplied
    extra = supplied - expected
    if missing or extra:
        pieces = []
        if missing:
            pieces.append(f"missing={sorted(missing)}")
        if extra:
            pieces.append(f"extra={sorted(extra)}")
        raise SchemaError(f"{dataset} schema mismatch: {'; '.join(pieces)}")

    normalized: dict[str, Any] = {}
    for column in schema.columns:
        if column.name in _AUTO_COLUMNS:
            continue
        normalized[column.name] = _coerce(column, incoming[column.name])

    if normalized["schema_version"] != SCHEMA_VERSION:
        raise SchemaError(
            f"{dataset}.schema_version must equal supported version {SCHEMA_VERSION}"
        )
    _validate_common(dataset, normalized)
    _validate_dataset(dataset, normalized)

    digest_payload = {
        key: value
        for key, value in normalized.items()
        if key != "ingested_at"
    }
    payload_sha256 = sha256_bytes(canonical_json_bytes(digest_payload))
    identity = "\0".join(
        (
            str(SCHEMA_VERSION),
            dataset,
            normalized["source"],
            normalized["source_record_id"],
            payload_sha256,
        )
    ).encode("utf-8")
    fact_id = f"f_{hashlib.sha256(identity).hexdigest()}"
    normalized["fact_id"] = fact_id
    normalized["payload_sha256"] = payload_sha256
    return {name: normalized[name] for name in schema.column_names}


def prepare_records(dataset: str, records: Iterable[dict[str, Any]]) -> list[dict[str, Any]]:
    prepared = [prepare_record(dataset, record) for record in records]
    fact_ids = [record["fact_id"] for record in prepared]
    if len(fact_ids) != len(set(fact_ids)):
        raise DataQualityError(f"{dataset} batch contains duplicate facts")
    return sorted(prepared, key=lambda item: item["fact_id"])


def _validate_common(dataset: str, record: dict[str, Any]) -> None:
    if record["available_at"] < record["event_time"]:
        raise DataQualityError(
            f"{dataset}: available_at precedes event_time for {record['source_record_id']}"
        )
    if len(record["source_record_id"]) > 512:
        raise DataQualityError(f"{dataset}: source_record_id is too long")


def _require_choice(dataset: str, field: str, value: str, choices: frozenset[str]) -> None:
    if value not in choices:
        raise DataQualityError(f"{dataset}: unknown {field}={value!r}")


def _validate_dataset(dataset: str, record: dict[str, Any]) -> None:
    if dataset in {"instruments", "market_bars", "market_metrics", "fundamentals"}:
        _require_choice(dataset, "asset_class", record["asset_class"], ASSET_CLASSES)

    if dataset == "instruments":
        if record["event_time"] != record["effective_time"]:
            raise DataQualityError("instruments: event_time must equal effective_time")
    elif dataset == "market_bars":
        if record["open_time"] >= record["close_time"]:
            raise DataQualityError("market_bars: open_time must precede close_time")
        if record["event_time"] != record["close_time"]:
            raise DataQualityError("market_bars: event_time must equal close_time")
        if record["available_at"] < record["close_time"]:
            raise DataQualityError("market_bars: bar may not be available before close")
        if record["volume"] < 0:
            raise DataQualityError("market_bars: volume may not be negative")
        if record["high"] < max(record["open"], record["close"], record["low"]):
            raise DataQualityError("market_bars: high violates OHLC envelope")
        if record["low"] > min(record["open"], record["close"], record["high"]):
            raise DataQualityError("market_bars: low violates OHLC envelope")
    elif dataset == "market_metrics":
        _require_choice(dataset, "metric_name", record["metric_name"], MARKET_METRICS)
        if record["event_time"] != record["metric_time"]:
            raise DataQualityError("market_metrics: event_time must equal metric_time")
        if record["metric_name"] in {
            "open_interest",
            "market_cap",
            "last_price",
            "quote_volume_24h",
        } and record["value"] < 0:
            raise DataQualityError(f"market_metrics: {record['metric_name']} may not be negative")
    elif dataset == "fundamentals":
        _require_choice(
            dataset, "metric_name", record["metric_name"], FUNDAMENTAL_METRICS
        )
        if record["period_start"] is not None and record["period_start"] > record["period_end"]:
            raise DataQualityError("fundamentals: period_start follows period_end")
        if record["filed_at"].date() < record["period_end"]:
            raise DataQualityError("fundamentals: filed_at precedes period_end")
        if record["event_time"] != record["filed_at"]:
            raise DataQualityError("fundamentals: event_time must equal filed_at")
        quarter = record["fiscal_quarter"]
        if quarter is not None and quarter not in {1, 2, 3, 4}:
            raise DataQualityError("fundamentals: fiscal_quarter must be 1..4")
    elif dataset == "news_events":
        _require_choice(dataset, "event_type", record["event_type"], EVENT_TYPES)
        _require_choice(dataset, "sentiment", record["sentiment"], SENTIMENTS)
        _require_choice(dataset, "importance", record["importance"], IMPORTANCE_LEVELS)
        if not 0.0 <= record["confidence"] <= 1.0:
            raise DataQualityError("news_events: confidence must be between 0 and 1")
        if record["event_time"] != record["published_time"]:
            raise DataQualityError("news_events: event_time must equal published_time")
    elif dataset == "historical_outcomes":
        _require_choice(dataset, "event_type", record["event_type"], EVENT_TYPES)
        if record["horizon_days"] <= 0:
            raise DataQualityError("historical_outcomes: horizon_days must be positive")
        if record["anchor_time"] >= record["outcome_time"]:
            raise DataQualityError("historical_outcomes: outcome must follow anchor")
        if record["event_time"] != record["outcome_time"]:
            raise DataQualityError("historical_outcomes: event_time must equal outcome_time")
        if record["available_at"] < record["outcome_time"]:
            raise DataQualityError("historical_outcomes: result is visible before completion")
    elif dataset == "source_state":
        if record["dataset_name"] not in DATASETS:
            raise DataQualityError("source_state: unknown dataset_name")
        _require_choice(dataset, "status", record["status"], SOURCE_STATUSES)
        if record["event_time"] != record["observed_at"]:
            raise DataQualityError("source_state: event_time must equal observed_at")
        if record["freshness_seconds"] is not None and record["freshness_seconds"] < 0:
            raise DataQualityError("source_state: freshness_seconds may not be negative")
        if record["error_count"] < 0:
            raise DataQualityError("source_state: error_count may not be negative")
    elif dataset == "provenance_records":
        if record["dataset_name"] not in DATASETS:
            raise DataQualityError("provenance_records: unknown dataset_name")
        if record["record_count"] <= 0:
            raise DataQualityError("provenance_records: record_count must be positive")
        if len(record["file_sha256"]) != 64:
            raise DataQualityError("provenance_records: invalid file_sha256")
