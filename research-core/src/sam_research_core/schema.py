"""Versioned DuckDB/Parquet schema contract."""

from __future__ import annotations

from dataclasses import dataclass

from .taxonomy import DATASETS

SCHEMA_VERSION = 1
MANIFEST_VERSION = 1
NORMALIZATION_VERSION = "sam-normalizer/1"


@dataclass(frozen=True)
class Column:
    name: str
    sql_type: str
    nullable: bool = False


@dataclass(frozen=True)
class DatasetSchema:
    name: str
    columns: tuple[Column, ...]
    event_column: str
    partition_columns: tuple[str, ...] = ("symbol",)

    @property
    def column_names(self) -> tuple[str, ...]:
        return tuple(column.name for column in self.columns)

    def create_sql(self) -> str:
        declarations = []
        for column in self.columns:
            nullable = "" if column.nullable else " NOT NULL"
            declarations.append(f'"{column.name}" {column.sql_type}{nullable}')
        declarations.append('PRIMARY KEY ("fact_id")')
        return f'CREATE TABLE "{self.name}" ({", ".join(declarations)})'


_PROVENANCE_TAIL = (
    Column("source", "VARCHAR"),
    Column("source_record_id", "VARCHAR"),
    Column("ingested_at", "TIMESTAMPTZ"),
    Column("schema_version", "INTEGER"),
    Column("payload_sha256", "VARCHAR"),
)


SCHEMAS: dict[str, DatasetSchema] = {
    "instruments": DatasetSchema(
        "instruments",
        (
            Column("fact_id", "VARCHAR"),
            Column("instrument_id", "VARCHAR"),
            Column("symbol", "VARCHAR"),
            Column("name", "VARCHAR"),
            Column("asset_class", "VARCHAR"),
            Column("exchange", "VARCHAR"),
            Column("currency", "VARCHAR"),
            Column("active", "BOOLEAN"),
            Column("effective_time", "TIMESTAMPTZ"),
            Column("event_time", "TIMESTAMPTZ"),
            Column("available_at", "TIMESTAMPTZ"),
        )
        + _PROVENANCE_TAIL,
        event_column="effective_time",
    ),
    "market_bars": DatasetSchema(
        "market_bars",
        (
            Column("fact_id", "VARCHAR"),
            Column("symbol", "VARCHAR"),
            Column("asset_class", "VARCHAR"),
            Column("exchange", "VARCHAR"),
            Column("interval", "VARCHAR"),
            Column("open_time", "TIMESTAMPTZ"),
            Column("close_time", "TIMESTAMPTZ"),
            Column("event_time", "TIMESTAMPTZ"),
            Column("available_at", "TIMESTAMPTZ"),
            Column("currency", "VARCHAR"),
            Column("open", "DECIMAL(38, 10)"),
            Column("high", "DECIMAL(38, 10)"),
            Column("low", "DECIMAL(38, 10)"),
            Column("close", "DECIMAL(38, 10)"),
            Column("volume", "DECIMAL(38, 10)"),
        )
        + _PROVENANCE_TAIL,
        event_column="close_time",
    ),
    "market_metrics": DatasetSchema(
        "market_metrics",
        (
            Column("fact_id", "VARCHAR"),
            Column("symbol", "VARCHAR"),
            Column("asset_class", "VARCHAR"),
            Column("exchange", "VARCHAR"),
            Column("metric_time", "TIMESTAMPTZ"),
            Column("event_time", "TIMESTAMPTZ"),
            Column("available_at", "TIMESTAMPTZ"),
            Column("metric_name", "VARCHAR"),
            Column("value", "DECIMAL(38, 10)"),
            Column("unit", "VARCHAR"),
            Column("interval", "VARCHAR", nullable=True),
        )
        + _PROVENANCE_TAIL,
        event_column="metric_time",
    ),
    "fundamentals": DatasetSchema(
        "fundamentals",
        (
            Column("fact_id", "VARCHAR"),
            Column("symbol", "VARCHAR"),
            Column("asset_class", "VARCHAR"),
            Column("exchange", "VARCHAR"),
            Column("period_start", "DATE", nullable=True),
            Column("period_end", "DATE"),
            Column("filed_at", "TIMESTAMPTZ"),
            Column("event_time", "TIMESTAMPTZ"),
            Column("available_at", "TIMESTAMPTZ"),
            Column("fiscal_year", "INTEGER"),
            Column("fiscal_quarter", "INTEGER", nullable=True),
            Column("metric_name", "VARCHAR"),
            Column("value", "DECIMAL(38, 10)"),
            Column("unit", "VARCHAR"),
            Column("currency", "VARCHAR", nullable=True),
        )
        + _PROVENANCE_TAIL,
        event_column="filed_at",
    ),
    "news_events": DatasetSchema(
        "news_events",
        (
            Column("fact_id", "VARCHAR"),
            Column("news_id", "VARCHAR"),
            Column("symbol", "VARCHAR"),
            Column("entity", "VARCHAR"),
            Column("title", "VARCHAR"),
            Column("content", "VARCHAR"),
            Column("published_time", "TIMESTAMPTZ"),
            Column("event_time", "TIMESTAMPTZ"),
            Column("available_at", "TIMESTAMPTZ"),
            Column("event_type", "VARCHAR"),
            Column("sentiment", "VARCHAR"),
            Column("importance", "VARCHAR"),
            Column("confidence", "DOUBLE"),
            Column("language", "VARCHAR"),
            Column("canonical_url", "VARCHAR", nullable=True),
        )
        + _PROVENANCE_TAIL,
        event_column="published_time",
    ),
    "historical_outcomes": DatasetSchema(
        "historical_outcomes",
        (
            Column("fact_id", "VARCHAR"),
            Column("outcome_id", "VARCHAR"),
            Column("origin_event_id", "VARCHAR"),
            Column("symbol", "VARCHAR"),
            Column("event_type", "VARCHAR"),
            Column("anchor_time", "TIMESTAMPTZ"),
            Column("horizon_days", "INTEGER"),
            Column("outcome_time", "TIMESTAMPTZ"),
            Column("event_time", "TIMESTAMPTZ"),
            Column("available_at", "TIMESTAMPTZ"),
            Column("return_pct", "DOUBLE"),
            Column("max_drawdown_pct", "DOUBLE"),
        )
        + _PROVENANCE_TAIL,
        event_column="outcome_time",
    ),
    "source_state": DatasetSchema(
        "source_state",
        (
            Column("fact_id", "VARCHAR"),
            Column("dataset_name", "VARCHAR"),
            Column("status", "VARCHAR"),
            Column("observed_at", "TIMESTAMPTZ"),
            Column("event_time", "TIMESTAMPTZ"),
            Column("available_at", "TIMESTAMPTZ"),
            Column("last_success_at", "TIMESTAMPTZ", nullable=True),
            Column("last_event_time", "TIMESTAMPTZ", nullable=True),
            Column("freshness_seconds", "BIGINT", nullable=True),
            Column("error_count", "INTEGER"),
            Column("message", "VARCHAR", nullable=True),
        )
        + _PROVENANCE_TAIL,
        event_column="observed_at",
        partition_columns=("source", "dataset_name"),
    ),
    "provenance_records": DatasetSchema(
        "provenance_records",
        (
            Column("fact_id", "VARCHAR"),
            Column("batch_id", "VARCHAR"),
            Column("dataset_name", "VARCHAR"),
            Column("record_count", "BIGINT"),
            Column("min_event_time", "TIMESTAMPTZ", nullable=True),
            Column("max_event_time", "TIMESTAMPTZ", nullable=True),
            Column("file_path", "VARCHAR"),
            Column("file_sha256", "VARCHAR"),
            Column("normalization_version", "VARCHAR"),
            Column("event_time", "TIMESTAMPTZ"),
            Column("available_at", "TIMESTAMPTZ"),
        )
        + _PROVENANCE_TAIL,
        event_column="event_time",
        partition_columns=("dataset_name", "source"),
    ),
}

assert tuple(SCHEMAS) == DATASETS


QUALITY_RESULTS_SQL = """
CREATE TABLE quality_results (
    check_id VARCHAR NOT NULL PRIMARY KEY,
    check_name VARCHAR NOT NULL,
    dataset_name VARCHAR NOT NULL,
    status VARCHAR NOT NULL,
    severity VARCHAR NOT NULL,
    failed_rows BIGINT NOT NULL,
    details VARCHAR NOT NULL,
    checked_at TIMESTAMPTZ NOT NULL
)
"""

SNAPSHOT_METADATA_SQL = """
CREATE TABLE snapshot_metadata (
    snapshot_id VARCHAR NOT NULL PRIMARY KEY,
    created_at TIMESTAMPTZ NOT NULL,
    schema_version INTEGER NOT NULL,
    manifest_version INTEGER NOT NULL,
    fact_set_sha256 VARCHAR NOT NULL,
    total_fact_files BIGINT NOT NULL,
    total_fact_rows BIGINT NOT NULL
)
"""

AS_OF_GUARDS: dict[str, tuple[str, ...]] = {
    "instruments": ("available_at", "effective_time"),
    "market_bars": ("available_at", "close_time"),
    "market_metrics": ("available_at", "metric_time"),
    "fundamentals": ("available_at", "filed_at"),
    "news_events": ("available_at", "published_time"),
    "historical_outcomes": ("available_at", "outcome_time"),
    "source_state": ("available_at", "observed_at"),
    "provenance_records": ("available_at", "event_time"),
}

# Revision identities used inside point-in-time table macros. A corrected fact
# remains immutable in Parquet; the latest version visible at the requested
# cutoff supersedes the older revision in the read model response.
REVISION_KEYS: dict[str, tuple[str, ...]] = {
    "instruments": ("instrument_id",),
    "market_bars": ("source", "symbol", "interval", "open_time"),
    "market_metrics": ("source", "symbol", "metric_name", "metric_time"),
    "fundamentals": ("source", "symbol", "period_end", "metric_name"),
    "news_events": ("news_id",),
    "historical_outcomes": ("outcome_id",),
    "source_state": ("source", "dataset_name", "observed_at"),
    "provenance_records": ("fact_id",),
}
