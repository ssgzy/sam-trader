from __future__ import annotations

import math
from dataclasses import dataclass, replace
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from typing import Any, Iterable, Sequence
from zoneinfo import ZoneInfo

import duckdb

from .config import Settings
from .snapshot import SnapshotManifest, utc_now

NY_TZ = ZoneInfo("America/New_York")
HKT_TZ = ZoneInfo("Asia/Hong_Kong")
WEEKEND_EXEMPT_EQUITY_DATASETS = frozenset(
    {
        ("yahoo_finance_public", "market_bars"),
        ("hkex_public", "market_bars"),
    }
)
EXCHANGE_BAR_CALENDARS: dict[tuple[str, str], tuple[ZoneInfo, int]] = {
    ("yahoo_finance_public", "market_bars"): (NY_TZ, 86_400),
    ("hkex_public", "market_bars"): (HKT_TZ, 86_400),
}
# Periodic-filing and event-driven datasets measure freshness by collector liveness
# (last_success_at / observed_at) rather than how many days ago the last 10-Q/8-K/HKEX
# announcement was published, while still surfacing true lastEventAt in provenance.
EVENT_DRIVEN_DATASETS = frozenset(
    {
        ("sec_edgar_public", "fundamentals"),
        ("sec_edgar_public", "news_events"),
        ("hkex_public", "news_events"),
    }
)


PUBLIC_DATASETS = (
    "instruments",
    "market_bars",
    "market_metrics",
    "fundamentals",
    "news_events",
    "historical_outcomes",
    "source_state",
)
REQUIRED_MARKET_METRICS = (
    "last_price",
    "price_change_pct_24h",
    "quote_volume_24h",
    "volatility_20d",
    "funding_rate",
    "open_interest",
    "market_cap",
)


class DatasetUnavailable(RuntimeError):
    def __init__(self, dataset: str):
        super().__init__(f"Dataset {dataset} is unavailable")
        self.dataset = dataset


@dataclass(frozen=True, slots=True)
class ResearchMetadata:
    snapshot_id: str
    manifest_version: int
    snapshot_created_at: datetime
    as_of: datetime
    generated_at: datetime
    stale: bool
    freshness_state: str
    freshness_age_seconds: int
    max_stale_seconds: int
    source_state: str
    provenance: tuple[dict[str, Any], ...]
    missing_sources: tuple[str, ...]
    row_counts: dict[str, int]
    schema_versions: dict[str, str]

    def with_missing(self, *values: str) -> "ResearchMetadata":
        combined = tuple(sorted(set(self.missing_sources).union(item for item in values if item)))
        state = "partial" if combined and self.source_state == "live" else self.source_state
        return replace(self, missing_sources=combined, source_state=state)


def _json_value(value: Any) -> Any:
    if isinstance(value, datetime):
        if value.tzinfo is None:
            value = value.replace(tzinfo=UTC)
        return value.astimezone(UTC).isoformat().replace("+00:00", "Z")
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, Decimal):
        return float(value)
    if isinstance(value, float) and not math.isfinite(value):
        return None
    return value


def _as_datetime(value: Any) -> datetime | None:
    if isinstance(value, str):
        try:
            value = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            return None
    if not isinstance(value, datetime):
        return None
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


def _tz_weekend_overlap_seconds(start: datetime, end: datetime, tz: ZoneInfo) -> int:
    """Return exact seconds within [start, end] that fall on Sat/Sun in the given exchange timezone."""
    if end <= start:
        return 0
    start_local = start.astimezone(tz)
    end_local = end.astimezone(tz)
    if (end_local.date() - start_local.date()).days > 3650:
        return 0
    overlap = 0.0
    cur = start_local.date()
    end_date = end_local.date()
    while cur <= end_date:
        if cur.weekday() >= 5:
            day_start = datetime(cur.year, cur.month, cur.day, 0, 0, tzinfo=tz)
            next_day = cur + timedelta(days=1)
            day_end = datetime(next_day.year, next_day.month, next_day.day, 0, 0, tzinfo=tz)
            seg_start = max(start_local, day_start)
            seg_end = min(end_local, day_end)
            if seg_end > seg_start:
                overlap += (seg_end - seg_start).total_seconds()
        cur += timedelta(days=1)
    return int(overlap)


def _ny_weekend_overlap_seconds(start: datetime, end: datetime) -> int:
    """Return exact seconds within [start, end] that fall on Sat/Sun in America/New_York."""
    return _tz_weekend_overlap_seconds(start, end, NY_TZ)


def _hkt_weekend_overlap_seconds(start: datetime, end: datetime) -> int:
    """Return exact seconds within [start, end] that fall on Sat/Sun in Asia/Hong_Kong."""
    return _tz_weekend_overlap_seconds(start, end, HKT_TZ)


class ResearchReadModel:
    """Fixed, parameterized SELECT queries over a single immutable snapshot."""

    def __init__(
        self,
        connection: duckdb.DuckDBPyConnection,
        manifest: SnapshotManifest,
        settings: Settings,
    ):
        self.connection = connection
        self.manifest = manifest
        self.settings = settings
        self.cutoff = min(manifest.created_at, utc_now())
        self._columns_by_table = self._inspect_schema()

    def _inspect_schema(self) -> dict[str, frozenset[str]]:
        rows = self.connection.execute(
            """
            SELECT table_name, column_name
            FROM information_schema.columns
            WHERE table_schema = 'main'
            ORDER BY table_name, ordinal_position
            """
        ).fetchall()
        result: dict[str, set[str]] = {}
        for table, column in rows:
            if isinstance(table, str) and isinstance(column, str):
                result.setdefault(table, set()).add(column)
        return {table: frozenset(columns) for table, columns in result.items()}

    @property
    def available_tables(self) -> tuple[str, ...]:
        return tuple(sorted(table for table in PUBLIC_DATASETS if table in self._columns_by_table))

    def has_table(self, table: str) -> bool:
        return table in self._columns_by_table

    def _require(self, table: str, *columns: str) -> None:
        present = self._columns_by_table.get(table)
        if present is None or any(column not in present for column in columns):
            raise DatasetUnavailable(table)

    def _fetch(self, sql: str, parameters: Sequence[Any] = ()) -> list[dict[str, Any]]:
        normalized = sql.lstrip().upper()
        if not (normalized.startswith("SELECT") or normalized.startswith("WITH")) or ";" in sql:
            raise RuntimeError("Only one fixed read query is allowed")
        cursor = self.connection.execute(sql, parameters)
        names = [item[0] for item in cursor.description]
        return [
            {name: _json_value(value) for name, value in zip(names, row, strict=True)}
            for row in cursor.fetchall()
        ]

    def _scalar(self, sql: str, parameters: Sequence[Any] = ()) -> Any:
        rows = self._fetch(sql, parameters)
        if not rows:
            return None
        return next(iter(rows[0].values()))

    def _source_rows(self) -> list[dict[str, Any]]:
        required = (
            "source",
            "dataset_name",
            "status",
            "observed_at",
            "available_at",
            "last_success_at",
            "last_event_time",
            "freshness_seconds",
            "error_count",
        )
        if self.has_table("source_state") and all(
            column in self._columns_by_table["source_state"] for column in required
        ):
            return self._fetch(
                """
                WITH ranked AS (
                    SELECT
                        source,
                        dataset_name,
                        status,
                        observed_at,
                        last_success_at,
                        last_event_time,
                        freshness_seconds,
                        error_count,
                        ROW_NUMBER() OVER (
                            PARTITION BY source, dataset_name
                            ORDER BY observed_at DESC NULLS LAST, available_at DESC
                        ) AS row_number
                    FROM source_state
                    WHERE available_at <= ? AND observed_at <= ?
                )
                SELECT
                    source,
                    dataset_name AS "dataset",
                    status,
                    observed_at AS "observedAt",
                    last_success_at AS "lastSuccessAt",
                    last_event_time AS "lastEventAt",
                    freshness_seconds AS "freshnessSeconds",
                    error_count AS "errorCount"
                FROM ranked
                WHERE row_number = 1
                ORDER BY source, dataset_name
                """,
                (self.cutoff, self.cutoff),
            )

        inferred: list[dict[str, Any]] = []
        for table in (item for item in PUBLIC_DATASETS if item != "source_state"):
            columns = self._columns_by_table.get(table, frozenset())
            if not {"source", "event_time", "available_at"}.issubset(columns):
                continue
            rows = self._fetch(
                f"""
                SELECT
                    source,
                    '{table}' AS "dataset",
                    'healthy' AS status,
                    MAX(available_at) AS "observedAt",
                    MAX(available_at) AS "lastSuccessAt",
                    MAX(event_time) AS "lastEventAt",
                    NULL AS "freshnessSeconds",
                    0 AS "errorCount"
                FROM {table}
                WHERE available_at <= ? AND event_time <= ?
                GROUP BY source
                ORDER BY source
                """,
                (self.cutoff, self.cutoff),
            )
            inferred.extend(rows)
        return inferred

    def metadata(self) -> ResearchMetadata:
        generated_at = utc_now()
        source_rows = self._source_rows()
        provenance: list[dict[str, Any]] = []
        latest_candidates: list[datetime] = []
        effective_ages: list[int] = []
        unhealthy: set[str] = set()
        observed_sources: set[str] = set()

        for row in source_rows:
            source = str(row.get("source") or "unknown")[:80]
            dataset = str(row.get("dataset") or "unknown")[:80]
            raw_status = str(row.get("status") or "error").lower()
            observed_sources.add(source)
            if raw_status == "healthy":
                public_state = "live"
            elif raw_status == "stale":
                public_state = "partial"
                unhealthy.add(f"{source}:{dataset}")
            else:
                public_state = "unavailable"
                unhealthy.add(f"{source}:{dataset}")

            last_event = _as_datetime(row.get("lastEventAt"))
            last_success = _as_datetime(row.get("lastSuccessAt"))
            observed = _as_datetime(row.get("observedAt"))
            obs_ref = last_success or observed
            if (source, dataset) in EVENT_DRIVEN_DATASETS:
                # Periodic filings (10-Q/10-K) and event-driven disclosures track collector liveness
                liveness_ref = obs_ref or last_event
                if liveness_ref is not None:
                    clamped_live = min(liveness_ref, self.cutoff)
                    latest_candidates.append(clamped_live)
                    effective_ages.append(max(0, int((generated_at - clamped_live).total_seconds())))
            else:
                candidate = last_event or last_success or observed
                if candidate is not None:
                    clamped = min(candidate, self.cutoff)
                    latest_candidates.append(clamped)
                    raw_age = max(0, int((generated_at - clamped).total_seconds()))
                    cal_spec = EXCHANGE_BAR_CALENDARS.get((source, dataset))
                    if cal_spec is not None:
                        exch_tz, holiday_allowance_s = cal_spec
                        wknd = _tz_weekend_overlap_seconds(clamped, generated_at, exch_tz)
                        eff_age = max(0, raw_age - wknd - holiday_allowance_s)
                        # Always enforce daily collector liveness strictly without allowance
                        if obs_ref is not None:
                            obs_age = max(0, int((generated_at - min(obs_ref, self.cutoff)).total_seconds()))
                            eff_age = max(eff_age, obs_age)
                        effective_ages.append(eff_age)
                    else:
                        effective_ages.append(raw_age)
            provenance.append(
                {
                    "source": source,
                    "dataset": dataset,
                    "state": public_state,
                    "observedAt": _json_value(observed),
                    "lastSuccessAt": _json_value(last_success),
                    "lastEventAt": _json_value(last_event),
                    "freshnessSeconds": row.get("freshnessSeconds"),
                    "errorCount": max(0, int(row.get("errorCount") or 0)),
                }
            )

        for source in self.settings.expected_sources:
            if source not in observed_sources:
                unhealthy.add(source)
        for dataset in PUBLIC_DATASETS:
            if dataset not in self._columns_by_table:
                unhealthy.add(f"dataset:{dataset}")

        # Research freshness is bounded by the oldest required observed dataset;
        # a fresh ticker or instrument record must not mask stale daily bars, while
        # US equity daily bars exclude non-trading NY weekend hours.
        as_of = min(latest_candidates, default=self.manifest.created_at)
        age_seconds = max(effective_ages) if effective_ages else max(0, int((generated_at - as_of).total_seconds()))
        explicit_stale = any(item.get("state") == "partial" for item in provenance)
        stale = explicit_stale or age_seconds > self.settings.max_stale_seconds
        freshness_state = "stale" if stale else "fresh"
        if not provenance:
            freshness_state = "unknown"

        source_state = "live"
        if unhealthy or stale or not provenance:
            source_state = "partial"
        return ResearchMetadata(
            snapshot_id=self.manifest.snapshot_id,
            manifest_version=self.manifest.manifest_version,
            snapshot_created_at=self.manifest.created_at,
            as_of=as_of,
            generated_at=generated_at,
            stale=stale,
            freshness_state=freshness_state,
            freshness_age_seconds=age_seconds,
            max_stale_seconds=self.settings.max_stale_seconds,
            source_state=source_state,
            provenance=tuple(provenance[:128]),
            missing_sources=tuple(sorted(unhealthy)),
            row_counts=dict(self.manifest.row_counts),
            schema_versions=dict(self.manifest.schema_versions),
        )

    def market_metric_coverage(self) -> dict[str, Any]:
        self._require("market_metrics", "metric_name", "available_at")
        rows = self._fetch(
            """
            SELECT DISTINCT metric_name AS "metricName"
            FROM market_metrics
            WHERE available_at <= ?
            ORDER BY metric_name
            """,
            (self.cutoff,),
        )
        observed = tuple(str(item["metricName"]) for item in rows)
        missing = tuple(item for item in REQUIRED_MARKET_METRICS if item not in observed)
        return {
            "state": "complete" if not missing else "partial",
            "observedMetrics": list(observed),
            "missingMetrics": list(missing),
        }

    def _instrument_cte(self) -> str:
        self._require(
            "instruments",
            "instrument_id",
            "symbol",
            "name",
            "asset_class",
            "exchange",
            "currency",
            "active",
            "effective_time",
            "available_at",
            "source",
            "ingested_at",
        )
        return """
            WITH ranked_instruments AS (
                SELECT
                    instrument_id,
                    symbol,
                    name,
                    asset_class,
                    exchange,
                    currency,
                    active,
                    effective_time,
                    available_at,
                    source,
                    ROW_NUMBER() OVER (
                        PARTITION BY instrument_id
                        ORDER BY effective_time DESC NULLS LAST,
                                 available_at DESC,
                                 ingested_at DESC
                    ) AS row_number
                FROM instruments
                WHERE available_at <= ? AND effective_time <= ?
            )
        """

    def resolve_instrument(self, identifier: str) -> dict[str, Any] | None:
        rows = self._fetch(
            self._instrument_cte()
            + """
            SELECT
                instrument_id AS "instrumentId",
                symbol,
                name,
                asset_class AS "assetClass",
                exchange,
                currency,
                active,
                effective_time AS "effectiveAt",
                source
            FROM ranked_instruments
            WHERE row_number = 1
              AND (UPPER(instrument_id) = UPPER(?) OR UPPER(symbol) = UPPER(?))
            ORDER BY CASE WHEN UPPER(instrument_id) = UPPER(?) THEN 0 ELSE 1 END, instrument_id
            LIMIT 1
            """,
            (self.cutoff, self.cutoff, identifier, identifier, identifier),
        )
        return rows[0] if rows else None

    def instruments(
        self,
        *,
        asset_class: str | None,
        exchange: str | None,
        active: bool | None,
        search: str | None,
        limit: int,
        offset: int,
    ) -> dict[str, Any]:
        clauses = ["row_number = 1"]
        parameters: list[Any] = [self.cutoff, self.cutoff]
        if asset_class is not None:
            clauses.append("LOWER(asset_class) = LOWER(?)")
            parameters.append(asset_class)
        if exchange is not None:
            clauses.append("LOWER(exchange) = LOWER(?)")
            parameters.append(exchange)
        if active is not None:
            clauses.append("active = ?")
            parameters.append(active)
        if search is not None:
            clauses.append("(symbol ILIKE ? ESCAPE '\\\\' OR name ILIKE ? ESCAPE '\\\\')")
            escaped = search.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
            parameters.extend((f"%{escaped}%", f"%{escaped}%"))
        where = " AND ".join(clauses)
        cte = self._instrument_cte()
        total = int(
            self._scalar(
                cte + f"SELECT COUNT(*) AS total FROM ranked_instruments WHERE {where}",
                parameters,
            )
            or 0
        )
        items = self._fetch(
            cte
            + f"""
            SELECT
                instrument_id AS "instrumentId",
                symbol,
                name,
                asset_class AS "assetClass",
                exchange,
                currency,
                active,
                effective_time AS "effectiveAt",
                source
            FROM ranked_instruments
            WHERE {where}
            ORDER BY asset_class, symbol
            LIMIT ? OFFSET ?
            """,
            (*parameters, limit, offset),
        )
        return {"items": items, "page": {"limit": limit, "offset": offset, "returned": len(items), "total": total}}

    def bars(
        self,
        *,
        symbol: str,
        interval: str,
        start: datetime | None,
        end: datetime | None,
        limit: int,
    ) -> dict[str, Any]:
        self._require(
            "market_bars",
            "fact_id",
            "symbol",
            "source",
            "interval",
            "open_time",
            "close_time",
            "currency",
            "open",
            "high",
            "low",
            "close",
            "volume",
            "available_at",
            "ingested_at",
        )
        clauses = [
            "UPPER(symbol) = UPPER(?)",
            "interval = ?",
            "available_at <= ?",
            "close_time <= ?",
        ]
        parameters: list[Any] = [symbol, interval, self.cutoff, self.cutoff]
        if start is not None:
            clauses.append("open_time >= ?")
            parameters.append(start)
        if end is not None:
            clauses.append("open_time <= ?")
            parameters.append(end)
        items = self._fetch(
            f"""
            WITH ranked AS (
                SELECT
                    fact_id AS "barId",
                    symbol,
                    interval,
                    open_time AS "openTime",
                    close_time AS "closeTime",
                    currency,
                    open,
                    high,
                    low,
                    close,
                    volume,
                    source,
                    ROW_NUMBER() OVER (
                        PARTITION BY source, symbol, interval, open_time
                        ORDER BY available_at DESC, ingested_at DESC, fact_id DESC
                    ) AS revision_rank
                FROM market_bars
                WHERE {' AND '.join(clauses)}
            ), limited AS (
                SELECT
                    "barId", symbol, interval, "openTime", "closeTime", currency,
                    open, high, low, close, volume, source
                FROM ranked
                WHERE revision_rank = 1
                ORDER BY "openTime" DESC
                LIMIT ?
            )
            SELECT
                "barId", symbol, interval, "openTime", "closeTime", currency,
                open, high, low, close, volume, source
            FROM limited
            ORDER BY "openTime", "barId"
            """,
            (*parameters, limit),
        )
        return {"instrumentId": symbol, "interval": interval, "items": items, "limit": limit}

    def metrics(
        self,
        *,
        symbol: str,
        metric_name: str | None,
        start: datetime | None,
        end: datetime | None,
        limit: int,
    ) -> dict[str, Any]:
        self._require(
            "market_metrics",
            "fact_id",
            "symbol",
            "source",
            "metric_time",
            "metric_name",
            "value",
            "unit",
            "available_at",
            "ingested_at",
        )
        clauses = [
            "UPPER(symbol) = UPPER(?)",
            "available_at <= ?",
            "metric_time <= ?",
        ]
        parameters: list[Any] = [symbol, self.cutoff, self.cutoff]
        if metric_name is not None:
            clauses.append("LOWER(metric_name) = LOWER(?)")
            parameters.append(metric_name)
        if start is not None:
            clauses.append("metric_time >= ?")
            parameters.append(start)
        if end is not None:
            clauses.append("metric_time <= ?")
            parameters.append(end)
        items = self._fetch(
            f"""
            WITH ranked AS (
                SELECT
                    fact_id AS "metricId",
                    symbol,
                    metric_time AS "metricTime",
                    metric_name AS "metricName",
                    value,
                    unit,
                    source,
                    ROW_NUMBER() OVER (
                        PARTITION BY source, symbol, metric_name, metric_time
                        ORDER BY available_at DESC, ingested_at DESC, fact_id DESC
                    ) AS revision_rank
                FROM market_metrics
                WHERE {' AND '.join(clauses)}
            )
            SELECT "metricId", symbol, "metricTime", "metricName", value, unit, source
            FROM ranked
            WHERE revision_rank = 1
            ORDER BY "metricTime" DESC, "metricName", "metricId"
            LIMIT ?
            """,
            (*parameters, limit),
        )
        return {"instrumentId": symbol, "items": items, "limit": limit}

    def fundamentals(
        self,
        *,
        symbol: str,
        metric_name: str | None,
        fiscal_year: int | None,
        limit: int,
    ) -> dict[str, Any]:
        self._require(
            "fundamentals",
            "fact_id",
            "symbol",
            "source",
            "period_start",
            "period_end",
            "filed_at",
            "fiscal_year",
            "fiscal_quarter",
            "metric_name",
            "value",
            "unit",
            "currency",
            "available_at",
            "ingested_at",
        )
        clauses = [
            "UPPER(symbol) = UPPER(?)",
            "available_at <= ?",
            "filed_at <= ?",
        ]
        parameters: list[Any] = [symbol, self.cutoff, self.cutoff]
        if metric_name is not None:
            clauses.append("LOWER(metric_name) = LOWER(?)")
            parameters.append(metric_name)
        if fiscal_year is not None:
            clauses.append("fiscal_year = ?")
            parameters.append(fiscal_year)
        items = self._fetch(
            f"""
            WITH ranked AS (
                SELECT
                    fact_id AS "fundamentalId",
                    symbol,
                    period_start AS "periodStart",
                    period_end AS "periodEnd",
                    filed_at AS "filedAt",
                    fiscal_year AS "fiscalYear",
                    fiscal_quarter AS "fiscalQuarter",
                    metric_name AS "metricName",
                    value,
                    unit,
                    currency,
                    source,
                    ROW_NUMBER() OVER (
                        PARTITION BY source, symbol, period_end, metric_name
                        ORDER BY available_at DESC, ingested_at DESC, fact_id DESC
                    ) AS revision_rank
                FROM fundamentals
                WHERE {' AND '.join(clauses)}
            )
            SELECT
                "fundamentalId", symbol, "periodStart", "periodEnd", "filedAt",
                "fiscalYear", "fiscalQuarter", "metricName", value, unit, currency, source
            FROM ranked
            WHERE revision_rank = 1
            ORDER BY "periodEnd" DESC NULLS LAST, "filedAt" DESC NULLS LAST,
                     "metricName", "fundamentalId"
            LIMIT ?
            """,
            (*parameters, limit),
        )
        return {"instrumentId": symbol, "items": items, "limit": limit}

    def fundamentals_list(
        self,
        *,
        symbol: str | None,
        metric_name: str | None,
        fiscal_year: int | None,
        limit: int,
        offset: int,
    ) -> dict[str, Any]:
        self._require(
            "fundamentals",
            "fact_id",
            "symbol",
            "source",
            "period_start",
            "period_end",
            "filed_at",
            "fiscal_year",
            "fiscal_quarter",
            "metric_name",
            "value",
            "unit",
            "currency",
            "available_at",
            "ingested_at",
        )
        clauses = ["available_at <= ?", "filed_at <= ?"]
        parameters: list[Any] = [self.cutoff, self.cutoff]
        if symbol is not None:
            clauses.append("UPPER(symbol) = UPPER(?)")
            parameters.append(symbol)
        if metric_name is not None:
            clauses.append("LOWER(metric_name) = LOWER(?)")
            parameters.append(metric_name)
        if fiscal_year is not None:
            clauses.append("fiscal_year = ?")
            parameters.append(fiscal_year)
        where = " AND ".join(clauses)
        ranked = f"""
            WITH ranked AS (
                SELECT
                    fact_id AS "fundamentalId",
                    symbol,
                    period_start AS "periodStart",
                    period_end AS "periodEnd",
                    filed_at AS "filedAt",
                    fiscal_year AS "fiscalYear",
                    fiscal_quarter AS "fiscalQuarter",
                    metric_name AS "metricName",
                    value,
                    unit,
                    currency,
                    source,
                    ROW_NUMBER() OVER (
                        PARTITION BY source, symbol, period_end, metric_name
                        ORDER BY available_at DESC, ingested_at DESC, fact_id DESC
                    ) AS revision_rank
                FROM fundamentals
                WHERE {where}
            )
        """
        total = int(
            self._scalar(
                ranked + "SELECT COUNT(*) AS total FROM ranked WHERE revision_rank = 1",
                parameters,
            )
            or 0
        )
        items = self._fetch(
            ranked
            + """
            SELECT
                "fundamentalId", symbol, "periodStart", "periodEnd", "filedAt",
                "fiscalYear", "fiscalQuarter", "metricName", value, unit, currency, source
            FROM ranked
            WHERE revision_rank = 1
            ORDER BY "periodEnd" DESC NULLS LAST, "filedAt" DESC NULLS LAST,
                     symbol, "metricName", "fundamentalId"
            LIMIT ? OFFSET ?
            """,
            (*parameters, limit, offset),
        )
        return {
            "items": items,
            "page": {"limit": limit, "offset": offset, "returned": len(items), "total": total},
        }

    def news_events(
        self,
        *,
        symbol: str | None,
        event_type: str | None,
        sentiment: str | None,
        published_after: datetime | None,
        published_before: datetime | None,
        limit: int,
        offset: int,
    ) -> dict[str, Any]:
        self._require(
            "news_events",
            "fact_id",
            "symbol",
            "source",
            "published_time",
            "title",
            "entity",
            "event_type",
            "sentiment",
            "importance",
            "confidence",
            "available_at",
            "ingested_at",
        )
        event_key = "news_id" if "news_id" in self._columns_by_table["news_events"] else "fact_id"
        clauses = ["available_at <= ?", "published_time <= ?"]
        parameters: list[Any] = [self.cutoff, self.cutoff]
        if symbol is not None:
            clauses.append("UPPER(symbol) = UPPER(?)")
            parameters.append(symbol)
        if event_type is not None:
            clauses.append("LOWER(event_type) = LOWER(?)")
            parameters.append(event_type)
        if sentiment is not None:
            clauses.append("LOWER(sentiment) = LOWER(?)")
            parameters.append(sentiment)
        if published_after is not None:
            clauses.append("published_time >= ?")
            parameters.append(published_after)
        if published_before is not None:
            clauses.append("published_time <= ?")
            parameters.append(published_before)
        where = " AND ".join(clauses)
        ranked = f"""
            WITH ranked AS (
                SELECT *, ROW_NUMBER() OVER (
                    PARTITION BY {event_key}
                    ORDER BY available_at DESC, ingested_at DESC, fact_id DESC
                ) AS revision_rank
                FROM news_events
                WHERE {where}
            )
        """
        total = int(self._scalar(ranked + "SELECT COUNT(*) AS total FROM ranked WHERE revision_rank = 1", parameters) or 0)
        items = self._fetch(
            ranked + f"""
            SELECT
                {event_key} AS "eventId",
                symbol,
                published_time AS "publishedAt",
                title,
                entity,
                event_type AS "eventType",
                sentiment,
                importance,
                confidence,
                source
            FROM ranked
            WHERE revision_rank = 1
            ORDER BY published_time DESC, "eventId"
            LIMIT ? OFFSET ?
            """,
            (*parameters, limit, offset),
        )
        return {"items": items, "page": {"limit": limit, "offset": offset, "returned": len(items), "total": total}}

    def news_event(self, event_id: str) -> dict[str, Any] | None:
        self._require(
            "news_events",
            "fact_id",
            "symbol",
            "source",
            "published_time",
            "title",
            "entity",
            "event_type",
            "sentiment",
            "importance",
            "confidence",
            "available_at",
            "ingested_at",
        )
        event_key = "news_id" if "news_id" in self._columns_by_table["news_events"] else "fact_id"
        rows = self._fetch(
            f"""
            WITH ranked AS (
                SELECT *, ROW_NUMBER() OVER (
                    PARTITION BY {event_key}
                    ORDER BY available_at DESC, ingested_at DESC, fact_id DESC
                ) AS revision_rank
                FROM news_events
                WHERE {event_key} = ? AND available_at <= ? AND published_time <= ?
            )
            SELECT
                {event_key} AS "eventId",
                symbol,
                published_time AS "publishedAt",
                title,
                entity,
                event_type AS "eventType",
                sentiment,
                importance,
                confidence,
                source
            FROM ranked
            WHERE revision_rank = 1
            LIMIT 1
            """,
            (event_id, self.cutoff, self.cutoff),
        )
        return rows[0] if rows else None

    def historical_cases(
        self,
        *,
        symbol: str | None,
        event_type: str | None,
        horizon_days: int | None,
        limit: int,
        offset: int,
    ) -> dict[str, Any]:
        self._require(
            "historical_outcomes",
            "fact_id",
            "symbol",
            "source",
            "origin_event_id",
            "anchor_time",
            "horizon_days",
            "outcome_time",
            "return_pct",
            "max_drawdown_pct",
            "available_at",
            "ingested_at",
        )
        case_key = "outcome_id" if "outcome_id" in self._columns_by_table["historical_outcomes"] else "fact_id"
        cte_parts = [
            f"""
            ranked_outcomes AS (
                SELECT *, ROW_NUMBER() OVER (
                    PARTITION BY {case_key}
                    ORDER BY available_at DESC, ingested_at DESC, fact_id DESC
                ) AS revision_rank
                FROM historical_outcomes
                WHERE available_at <= ? AND outcome_time <= ?
            )
            """
        ]
        cte_params: list[Any] = [self.cutoff, self.cutoff]
        clauses = ["h.revision_rank = 1"]
        where_params: list[Any] = []
        if symbol is not None:
            clauses.append("UPPER(h.symbol) = UPPER(?)")
            where_params.append(symbol)
        if horizon_days is not None:
            clauses.append("h.horizon_days = ?")
            where_params.append(horizon_days)

        join = ""
        event_type_select = 'NULL AS "eventType"'
        if "event_type" in self._columns_by_table["historical_outcomes"]:
            event_type_select = 'h.event_type AS "eventType"'
            if event_type is not None:
                clauses.append("LOWER(h.event_type) = LOWER(?)")
                where_params.append(event_type)
        elif self.has_table("news_events") and {
            "fact_id",
            "event_type",
            "available_at",
            "ingested_at",
        }.issubset(self._columns_by_table["news_events"]):
            news_key = "news_id" if "news_id" in self._columns_by_table["news_events"] else "fact_id"
            cte_parts.append(
                f"""
                ranked_news AS (
                    SELECT {news_key} AS join_event_id, event_type,
                           ROW_NUMBER() OVER (
                               PARTITION BY {news_key}
                               ORDER BY available_at DESC, ingested_at DESC, fact_id DESC
                           ) AS revision_rank
                    FROM news_events
                    WHERE available_at <= ?
                )
                """
            )
            cte_params.append(self.cutoff)
            join = " LEFT JOIN ranked_news n ON n.join_event_id = h.origin_event_id AND n.revision_rank = 1"
            event_type_select = 'n.event_type AS "eventType"'
            if event_type is not None:
                clauses.append("LOWER(n.event_type) = LOWER(?)")
                where_params.append(event_type)
        elif event_type is not None:
            raise DatasetUnavailable("news_events")

        cte_sql = "WITH " + ", ".join(cte_parts)
        where = " AND ".join(clauses)
        parameters = [*cte_params, *where_params]
        total = int(
            self._scalar(
                f"{cte_sql} SELECT COUNT(*) AS total FROM ranked_outcomes h{join} WHERE {where}",
                parameters,
            )
            or 0
        )
        items = self._fetch(
            f"""
            {cte_sql}
            SELECT
                h.{case_key} AS "caseId",
                h.origin_event_id AS "eventId",
                h.symbol,
                {event_type_select},
                h.anchor_time AS "anchorTime",
                h.horizon_days AS "horizonDays",
                h.outcome_time AS "outcomeTime",
                h.return_pct AS "returnPct",
                h.max_drawdown_pct AS "maxDrawdownPct",
                h.source
            FROM ranked_outcomes h
            {join}
            WHERE {where}
            ORDER BY h.anchor_time DESC, h.horizon_days, h.fact_id
            LIMIT ? OFFSET ?
            """,
            (*parameters, limit, offset),
        )
        return {"items": items, "page": {"limit": limit, "offset": offset, "returned": len(items), "total": total}}
