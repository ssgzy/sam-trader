from __future__ import annotations

import json
from pathlib import Path

import duckdb
import pytest

from sam_research_core.errors import DataQualityError
from sam_research_core.fixtures import fixture_records
from sam_research_core.reader import ResearchStore
from sam_research_core.schema import SCHEMAS
from sam_research_core.storage import FactWriter, SnapshotMaterializer, StoragePolicy


def test_empty_snapshot_bootstrap_is_complete_and_idempotent(tmp_path: Path) -> None:
    first = SnapshotMaterializer(tmp_path).bootstrap()
    second = SnapshotMaterializer(tmp_path).bootstrap()

    assert first["snapshot_id"] == second["snapshot_id"]
    assert first["row_counts"] == {name: 0 for name in SCHEMAS}
    assert first["quality_summary"]["status"] == "pass"
    assert json.loads((tmp_path / "CURRENT.json").read_text())["snapshot_id"] == first["snapshot_id"]
    assert not list((tmp_path / "snapshots").glob(".building-*"))
    assert ResearchStore(tmp_path).verify()["status"] == "ok"


def test_fixture_ingestion_is_deterministic_and_materializes_all_domains(tmp_path: Path) -> None:
    writer = FactWriter(tmp_path)
    first = writer.append_many(fixture_records())
    paths_after_first = sorted(path.relative_to(tmp_path) for path in tmp_path.rglob("*.parquet"))
    second = writer.append_many(fixture_records())

    assert first.accepted_rows > 0
    assert first.provenance_rows > 0
    assert second.accepted_rows == 0
    assert second.duplicate_rows == first.accepted_rows
    assert sorted(path.relative_to(tmp_path) for path in tmp_path.rglob("*.parquet")) == paths_after_first

    manifest = SnapshotMaterializer(tmp_path).materialize()
    assert manifest["row_counts"]["market_bars"] == 125
    assert manifest["row_counts"]["market_metrics"] == 20
    assert manifest["row_counts"]["fundamentals"] == 21
    assert manifest["row_counts"]["news_events"] == 5
    assert manifest["row_counts"]["historical_outcomes"] == 15
    assert manifest["row_counts"]["source_state"] == 6

    store = ResearchStore(tmp_path)
    rows = store.query_as_of("instruments", "2025-02-01T00:00:00Z")
    assert {row["symbol"] for row in rows} == {"BTC", "ETH", "NVDA", "0700.HK", "9988.HK"}


def test_as_of_queries_prevent_news_and_outcome_future_leakage(tmp_path: Path) -> None:
    FactWriter(tmp_path).append_many(fixture_records())
    SnapshotMaterializer(tmp_path).materialize()
    store = ResearchStore(tmp_path)

    assert store.query_as_of(
        "news_events", "2025-01-04T12:09:59Z", symbol="NVDA"
    ) == []
    assert len(
        store.query_as_of("news_events", "2025-01-04T12:10:00Z", symbol="NVDA")
    ) == 1
    assert store.query_as_of(
        "historical_outcomes", "2025-01-05T22:59:59Z", symbol="NVDA"
    ) == []
    one_day = store.query_as_of(
        "historical_outcomes", "2025-01-05T23:05:00Z", symbol="NVDA"
    )
    assert [row["horizon_days"] for row in one_day] == [1]

    connection = store.connect()
    try:
        assert connection.execute(
            "SELECT count(*) FROM historical_outcomes_as_of('2025-01-05 23:04:59+00')"
        ).fetchone()[0] == 0
    finally:
        connection.close()


def test_invalid_ohlc_fails_before_any_fact_is_written(tmp_path: Path) -> None:
    bad = fixture_records()["market_bars"][0]
    bad["high"] = "0"
    with pytest.raises(DataQualityError, match="OHLC envelope"):
        FactWriter(tmp_path).append("market_bars", [bad])
    assert not list(tmp_path.rglob("*.parquet"))


def test_fact_limit_preflight_leaves_no_partial_immutable_files(tmp_path: Path) -> None:
    policy = StoragePolicy(max_fact_files=1)
    with pytest.raises(DataQualityError, match="preflight"):
        FactWriter(tmp_path, policy).append("instruments", fixture_records()["instruments"])
    assert not list(tmp_path.rglob("*.parquet"))


def test_current_manifest_database_digest_is_enforced(tmp_path: Path) -> None:
    manifest = SnapshotMaterializer(tmp_path).bootstrap()
    database = tmp_path / manifest["database_path"]
    database.chmod(0o644)
    with database.open("ab") as handle:
        handle.write(b"tampered")
    with pytest.raises(Exception, match="digest mismatch"):
        ResearchStore(tmp_path)


def test_snapshot_contains_read_only_as_of_macros(tmp_path: Path) -> None:
    manifest = SnapshotMaterializer(tmp_path).bootstrap()
    connection = duckdb.connect(str(tmp_path / manifest["database_path"]), read_only=True)
    try:
        assert connection.execute(
            "SELECT count(*) FROM market_bars_as_of('2025-01-01T00:00:00Z')"
        ).fetchone()[0] == 0
    finally:
        connection.close()
