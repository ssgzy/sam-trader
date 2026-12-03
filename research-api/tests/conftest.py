from __future__ import annotations

import hashlib
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

import duckdb
import pytest
from fastapi.testclient import TestClient

from app.config import Settings
from app.main import create_app


def _timestamp(value: datetime) -> str:
    return value.astimezone(UTC).isoformat()


def build_snapshot(
    data_root: Path,
    *,
    source_status: str = "healthy",
    age: timedelta = timedelta(minutes=5),
) -> Path:
    snapshots = data_root / "snapshots"
    snapshots.mkdir(parents=True)
    database_path = snapshots / "research-001.duckdb"
    now = datetime.now(UTC).replace(microsecond=0)
    created_at = now - timedelta(minutes=1)
    event_time = now - age
    prior_time = event_time - timedelta(days=1)

    connection = duckdb.connect(str(database_path))
    connection.execute(
        """
        CREATE TABLE instruments (
            fact_id VARCHAR PRIMARY KEY,
            instrument_id VARCHAR NOT NULL,
            symbol VARCHAR NOT NULL,
            name VARCHAR NOT NULL,
            asset_class VARCHAR NOT NULL,
            exchange VARCHAR NOT NULL,
            currency VARCHAR NOT NULL,
            active BOOLEAN NOT NULL,
            effective_time TIMESTAMPTZ NOT NULL,
            event_time TIMESTAMPTZ NOT NULL,
            available_at TIMESTAMPTZ NOT NULL,
            source VARCHAR NOT NULL,
            source_record_id VARCHAR NOT NULL,
            ingested_at TIMESTAMPTZ NOT NULL,
            schema_version INTEGER NOT NULL,
            payload_sha256 VARCHAR NOT NULL
        );
        CREATE TABLE market_bars (
            fact_id VARCHAR PRIMARY KEY,
            symbol VARCHAR NOT NULL,
            source VARCHAR NOT NULL,
            source_record_id VARCHAR NOT NULL,
            event_time TIMESTAMPTZ NOT NULL,
            available_at TIMESTAMPTZ NOT NULL,
            ingested_at TIMESTAMPTZ NOT NULL,
            schema_version INTEGER NOT NULL,
            payload_sha256 VARCHAR NOT NULL,
            interval VARCHAR NOT NULL,
            open_time TIMESTAMPTZ NOT NULL,
            close_time TIMESTAMPTZ NOT NULL,
            currency VARCHAR NOT NULL,
            open DOUBLE NOT NULL,
            high DOUBLE NOT NULL,
            low DOUBLE NOT NULL,
            close DOUBLE NOT NULL,
            volume DOUBLE NOT NULL
        );
        CREATE TABLE market_metrics (
            fact_id VARCHAR PRIMARY KEY,
            symbol VARCHAR NOT NULL,
            source VARCHAR NOT NULL,
            source_record_id VARCHAR NOT NULL,
            event_time TIMESTAMPTZ NOT NULL,
            available_at TIMESTAMPTZ NOT NULL,
            ingested_at TIMESTAMPTZ NOT NULL,
            schema_version INTEGER NOT NULL,
            payload_sha256 VARCHAR NOT NULL,
            metric_time TIMESTAMPTZ NOT NULL,
            metric_name VARCHAR NOT NULL,
            value DOUBLE NOT NULL,
            unit VARCHAR NOT NULL
        );
        CREATE TABLE fundamentals (
            fact_id VARCHAR PRIMARY KEY,
            symbol VARCHAR NOT NULL,
            source VARCHAR NOT NULL,
            source_record_id VARCHAR NOT NULL,
            event_time TIMESTAMPTZ NOT NULL,
            available_at TIMESTAMPTZ NOT NULL,
            ingested_at TIMESTAMPTZ NOT NULL,
            schema_version INTEGER NOT NULL,
            payload_sha256 VARCHAR NOT NULL,
            period_start DATE,
            period_end DATE,
            filed_at TIMESTAMPTZ,
            fiscal_year INTEGER,
            fiscal_quarter INTEGER,
            metric_name VARCHAR NOT NULL,
            value DOUBLE NOT NULL,
            unit VARCHAR NOT NULL,
            currency VARCHAR
        );
        CREATE TABLE news_events (
            fact_id VARCHAR PRIMARY KEY,
            symbol VARCHAR NOT NULL,
            source VARCHAR NOT NULL,
            source_record_id VARCHAR NOT NULL,
            event_time TIMESTAMPTZ NOT NULL,
            available_at TIMESTAMPTZ NOT NULL,
            ingested_at TIMESTAMPTZ NOT NULL,
            schema_version INTEGER NOT NULL,
            payload_sha256 VARCHAR NOT NULL,
            published_time TIMESTAMPTZ NOT NULL,
            title VARCHAR NOT NULL,
            content VARCHAR NOT NULL,
            entity VARCHAR,
            event_type VARCHAR NOT NULL,
            sentiment VARCHAR NOT NULL,
            importance DOUBLE NOT NULL,
            confidence DOUBLE NOT NULL
        );
        CREATE TABLE historical_outcomes (
            fact_id VARCHAR PRIMARY KEY,
            symbol VARCHAR NOT NULL,
            source VARCHAR NOT NULL,
            source_record_id VARCHAR NOT NULL,
            event_time TIMESTAMPTZ NOT NULL,
            available_at TIMESTAMPTZ NOT NULL,
            ingested_at TIMESTAMPTZ NOT NULL,
            schema_version INTEGER NOT NULL,
            payload_sha256 VARCHAR NOT NULL,
            origin_event_id VARCHAR NOT NULL,
            anchor_time TIMESTAMPTZ NOT NULL,
            horizon_days INTEGER NOT NULL,
            outcome_time TIMESTAMPTZ NOT NULL,
            return_pct DOUBLE NOT NULL,
            max_drawdown_pct DOUBLE NOT NULL
        );
        CREATE TABLE source_state (
            fact_id VARCHAR PRIMARY KEY,
            source VARCHAR NOT NULL,
            dataset_name VARCHAR NOT NULL,
            status VARCHAR NOT NULL,
            observed_at TIMESTAMPTZ NOT NULL,
            event_time TIMESTAMPTZ NOT NULL,
            available_at TIMESTAMPTZ NOT NULL,
            last_success_at TIMESTAMPTZ,
            last_event_time TIMESTAMPTZ,
            freshness_seconds BIGINT,
            error_count INTEGER NOT NULL,
            message VARCHAR,
            source_record_id VARCHAR NOT NULL,
            ingested_at TIMESTAMPTZ NOT NULL,
            schema_version INTEGER NOT NULL,
            payload_sha256 VARCHAR NOT NULL
        )
        """
    )
    shared = (_timestamp(event_time), _timestamp(created_at), _timestamp(created_at))
    connection.executemany(
        """
        INSERT INTO instruments VALUES
        (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        [
            (
                "instrument-btc",
                "btc-usd",
                "BTC-USD",
                "Bitcoin",
                "crypto",
                "GLOBAL",
                "USD",
                True,
                *shared,
                "fixture",
                "raw-instrument-btc",
                _timestamp(created_at),
                1,
                "a" * 64,
            ),
            (
                "instrument-nvda",
                "nvda",
                "NVDA",
                "NVIDIA Corporation",
                "equity",
                "NASDAQ",
                "USD",
                True,
                *shared,
                "fixture",
                "raw-instrument-nvda",
                _timestamp(created_at),
                1,
                "b" * 64,
            ),
        ],
    )
    connection.executemany(
        "INSERT INTO market_bars VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        [
            (
                "bar-old",
                "BTC-USD",
                "fixture",
                "raw-bar-old",
                _timestamp(prior_time),
                _timestamp(created_at),
                _timestamp(created_at),
                1,
                "c" * 64,
                "1d",
                _timestamp(prior_time - timedelta(days=1)),
                _timestamp(prior_time),
                "USD",
                60000.0,
                62000.0,
                59000.0,
                61000.0,
                100.0,
            ),
            (
                "bar-new",
                "BTC-USD",
                "fixture",
                "raw-bar-new",
                _timestamp(event_time),
                _timestamp(created_at),
                _timestamp(created_at),
                1,
                "d" * 64,
                "1d",
                _timestamp(prior_time),
                _timestamp(event_time),
                "USD",
                61000.0,
                63000.0,
                60500.0,
                62500.0,
                120.0,
            ),
        ],
    )
    connection.execute(
        "INSERT INTO market_metrics VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            "metric-volatility",
            "BTC-USD",
            "fixture",
            "raw-metric",
            _timestamp(event_time),
            _timestamp(created_at),
            _timestamp(created_at),
            1,
            "e" * 64,
            _timestamp(event_time),
            "volatility_20d",
            0.42,
            "ratio",
        ),
    )
    connection.execute(
        "INSERT INTO fundamentals VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            "fundamental-revenue",
            "NVDA",
            "fixture",
            "raw-fundamental",
            _timestamp(event_time),
            _timestamp(created_at),
            _timestamp(created_at),
            1,
            "f" * 64,
            "2025-01-01",
            "2025-03-31",
            _timestamp(event_time),
            2025,
            1,
            "revenue",
            44_100_000_000.0,
            "currency",
            "USD",
        ),
    )
    connection.execute(
        "INSERT INTO news_events VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            "event-nvda-guidance",
            "NVDA",
            "fixture",
            "raw-news-document-123",
            _timestamp(event_time),
            _timestamp(created_at),
            _timestamp(created_at),
            1,
            "1" * 64,
            _timestamp(event_time),
            "NVIDIA raises revenue guidance",
            "This full raw article must never be returned by the API.",
            "NVIDIA",
            "guidance_increase",
            "positive",
            0.92,
            0.88,
        ),
    )
    connection.execute(
        "INSERT INTO historical_outcomes VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            "case-nvda-5d",
            "NVDA",
            "fixture",
            "raw-case",
            _timestamp(event_time - timedelta(days=5)),
            _timestamp(created_at),
            _timestamp(created_at),
            1,
            "2" * 64,
            "event-nvda-guidance",
            _timestamp(event_time - timedelta(days=10)),
            5,
            _timestamp(event_time - timedelta(days=5)),
            5.8,
            -3.2,
        ),
    )
    connection.execute(
        "INSERT INTO source_state VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            "state-fixture-market",
            "fixture",
            "market_bars",
            source_status,
            _timestamp(created_at),
            _timestamp(event_time),
            _timestamp(created_at),
            _timestamp(created_at),
            _timestamp(event_time),
            int(age.total_seconds()),
            0 if source_status == "healthy" else 1,
            None,
            "raw-state",
            _timestamp(created_at),
            1,
            "3" * 64,
        ),
    )
    connection.close()

    digest = hashlib.sha256(database_path.read_bytes()).hexdigest()
    pointer = {
        "manifest_version": 1,
        "schema_version": 1,
        "snapshot_id": "research-001",
        "created_at": _timestamp(created_at),
        "database_path": "snapshots/research-001.duckdb",
        "content_sha256": digest,
        "fact_watermark": {},
        "row_counts": {
            "instruments": 2,
            "market_bars": 2,
            "market_metrics": 1,
            "fundamentals": 1,
            "news_events": 1,
            "historical_outcomes": 1,
            "source_state": 1,
        },
        "schema_versions": {name: 1 for name in (
            "instruments",
            "market_bars",
            "market_metrics",
            "fundamentals",
            "news_events",
            "historical_outcomes",
            "source_state",
        )},
    }
    pointer_path = data_root / "CURRENT.json"
    pointer_path.write_text(json.dumps(pointer), encoding="utf-8")
    return pointer_path


@pytest.fixture
def data_root(tmp_path: Path) -> Path:
    build_snapshot(tmp_path)
    return tmp_path


@pytest.fixture
def client(data_root: Path) -> TestClient:
    settings = Settings(
        data_root=data_root,
        pointer_path=data_root / "CURRENT.json",
        max_stale_seconds=3_600,
        verify_sha256=True,
        expected_sources=("fixture",),
    )
    return TestClient(create_app(settings))
