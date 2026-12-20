from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path

import duckdb
import pytest

from sam_research_core.cli import main as cli_main
from sam_research_core.compaction import (
    COMPACTION_JOURNAL_NAME,
    CompactionPolicy,
    FactCompactor,
    recover_interrupted_compaction,
)
from sam_research_core.errors import DataQualityError, IntegrityError
from sam_research_core.fixtures import fixture_records
from sam_research_core.reader import ResearchStore
from sam_research_core.schema import SCHEMA_VERSION, SCHEMAS
from sam_research_core.storage import FactWriter, SnapshotMaterializer, StoragePolicy
from sam_research_core.util import DataLayout, atomic_write_json, sha256_file, writer_lock

UTC = timezone.utc


def _seed_multi_batch_store(root: Path, policy: StoragePolicy | None = None) -> dict:
    """Populate multiple append batches into shared partitions (including revisions)."""

    storage_policy = policy or StoragePolicy(min_free_bytes=1, retain_snapshots=2)
    writer = FactWriter(root, storage_policy)
    base = fixture_records()
    writer.append_many(base)

    # Second batch in the exact same YYYY-MM partitions (2025-01), including:
    # - a newer bar for BTC and NVDA in the same month partition
    # - a revision of an existing bar (same open_time, higher close & later available_at)
    # - a second instrument observation (revision) in the same partition
    # - a second market metric observation
    # - a second news event & outcome
    # - a second source_state observation
    t_ingested_2 = datetime(2025, 2, 1, 0, 0, tzinfo=UTC)
    open_day25 = datetime(2025, 1, 26, 0, 0, tzinfo=UTC)
    close_day25 = open_day25 + timedelta(hours=23)
    rev_open = datetime(2025, 1, 25, 0, 0, tzinfo=UTC)
    rev_close = rev_open + timedelta(hours=23)

    batch2 = {
        "instruments": [
            {
                "instrument_id": "instrument:BTC",
                "symbol": "BTC",
                "name": "Bitcoin (Revised)",
                "asset_class": "crypto",
                "exchange": "GLOBAL",
                "currency": "USD",
                "active": True,
                "effective_time": datetime(2025, 1, 15, 0, 0, tzinfo=UTC),
                "event_time": datetime(2025, 1, 15, 0, 0, tzinfo=UTC),
                "available_at": datetime(2025, 1, 15, 1, 0, tzinfo=UTC),
                "source": "fixture_reference",
                "source_record_id": "instrument-BTC-rev2",
                "ingested_at": t_ingested_2,
                "schema_version": SCHEMA_VERSION,
            }
        ],
        "market_bars": [
            {
                "symbol": "BTC",
                "asset_class": "crypto",
                "exchange": "GLOBAL",
                "interval": "1d",
                "open_time": open_day25,
                "close_time": close_day25,
                "event_time": close_day25,
                "available_at": close_day25 + timedelta(minutes=5),
                "currency": "USD",
                "open": Decimal("46100.0000"),
                "high": Decimal("46500.0000"),
                "low": Decimal("45900.0000"),
                "close": Decimal("46400.0000"),
                "volume": Decimal("1260000"),
                "source": "fixture_market",
                "source_record_id": "bar-BTC-25",
                "ingested_at": t_ingested_2,
                "schema_version": SCHEMA_VERSION,
            },
            # Explicit revision for 2025-01-25 BTC bar with later available_at
            {
                "symbol": "BTC",
                "asset_class": "crypto",
                "exchange": "GLOBAL",
                "interval": "1d",
                "open_time": rev_open,
                "close_time": rev_close,
                "event_time": rev_close,
                "available_at": rev_close + timedelta(hours=2),
                "currency": "USD",
                "open": Decimal("46000.0000"),
                "high": Decimal("46350.0000"),
                "low": Decimal("45800.0000"),
                "close": Decimal("46250.0000"),
                "volume": Decimal("1255000"),
                "source": "fixture_market",
                "source_record_id": "bar-BTC-24-rev2",
                "ingested_at": t_ingested_2,
                "schema_version": SCHEMA_VERSION,
            },
            {
                "symbol": "NVDA",
                "asset_class": "equity",
                "exchange": "NASDAQ",
                "interval": "1d",
                "open_time": open_day25,
                "close_time": close_day25,
                "event_time": close_day25,
                "available_at": close_day25 + timedelta(minutes=5),
                "currency": "USD",
                "open": Decimal("133.0000"),
                "high": Decimal("135.0000"),
                "low": Decimal("132.0000"),
                "close": Decimal("134.5000"),
                "volume": Decimal("1450000"),
                "source": "fixture_market",
                "source_record_id": "bar-NVDA-25",
                "ingested_at": t_ingested_2,
                "schema_version": SCHEMA_VERSION,
            },
        ],
        "market_metrics": [
            {
                "symbol": "BTC",
                "asset_class": "crypto",
                "exchange": "GLOBAL",
                "metric_time": datetime(2025, 1, 26, 23, 0, tzinfo=UTC),
                "event_time": datetime(2025, 1, 26, 23, 0, tzinfo=UTC),
                "available_at": datetime(2025, 1, 26, 23, 10, tzinfo=UTC),
                "metric_name": "volatility_20d",
                "value": Decimal("0.35"),
                "unit": "ratio",
                "interval": "20d",
                "source": "fixture_market",
                "source_record_id": "metric-BTC-vol-day26",
                "ingested_at": t_ingested_2,
                "schema_version": SCHEMA_VERSION,
            }
        ],
        "news_events": [
            {
                "news_id": "fixture-news-BTC-002",
                "symbol": "BTC",
                "entity": "Bitcoin",
                "title": "Second fixture BTC event",
                "content": "Offline test content for batch 2.",
                "published_time": datetime(2025, 1, 10, 12, 0, tzinfo=UTC),
                "event_time": datetime(2025, 1, 10, 12, 0, tzinfo=UTC),
                "available_at": datetime(2025, 1, 10, 12, 5, tzinfo=UTC),
                "event_type": "industry_news",
                "sentiment": "positive",
                "importance": "medium",
                "confidence": 0.85,
                "language": "en",
                "canonical_url": None,
                "source": "fixture_news",
                "source_record_id": "fixture-news-BTC-002",
                "ingested_at": t_ingested_2,
                "schema_version": SCHEMA_VERSION,
            }
        ],
        "source_state": [
            {
                "dataset_name": "market_bars",
                "status": "healthy",
                "observed_at": datetime(2025, 1, 31, 0, 0, tzinfo=UTC),
                "event_time": datetime(2025, 1, 31, 0, 0, tzinfo=UTC),
                "available_at": datetime(2025, 1, 31, 0, 0, tzinfo=UTC),
                "last_success_at": close_day25 + timedelta(minutes=5),
                "last_event_time": close_day25,
                "freshness_seconds": 3300,
                "error_count": 0,
                "message": "batch 2 healthy",
                "source": "fixture_market",
                "source_record_id": "state-fixture_market-market_bars-2",
                "ingested_at": t_ingested_2,
                "schema_version": SCHEMA_VERSION,
            }
        ],
    }
    writer.append_many(batch2)

    # Third batch for BTC market_bars so that partition has 3 files.
    open_day26 = datetime(2025, 1, 27, 0, 0, tzinfo=UTC)
    close_day26 = open_day26 + timedelta(hours=23)
    writer.append(
        "market_bars",
        [
            {
                "symbol": "BTC",
                "asset_class": "crypto",
                "exchange": "GLOBAL",
                "interval": "1d",
                "open_time": open_day26,
                "close_time": close_day26,
                "event_time": close_day26,
                "available_at": close_day26 + timedelta(minutes=5),
                "currency": "USD",
                "open": Decimal("46400.0000"),
                "high": Decimal("46900.0000"),
                "low": Decimal("46200.0000"),
                "close": Decimal("46750.0000"),
                "volume": Decimal("1300000"),
                "source": "fixture_market",
                "source_record_id": "bar-BTC-26",
                "ingested_at": datetime(2025, 2, 2, 0, 0, tzinfo=UTC),
                "schema_version": SCHEMA_VERSION,
            }
        ],
    )
    return SnapshotMaterializer(root, storage_policy).materialize()


def test_compaction_preserves_exact_rows_revisions_and_as_of_queries(tmp_path: Path) -> None:
    policy = StoragePolicy(min_free_bytes=1, retain_snapshots=2)
    before_manifest = _seed_multi_batch_store(tmp_path, policy)
    before_files = len(before_manifest["fact_files"])

    # Capture pre-compaction point-in-time query outputs across multiple cutoffs
    # (including before and after the revisions!).
    cutoffs = (
        "2025-01-05T00:00:00Z",
        "2025-01-15T00:30:00Z",
        "2025-01-25T23:10:00Z",
        "2025-01-26T02:00:00Z",
        "2025-02-05T00:00:00Z",
    )
    before_store = ResearchStore(tmp_path)
    before_queries = {
        (dataset, cutoff): before_store.query_as_of(dataset, cutoff, limit=10_000)
        for dataset in SCHEMAS
        for cutoff in cutoffs
    }

    compactor = FactCompactor(
        tmp_path,
        storage_policy=policy,
        compaction_policy=CompactionPolicy(min_fact_files=1200, min_partition_files=2),
    )

    # Below threshold without --force skips cleanly.
    skipped = compactor.compact(force=False)
    assert skipped.status == "skipped"
    assert skipped.reason == "below_threshold"
    assert skipped.files_before == before_files
    assert skipped.files_after == before_files
    assert skipped.files_removed == 0

    # Dry-run previews compaction without mutating disk or CURRENT.json.
    preview = compactor.compact(force=True, dry_run=True)
    assert preview.status == "dry_run"
    assert preview.partitions_compacted > 0
    assert preview.files_after < preview.files_before
    assert json.loads((tmp_path / "CURRENT.json").read_text())["snapshot_id"] == before_manifest["snapshot_id"]

    # Execute live compaction with force=True.
    summary = compactor.compact(force=True)
    assert summary.status == "compacted"
    assert summary.reason is None
    assert summary.partitions_compacted == preview.partitions_compacted
    assert summary.files_before == before_files
    assert summary.files_after == preview.files_after
    assert summary.files_removed == before_files - summary.files_after
    assert summary.superseded_files_deleted == summary.files_removed + summary.partitions_compacted
    assert summary.duplicate_rows_collapsed == 0
    assert summary.row_counts_before == before_manifest["row_counts"]
    assert summary.row_counts_after == before_manifest["row_counts"]
    assert summary.quality_summary == {"status": "pass", "checks": 30, "failed_checks": 0}
    assert summary.snapshot_id != before_manifest["snapshot_id"]

    # Verify disk parquet files match CURRENT.json 1:1 with exact SHA256 and no leftover temp files.
    after_manifest = json.loads((tmp_path / "CURRENT.json").read_text())
    assert after_manifest["snapshot_id"] == summary.snapshot_id
    disk_parquets = sorted(p.relative_to(tmp_path).as_posix() for p in (tmp_path / "facts").rglob("*.parquet"))
    manifest_paths = [item["path"] for item in after_manifest["fact_files"]]
    assert disk_parquets == sorted(manifest_paths)
    assert len(disk_parquets) == summary.files_after
    assert not list((tmp_path / "facts").rglob("*.tmp"))
    assert not (tmp_path / COMPACTION_JOURNAL_NAME).exists()

    for item in after_manifest["fact_files"]:
        file_path = tmp_path / item["path"]
        assert file_path.is_file()
        assert sha256_file(file_path) == item["sha256"]

    # Verify EVERY as_of query returns identical results before vs after compaction.
    after_store = ResearchStore(tmp_path)
    assert after_store.verify()["status"] == "ok"
    for dataset in SCHEMAS:
        for cutoff in cutoffs:
            assert after_store.query_as_of(dataset, cutoff, limit=10_000) == before_queries[(dataset, cutoff)]

    # Retained previous snapshot remains intact and readable on disk (retain_snapshots=2).
    old_db = tmp_path / before_manifest["database_path"]
    assert old_db.is_file()
    old_con = duckdb.connect(str(old_db), read_only=True)
    try:
        assert old_con.execute("SELECT count(*) FROM market_bars").fetchone()[0] == before_manifest["row_counts"]["market_bars"]
    finally:
        old_con.close()

    # Running compaction a second time is a fast no-op.
    second = compactor.compact(force=True)
    assert second.status == "noop"
    assert second.reason == "no_multi_file_partitions"
    assert second.partitions_compacted == 0
    assert second.files_removed == 0
    assert second.snapshot_id == summary.snapshot_id

    # Running SnapshotMaterializer immediately after compaction matches the exact same snapshot_id.
    rematerialized = SnapshotMaterializer(tmp_path, policy).materialize()
    assert rematerialized["snapshot_id"] == summary.snapshot_id
    assert rematerialized["fact_set_sha256"] == summary.fact_set_sha256

    # Subsequent FactWriter append deduplicates existing facts cleanly.
    dup_append = FactWriter(tmp_path, policy).append_many(fixture_records())
    assert dup_append.accepted_rows == 0
    assert dup_append.duplicate_rows == sum(len(rows) for rows in fixture_records().values())


def test_compaction_threshold_triggers_automatically_when_met(tmp_path: Path) -> None:
    policy = StoragePolicy(min_free_bytes=1, retain_snapshots=2)
    before = _seed_multi_batch_store(tmp_path, policy)
    total_files = len(before["fact_files"])

    compactor = FactCompactor(
        tmp_path,
        storage_policy=policy,
        compaction_policy=CompactionPolicy(min_fact_files=total_files, min_partition_files=2),
    )
    summary = compactor.compact(force=False)
    assert summary.status == "compacted"
    assert summary.files_after < total_files


def test_compaction_ignores_stale_temp_files_and_cleans_them_up(tmp_path: Path) -> None:
    policy = StoragePolicy(min_free_bytes=1, retain_snapshots=2)
    _seed_multi_batch_store(tmp_path, policy)

    sample_dir = next((tmp_path / "facts" / "market_bars").rglob("*.parquet")).parent
    stale_tmp = sample_dir / ".compact-stale123.parquet.tmp"
    stale_tmp.write_bytes(b"corrupt-partial-parquet")

    # Materializer ignores .tmp files cleanly.
    SnapshotMaterializer(tmp_path, policy).materialize()
    assert stale_tmp.exists()

    # Compactor removes stale .compact-*.parquet.tmp and succeeds.
    summary = FactCompactor(tmp_path, storage_policy=policy).compact(force=True)
    assert summary.status == "compacted"
    assert not stale_tmp.exists()
    assert ResearchStore(tmp_path).verify()["status"] == "ok"


def test_crash_recovery_rolls_back_before_current_switch(tmp_path: Path) -> None:
    policy = StoragePolicy(min_free_bytes=1, retain_snapshots=2)
    before_manifest = _seed_multi_batch_store(tmp_path, policy)

    sample_parquet = next((tmp_path / "facts" / "market_bars").rglob("*.parquet"))
    fake_new = sample_parquet.parent / f"part-{'a' * 64}.parquet"
    shutil.copy2(sample_parquet, fake_new)

    layout = DataLayout.from_path(tmp_path)
    atomic_write_json(
        tmp_path / COMPACTION_JOURNAL_NAME,
        {
            "snapshot_id": f"s-{'f' * 64}",
            "created_files": [fake_new.relative_to(tmp_path).as_posix()],
            "superseded_files": [sample_parquet.relative_to(tmp_path).as_posix()],
        },
    )

    with writer_lock(layout):
        recovered = recover_interrupted_compaction(layout)
    assert recovered is True
    assert not fake_new.exists()
    assert sample_parquet.exists()
    assert not (tmp_path / COMPACTION_JOURNAL_NAME).exists()
    assert ResearchStore(tmp_path).verify()["snapshot_id"] == before_manifest["snapshot_id"]


def test_crash_recovery_rolls_forward_after_current_switch(tmp_path: Path) -> None:
    policy = StoragePolicy(min_free_bytes=1, retain_snapshots=2)
    _seed_multi_batch_store(tmp_path, policy)
    summary = FactCompactor(tmp_path, storage_policy=policy).compact(force=True)

    # Simulate crash right after CURRENT.json switched to summary.snapshot_id
    # while one superseded file remained on disk alongside the journal.
    kept_file = next((tmp_path / "facts" / "market_bars").rglob("*.parquet"))
    leftover_superseded = kept_file.parent / f"part-{'b' * 64}.parquet"
    shutil.copy2(kept_file, leftover_superseded)

    layout = DataLayout.from_path(tmp_path)
    atomic_write_json(
        tmp_path / COMPACTION_JOURNAL_NAME,
        {
            "snapshot_id": summary.snapshot_id,
            "created_files": [kept_file.relative_to(tmp_path).as_posix()],
            "superseded_files": [leftover_superseded.relative_to(tmp_path).as_posix()],
        },
    )

    # Next SnapshotMaterializer call auto-recovers and rolls forward cleanly!
    rematerialized = SnapshotMaterializer(tmp_path, policy).materialize()
    assert rematerialized["snapshot_id"] == summary.snapshot_id
    assert not leftover_superseded.exists()
    assert kept_file.exists()
    assert not (tmp_path / COMPACTION_JOURNAL_NAME).exists()


def test_compaction_accounts_for_exact_duplicate_fact_id_and_rejects_conflict(tmp_path: Path) -> None:
    policy = StoragePolicy(min_free_bytes=1, retain_snapshots=2)
    FactWriter(tmp_path, policy).append_many(fixture_records())
    before = SnapshotMaterializer(tmp_path, policy).materialize()

    # Duplicate an existing Parquet file under a second filename in the same partition.
    orig = next((tmp_path / "facts" / "market_bars").rglob("*.parquet"))
    dup = orig.parent / f"part-{'c' * 64}.parquet"
    shutil.copy2(orig, dup)

    summary = FactCompactor(tmp_path, storage_policy=policy).compact(force=True)
    assert summary.status == "compacted"
    assert summary.duplicate_rows_collapsed > 0
    assert summary.row_counts_after == before["row_counts"]
    assert ResearchStore(tmp_path).verify()["status"] == "ok"

    # Now introduce a conflicting payload_sha256 for the same fact_id in a second file
    # and verify compaction fails closed without touching CURRENT.json.
    compacted_file = next((tmp_path / "facts" / "market_bars").rglob("*.parquet"))
    conflict_file = compacted_file.parent / f"part-{'d' * 64}.parquet"
    con = duckdb.connect(":memory:")
    try:
        con.execute(
            f"COPY (SELECT * REPLACE ('{'0' * 64}' AS payload_sha256) "
            f"FROM read_parquet('{compacted_file}', hive_partitioning = false) LIMIT 1) "
            f"TO '{conflict_file}' (FORMAT PARQUET, COMPRESSION ZSTD)"
        )
    finally:
        con.close()

    with pytest.raises(IntegrityError, match="conflicting duplicate fact_id"):
        FactCompactor(tmp_path, storage_policy=policy).compact(force=True)
    assert json.loads((tmp_path / "CURRENT.json").read_text())["snapshot_id"] == summary.snapshot_id
    assert not list((tmp_path / "facts").rglob("*.tmp"))


def test_compaction_fails_closed_when_disk_budget_insufficient(tmp_path: Path) -> None:
    policy = StoragePolicy(min_free_bytes=1, retain_snapshots=2)
    before = _seed_multi_batch_store(tmp_path, policy)
    before_paths = sorted(p.relative_to(tmp_path).as_posix() for p in (tmp_path / "facts").rglob("*.parquet"))

    impossible = StoragePolicy(min_free_bytes=10**18, retain_snapshots=2)
    with pytest.raises(DataQualityError, match="insufficient disk"):
        FactCompactor(tmp_path, storage_policy=impossible).compact(force=True)

    assert sorted(p.relative_to(tmp_path).as_posix() for p in (tmp_path / "facts").rglob("*.parquet")) == before_paths
    assert json.loads((tmp_path / "CURRENT.json").read_text())["snapshot_id"] == before["snapshot_id"]


def test_cli_compact_subcommand_end_to_end(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    policy = StoragePolicy(min_free_bytes=1, retain_snapshots=2)
    _seed_multi_batch_store(tmp_path, policy)

    rc = cli_main(
        [
            "compact",
            "--data-root",
            str(tmp_path),
            "--min-free-bytes",
            "1",
            "--min-fact-files",
            "1200",
        ]
    )
    assert rc == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["status"] == "skipped"

    rc = cli_main(
        [
            "compact",
            "--data-root",
            str(tmp_path),
            "--min-free-bytes",
            "1",
            "--force",
        ]
    )
    assert rc == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["status"] == "compacted"
    assert payload["files_after"] < payload["files_before"]

    rc = cli_main(
        [
            "compact",
            "--data-root",
            str(tmp_path),
            "--min-free-bytes",
            "1",
            "--force",
        ]
    )
    assert rc == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["status"] == "noop"


def test_compacted_store_passes_ops_verify_current_and_storage_guard(tmp_path: Path) -> None:
    ops_bin = Path(__file__).resolve().parents[2] / "research-ops" / "bin"
    if not (ops_bin / "verify-current.py").is_file():
        pytest.skip("research-ops/bin not present alongside research-core")

    for sub in ("staging/incoming", "receipts/incoming", "receipts/processed"):
        (tmp_path / sub).mkdir(parents=True, exist_ok=True)

    policy = StoragePolicy(min_free_bytes=1, retain_snapshots=2)
    _seed_multi_batch_store(tmp_path, policy)
    summary = FactCompactor(tmp_path, storage_policy=policy).compact(force=True)
    assert summary.status == "compacted"

    env = os.environ.copy()
    env.update(
        {
            "SAM_RESEARCH_ALLOW_TEST_ROOT": "1",
            "SAM_RESEARCH_MIN_FREE_BYTES": "1",
            "SAM_RESEARCH_KEEP_SNAPSHOTS": "2",
        }
    )
    verify = subprocess.run(
        [sys.executable, str(ops_bin / "verify-current.py"), "--data-root", str(tmp_path)],
        check=True,
        capture_output=True,
        text=True,
        env=env,
    )
    assert json.loads(verify.stdout)["snapshot_id"] == summary.snapshot_id

    guard = subprocess.run(
        [
            sys.executable,
            str(ops_bin / "storage-guard.py"),
            "--data-root",
            str(tmp_path),
            "--prune",
        ],
        check=True,
        capture_output=True,
        text=True,
        env=env,
    )
    guard_payload = json.loads(guard.stdout)
    assert guard_payload["sizes"]["facts"] > 0
    assert guard_payload["sizes"]["snapshots"] > 0
