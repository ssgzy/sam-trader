from __future__ import annotations

import json
import os
from datetime import timedelta
from pathlib import Path

import pytest

from sam_research_core.errors import DataQualityError, IntegrityError, ManifestError
from sam_research_core.fixtures import fixture_records
from sam_research_core.staging import StagingConsumer
from sam_research_core.storage import SnapshotMaterializer
from sam_research_core.util import canonical_json_bytes, sha256_bytes, utc_now

SOURCE = "binance_public_data_api"


def _roots(root: Path) -> tuple[Path, Path, Path]:
    staging = root / "staging" / "incoming"
    receipts = root / "receipts" / "incoming"
    processed = root / "receipts" / "processed"
    staging.mkdir(parents=True)
    receipts.mkdir(parents=True)
    return staging, receipts, processed


def _worker_envelopes(collected_at) -> list[dict]:
    fixture = fixture_records()
    symbol_map = {"BTC": "BTC/USDT", "ETH": "ETH/USDT"}
    envelopes: list[dict] = []

    for raw in fixture["instruments"][:2]:
        record = dict(raw)
        old_symbol = record["symbol"]
        record.update(
            {
                "instrument_id": f"crypto:{old_symbol}-USDT",
                "symbol": symbol_map[old_symbol],
                "name": f"{old_symbol}/USDT",
                "source": SOURCE,
                "source_record_id": f"instrument-{old_symbol}USDT",
                "ingested_at": collected_at,
            }
        )
        envelopes.append({"dataset": "instruments", "record": record})

    first_bar = {}
    for raw in fixture["market_bars"]:
        if raw["symbol"] in symbol_map and raw["symbol"] not in first_bar:
            first_bar[raw["symbol"]] = raw
    for old_symbol, raw in first_bar.items():
        record = dict(raw)
        record.update(
            {
                "symbol": symbol_map[old_symbol],
                "source": SOURCE,
                "source_record_id": f"kline-{old_symbol}USDT-2025-01-01",
                "ingested_at": collected_at,
            }
        )
        envelopes.append({"dataset": "market_bars", "record": record})

    metric_time = collected_at - timedelta(minutes=1)
    for old_symbol, normalized in symbol_map.items():
        for metric_name, value, unit in (
            ("last_price", "50000" if old_symbol == "BTC" else "3000", "USDT"),
            ("price_change_pct_24h", "-2.5", "percent"),
            ("quote_volume_24h", "120000000", "USDT"),
        ):
            record = {
                "symbol": normalized,
                "asset_class": "crypto",
                "exchange": "GLOBAL",
                "metric_time": metric_time,
                "event_time": metric_time,
                "available_at": metric_time,
                "metric_name": metric_name,
                "value": value,
                "unit": unit,
                "interval": "24h",
                "source": SOURCE,
                "source_record_id": f"ticker-{old_symbol}USDT-{metric_name}",
                "ingested_at": collected_at,
                "schema_version": 1,
            }
            envelopes.append({"dataset": "market_metrics", "record": record})

    for dataset in ("instruments", "market_bars", "market_metrics"):
        record = {
            "dataset_name": dataset,
            "status": "healthy",
            "observed_at": collected_at,
            "event_time": collected_at,
            "available_at": collected_at,
            "last_success_at": collected_at - timedelta(minutes=1),
            "last_event_time": collected_at - timedelta(minutes=1),
            "freshness_seconds": 60,
            "error_count": 0,
            "message": "official public-data fixture",
            "source": SOURCE,
            "source_record_id": f"state-{dataset}",
            "ingested_at": collected_at,
            "schema_version": 1,
        }
        envelopes.append({"dataset": "source_state", "record": record})

    return sorted(
        envelopes,
        key=lambda item: (
            item["dataset"],
            item["record"]["source"],
            item["record"]["source_record_id"],
        ),
    )


def _commit_batch(root: Path) -> tuple[Path, Path, dict]:
    staging, receipts, _ = _roots(root)
    collected = utc_now().replace(microsecond=123000)
    envelopes = _worker_envelopes(collected)
    batch_bytes = b"".join(canonical_json_bytes(item) + b"\n" for item in envelopes)
    digest = sha256_bytes(batch_bytes)
    batch_name = f"batch-{digest}.ndjson"
    receipt_name = f"receipt-{digest}.json"
    counts: dict[str, int] = {}
    for item in envelopes:
        counts[item["dataset"]] = counts.get(item["dataset"], 0) + 1
    responses = []
    for symbol in ("BTCUSDT", "ETHUSDT"):
        for endpoint in ("/api/v3/klines", "/api/v3/ticker/24hr"):
            raw_response = f"{symbol}:{endpoint}".encode()
            request_path = (
                f"{endpoint}?symbol={symbol}&interval=1d&limit=8"
                if endpoint == "/api/v3/klines"
                else f"{endpoint}?symbol={symbol}"
            )
            responses.append(
                {
                    "endpoint": endpoint,
                    "symbol": symbol,
                    "request_path": request_path,
                    "sha256": sha256_bytes(raw_response),
                    "bytes": len(raw_response),
                }
            )
    receipt = {
        "manifest_version": 1,
        "batch_id": f"binance-public-{digest}",
        "source": SOURCE,
        "provider": "Binance",
        "origin": "https://data-api.binance.vision",
        "normalization_contract": {"name": "sam-research-core", "schema_version": 1},
        "collected_at": collected.isoformat().replace("+00:00", "Z"),
        "coverage": {
            "symbols": ["BTCUSDT", "ETHUSDT"],
            "normalized_symbols": {"BTCUSDT": "BTC/USDT", "ETHUSDT": "ETH/USDT"},
            "kline_interval": "1d",
            "lookback_days": 7,
            "ticker_window": "24h-rolling",
        },
        "records": {"total": len(envelopes), "by_dataset": counts},
        "staging": {"file": batch_name, "sha256": digest, "bytes": len(batch_bytes)},
        "responses": responses,
        "provenance": {
            "authority": "official_binance_public_data_api",
            "authentication": "none",
            "trading_capability": "none",
        },
    }
    batch_path = staging / batch_name
    receipt_path = receipts / receipt_name
    batch_path.write_bytes(batch_bytes)
    receipt_path.write_bytes(canonical_json_bytes(receipt) + b"\n")
    return batch_path, receipt_path, receipt


def test_valid_receipt_batch_is_consumed_and_raw_files_are_preserved(tmp_path: Path) -> None:
    batch, receipt, payload = _commit_batch(tmp_path)
    result = StagingConsumer(tmp_path).consume()

    assert result.receipts_seen == 1
    assert result.receipts_processed == 1
    assert result.accepted_rows == payload["records"]["total"]
    assert batch.is_file() and receipt.is_file()
    sidecars = list((tmp_path / "receipts" / "processed").glob("processed-*.json"))
    assert len(sidecars) == 1
    assert list(tmp_path.rglob("*.parquet"))
    manifest = SnapshotMaterializer(tmp_path).materialize()
    assert manifest["quality_summary"]["status"] == "pass"
    assert manifest["row_counts"]["market_metrics"] == 6


def test_duplicate_consume_is_idempotent(tmp_path: Path) -> None:
    _commit_batch(tmp_path)
    first = StagingConsumer(tmp_path).consume()
    parquet_before = sorted(path.relative_to(tmp_path) for path in tmp_path.rglob("*.parquet"))
    second = StagingConsumer(tmp_path).consume()

    assert first.receipts_processed == 1
    assert second.receipts_processed == 0
    assert second.receipts_already_processed == 1
    assert second.accepted_rows == 0
    assert sorted(path.relative_to(tmp_path) for path in tmp_path.rglob("*.parquet")) == parquet_before


def test_unreceipted_canonical_batch_is_ignored(tmp_path: Path) -> None:
    batch, receipt, _ = _commit_batch(tmp_path)
    receipt.unlink()
    result = StagingConsumer(tmp_path).consume()

    assert batch.is_file()
    assert result.receipts_seen == 0
    assert result.accepted_rows == 0
    assert not list(tmp_path.rglob("*.parquet"))


def test_tampered_batch_bytes_fail_before_fact_write(tmp_path: Path) -> None:
    batch, _, _ = _commit_batch(tmp_path)
    with batch.open("ab") as handle:
        handle.write(b"tamper")
    with pytest.raises(IntegrityError, match="byte count"):
        StagingConsumer(tmp_path).consume()
    assert not list(tmp_path.rglob("*.parquet"))


def test_tampered_receipt_contract_fails_before_fact_write(tmp_path: Path) -> None:
    _, receipt, payload = _commit_batch(tmp_path)
    payload["unexpected"] = True
    receipt.write_bytes(canonical_json_bytes(payload) + b"\n")
    with pytest.raises(ManifestError, match="keys differ"):
        StagingConsumer(tmp_path).consume()
    assert not list(tmp_path.rglob("*.parquet"))


def test_receipt_path_escape_is_rejected(tmp_path: Path) -> None:
    _, receipt, payload = _commit_batch(tmp_path)
    payload["staging"]["file"] = "../outside.ndjson"
    receipt.write_bytes(canonical_json_bytes(payload) + b"\n")
    with pytest.raises(ManifestError, match="staging fields"):
        StagingConsumer(tmp_path).consume()
    assert not list(tmp_path.rglob("*.parquet"))


def test_staging_symlink_is_rejected_even_with_canonical_name(tmp_path: Path) -> None:
    batch, _, _ = _commit_batch(tmp_path)
    raw = batch.read_bytes()
    outside = tmp_path / "outside.ndjson"
    outside.write_bytes(raw)
    batch.unlink()
    os.symlink(outside, batch)
    with pytest.raises(IntegrityError, match="non-regular staging"):
        StagingConsumer(tmp_path).consume()
    assert not list(tmp_path.rglob("*.parquet"))


def test_unexpected_incoming_entry_fails_closed(tmp_path: Path) -> None:
    _commit_batch(tmp_path)
    (tmp_path / "receipts" / "incoming" / "notes.txt").write_text("unexpected")
    with pytest.raises(ManifestError, match="noncanonical receipt filename"):
        StagingConsumer(tmp_path).consume()
    assert not list(tmp_path.rglob("*.parquet"))


def test_materially_future_collection_time_fails_closed(tmp_path: Path) -> None:
    _, receipt, payload = _commit_batch(tmp_path)
    future = utc_now() + timedelta(hours=1)
    payload["collected_at"] = future.isoformat().replace("+00:00", "Z")
    receipt.write_bytes(canonical_json_bytes(payload) + b"\n")
    with pytest.raises(ManifestError, match="future"):
        StagingConsumer(tmp_path).consume()
    assert not list(tmp_path.rglob("*.parquet"))


def test_processed_directory_symlink_is_rejected(tmp_path: Path) -> None:
    _commit_batch(tmp_path)
    target = tmp_path / "outside-processed"
    target.mkdir()
    os.symlink(target, tmp_path / "receipts" / "processed")
    with pytest.raises(IntegrityError, match="processed"):
        StagingConsumer(tmp_path).consume()
    assert not list(tmp_path.rglob("*.parquet"))


def test_negative_last_price_is_rejected_but_signed_change_is_allowed(tmp_path: Path) -> None:
    _, receipt, payload = _commit_batch(tmp_path)
    batch_path = tmp_path / "staging" / "incoming" / payload["staging"]["file"]
    envelopes = [json.loads(line) for line in batch_path.read_text().splitlines()]
    target = next(
        item
        for item in envelopes
        if item["dataset"] == "market_metrics"
        and item["record"]["metric_name"] == "last_price"
    )
    target["record"]["value"] = "-1"
    envelopes.sort(
        key=lambda item: (
            item["dataset"], item["record"]["source"], item["record"]["source_record_id"]
        )
    )
    raw = b"".join(canonical_json_bytes(item) + b"\n" for item in envelopes)
    old_digest = payload["staging"]["sha256"]
    new_digest = sha256_bytes(raw)
    batch_path.unlink()
    receipt.unlink()
    new_batch = tmp_path / "staging" / "incoming" / f"batch-{new_digest}.ndjson"
    new_receipt = tmp_path / "receipts" / "incoming" / f"receipt-{new_digest}.json"
    new_batch.write_bytes(raw)
    payload["batch_id"] = f"binance-public-{new_digest}"
    payload["staging"] = {
        "file": f"batch-{new_digest}.ndjson",
        "sha256": new_digest,
        "bytes": len(raw),
    }
    new_receipt.write_bytes(canonical_json_bytes(payload) + b"\n")
    assert old_digest != new_digest
    with pytest.raises(DataQualityError, match="last_price"):
        StagingConsumer(tmp_path).consume()
    assert not list(tmp_path.rglob("*.parquet"))


def test_yahoo_equity_staging_accepts_valid_and_rejects_bad_origin(tmp_path: Path) -> None:
    (tmp_path / "staging" / "incoming").mkdir(parents=True)
    (tmp_path / "receipts" / "incoming").mkdir(parents=True)
    (tmp_path / "receipts" / "processed").mkdir(parents=True)
    collected = utc_now().replace(microsecond=0).isoformat().replace("+00:00", "Z")
    envelopes = [
        {
            "dataset": "instruments",
            "record": {
                "instrument_id": "equity:ANT",
                "symbol": "ANT",
                "name": "Anthropic, PBC",
                "asset_class": "equity",
                "exchange": "NasdaqGS",
                "currency": "USD",
                "active": True,
                "effective_time": collected,
                "event_time": collected,
                "available_at": collected,
                "source": "yahoo_finance_public",
                "source_record_id": "yahoo-instrument:ANT:2026-12-03",
                "ingested_at": collected,
                "schema_version": 1,
            },
        },
        {
            "dataset": "source_state",
            "record": {
                "source": "yahoo_finance_public",
                "dataset_name": "instruments",
                "status": "healthy",
                "observed_at": collected,
                "event_time": collected,
                "available_at": collected,
                "last_success_at": collected,
                "last_event_time": collected,
                "freshness_seconds": 0,
                "error_count": 0,
                "message": "ok",
                "source_record_id": "yahoo-state:instruments:2026-12-03",
                "ingested_at": collected,
                "schema_version": 1,
            },
        },
    ]
    envelopes.sort(key=lambda e: (e["dataset"], e["record"]["source"], e["record"]["source_record_id"]))
    raw = b"".join(canonical_json_bytes(e) + b"\n" for e in envelopes)
    digest = sha256_bytes(raw)
    (tmp_path / "staging" / "incoming" / f"batch-{digest}.ndjson").write_bytes(raw)
    receipt = {
        "manifest_version": 1,
        "batch_id": f"yahoo-public-{digest}",
        "source": "yahoo_finance_public",
        "provider": "Yahoo Finance",
        "origin": "https://query1.finance.yahoo.com",
        "normalization_contract": {"name": "sam-research-core", "schema_version": 1},
        "collected_at": collected,
        "coverage": {
            "symbols": ["ANT"],
            "normalized_symbols": {"ANT": "ANT"},
            "kline_interval": "1d",
            "lookback_days": 14,
            "ticker_window": "1d-close",
        },
        "records": {"total": 2, "by_dataset": {"instruments": 1, "source_state": 1}},
        "staging": {"file": f"batch-{digest}.ndjson", "sha256": digest, "bytes": len(raw)},
        "responses": [
            {
                "endpoint": "/v8/finance/chart/ANT",
                "symbol": "ANT",
                "request_path": "/v8/finance/chart/ANT?range=6mo&interval=1d",
                "sha256": "0" * 64,
                "bytes": 128,
            }
        ],
        "provenance": {
            "authority": "public_market_data",
            "authentication": "none",
            "trading_capability": "none",
        },
    }
    receipt_path = tmp_path / "receipts" / "incoming" / f"receipt-{digest}.json"
    receipt_path.write_bytes(canonical_json_bytes(receipt) + b"\n")

    summary = StagingConsumer(tmp_path).consume()
    assert summary.accepted_rows == 2

    # Tampered origin must fail closed
    receipt["origin"] = "https://evil.example"
    receipt_path.write_bytes(canonical_json_bytes(receipt) + b"\n")
    with pytest.raises(ManifestError, match="origin"):
        StagingConsumer(tmp_path).consume()


def test_event_study_local_staging_passes_all_duckdb_quality_gates(tmp_path: Path) -> None:
    (tmp_path / "staging" / "incoming").mkdir(parents=True)
    (tmp_path / "receipts" / "incoming").mkdir(parents=True)
    (tmp_path / "receipts" / "processed").mkdir(parents=True)
    collected_dt = utc_now().replace(microsecond=0)
    collected = collected_dt.isoformat().replace("+00:00", "Z")
    anchor_dt = collected_dt - timedelta(days=3)
    outcome_dt = collected_dt - timedelta(days=2)
    anchor_iso = anchor_dt.isoformat().replace("+00:00", "Z")
    outcome_iso = outcome_dt.isoformat().replace("+00:00", "Z")
    news_id = "es:crypto_opex:BTC:2026-12-06"
    envelopes = [
        {
            "dataset": "instruments",
            "record": {
                "instrument_id": "crypto:BTC-USDT",
                "symbol": "BTC/USDT",
                "name": "BTC/USDT",
                "asset_class": "crypto",
                "exchange": "Binance",
                "currency": "USDT",
                "active": True,
                "effective_time": "2026-01-01T00:00:00Z",
                "event_time": "2026-01-01T00:00:00Z",
                "available_at": collected,
                "source": "sam_event_study_local",
                "source_record_id": "es-inst:BTC/USDT",
                "ingested_at": collected,
                "schema_version": 1,
            },
        },
        {
            "dataset": "news_events",
            "record": {
                "news_id": news_id,
                "symbol": "BTC/USDT",
                "entity": "BTC",
                "title": "Deribit BTC/ETH weekly expiry",
                "content": "Event study normalized parent record",
                "published_time": anchor_iso,
                "event_time": anchor_iso,
                "available_at": anchor_iso,
                "event_type": "crypto_opex",
                "sentiment": "neutral",
                "importance": "high",
                "confidence": 0.9,
                "language": "en",
                "canonical_url": None,
                "source": "sam_event_study_local",
                "source_record_id": f"es-news:{news_id}",
                "ingested_at": collected,
                "schema_version": 1,
            },
        },
        {
            "dataset": "historical_outcomes",
            "record": {
                "outcome_id": f"{news_id}:1d",
                "origin_event_id": news_id,
                "symbol": "BTC/USDT",
                "event_type": "crypto_opex",
                "anchor_time": anchor_iso,
                "horizon_days": 1,
                "outcome_time": outcome_iso,
                "event_time": outcome_iso,
                "available_at": collected,
                "return_pct": 1.75,
                "max_drawdown_pct": -0.95,
                "source": "sam_event_study_local",
                "source_record_id": f"es-outcome:{news_id}:1d",
                "ingested_at": collected,
                "schema_version": 1,
            },
        },
        {
            "dataset": "source_state",
            "record": {
                "source": "sam_event_study_local",
                "dataset_name": "historical_outcomes",
                "status": "healthy",
                "observed_at": collected,
                "event_time": collected,
                "available_at": collected,
                "last_success_at": collected,
                "last_event_time": collected,
                "freshness_seconds": 0,
                "error_count": 0,
                "message": "1 event study outcome",
                "source_record_id": "es-state:historical_outcomes:2026-12-09",
                "ingested_at": collected,
                "schema_version": 1,
            },
        },
    ]
    envelopes.sort(key=lambda e: (e["dataset"], e["record"]["source"], e["record"]["source_record_id"]))
    raw = b"".join(canonical_json_bytes(e) + b"\n" for e in envelopes)
    digest = sha256_bytes(raw)
    (tmp_path / "staging" / "incoming" / f"batch-{digest}.ndjson").write_bytes(raw)
    receipt = {
        "manifest_version": 1,
        "batch_id": f"event-study-local-{digest}",
        "source": "sam_event_study_local",
        "provider": "Sam Trader Event Study",
        "origin": "local://sam-trader/market-intel/event-study",
        "normalization_contract": {"name": "sam-research-core", "schema_version": 1},
        "collected_at": collected,
        "coverage": {
            "symbols": ["BTC/USDT"],
            "normalized_symbols": {"BTC/USDT": "BTC/USDT"},
            "kline_interval": "1h+1d",
            "lookback_days": 180,
            "ticker_window": "event-study",
        },
        "records": {
            "total": 4,
            "by_dataset": {
                "instruments": 1,
                "news_events": 1,
                "historical_outcomes": 1,
                "source_state": 1,
            },
        },
        "staging": {"file": f"batch-{digest}.ndjson", "sha256": digest, "bytes": len(raw)},
        "responses": [
            {
                "endpoint": "/local/event_study",
                "symbol": "ALL",
                "request_path": "/local/event_study?source=event_study.sqlite",
                "sha256": digest,
                "bytes": len(raw),
            }
        ],
        "provenance": {
            "authority": "local_quantitative_event_study",
            "authentication": "none",
            "trading_capability": "none",
        },
    }
    (tmp_path / "receipts" / "incoming" / f"receipt-{digest}.json").write_bytes(
        canonical_json_bytes(receipt) + b"\n"
    )
    summary = StagingConsumer(tmp_path).consume()
    assert summary.accepted_rows == 4
    manifest = SnapshotMaterializer(tmp_path).materialize()
    assert manifest["quality_summary"]["status"] == "pass"
    assert manifest["row_counts"]["news_events"] == 1
    assert manifest["row_counts"]["historical_outcomes"] == 1

    # Day 2 re-ingestion with newer collected_at / ingested_at must deduplicate unchanged facts cleanly
    collected2 = (collected_dt + timedelta(seconds=60)).isoformat().replace("+00:00", "Z")
    envelopes2 = []
    for env in envelopes:
        rec2 = dict(env["record"])
        rec2["ingested_at"] = collected2
        if env["dataset"] == "source_state":
            rec2["observed_at"] = collected2
            rec2["event_time"] = collected2
            rec2["available_at"] = collected2
            rec2["last_success_at"] = collected2
            rec2["last_event_time"] = collected2
            rec2["source_record_id"] = "es-state:historical_outcomes:2026-12-10"
        envelopes2.append({"dataset": env["dataset"], "record": rec2})
    envelopes2.sort(key=lambda e: (e["dataset"], e["record"]["source"], e["record"]["source_record_id"]))
    raw2 = b"".join(canonical_json_bytes(e) + b"\n" for e in envelopes2)
    digest2 = sha256_bytes(raw2)
    (tmp_path / "staging" / "incoming" / f"batch-{digest2}.ndjson").write_bytes(raw2)
    receipt2 = dict(receipt)
    receipt2["batch_id"] = f"event-study-local-{digest2}"
    receipt2["collected_at"] = collected2
    receipt2["staging"] = {"file": f"batch-{digest2}.ndjson", "sha256": digest2, "bytes": len(raw2)}
    receipt2["responses"] = [
        {
            "endpoint": "/local/event_study",
            "symbol": "ALL",
            "request_path": "/local/event_study?source=event_study.sqlite&day=2",
            "sha256": digest2,
            "bytes": len(raw2),
        }
    ]
    (tmp_path / "receipts" / "incoming" / f"receipt-{digest2}.json").write_bytes(
        canonical_json_bytes(receipt2) + b"\n"
    )
    summary2 = StagingConsumer(tmp_path).consume()
    assert summary2.duplicate_rows == 3
    assert summary2.accepted_rows == 1
    manifest2 = SnapshotMaterializer(tmp_path).materialize()
    assert manifest2["quality_summary"]["status"] == "pass"
    assert manifest2["row_counts"]["news_events"] == 1
    assert manifest2["row_counts"]["historical_outcomes"] == 1


def test_sec_edgar_public_staging_fundamentals_filings_and_point_in_time(tmp_path: Path) -> None:
    from sam_research_core.reader import ResearchStore

    (tmp_path / "staging" / "incoming").mkdir(parents=True)
    (tmp_path / "receipts" / "incoming").mkdir(parents=True)
    (tmp_path / "receipts" / "processed").mkdir(parents=True)
    collected_dt = utc_now().replace(microsecond=0)
    collected = collected_dt.isoformat().replace("+00:00", "Z")
    filed_dt = collected_dt - timedelta(days=10)
    filed_iso = filed_dt.isoformat().replace("+00:00", "Z")
    period_end = (filed_dt - timedelta(days=30)).date().isoformat()
    period_start = (filed_dt - timedelta(days=120)).date().isoformat()

    envelopes = [
        {
            "dataset": "instruments",
            "record": {
                "instrument_id": "equity:NVDA",
                "symbol": "NVDA",
                "name": "NVIDIA Corp.",
                "asset_class": "equity",
                "exchange": "Nasdaq",
                "currency": "USD",
                "active": True,
                "effective_time": "2026-01-01T00:00:00Z",
                "event_time": "2026-01-01T00:00:00Z",
                "available_at": "2026-01-01T00:00:00Z",
                "source": "sec_edgar_public",
                "source_record_id": "sec-instrument:NVDA",
                "ingested_at": collected,
                "schema_version": 1,
            },
        },
        {
            "dataset": "fundamentals",
            "record": {
                "symbol": "NVDA",
                "asset_class": "equity",
                "exchange": "Nasdaq",
                "period_start": period_start,
                "period_end": period_end,
                "filed_at": filed_iso,
                "event_time": filed_iso,
                "available_at": filed_iso,
                "fiscal_year": filed_dt.year,
                "fiscal_quarter": 3,
                "metric_name": "revenue",
                "value": "35082000000.0000",
                "unit": "USD",
                "currency": "USD",
                "source": "sec_edgar_public",
                "source_record_id": f"sec-fund:NVDA:revenue:{period_end}:0001045810-26-000100",
                "ingested_at": collected,
                "schema_version": 1,
            },
        },
        {
            "dataset": "fundamentals",
            "record": {
                "symbol": "NVDA",
                "asset_class": "equity",
                "exchange": "Nasdaq",
                "period_start": period_start,
                "period_end": period_end,
                "filed_at": filed_iso,
                "event_time": filed_iso,
                "available_at": filed_iso,
                "fiscal_year": filed_dt.year,
                "fiscal_quarter": 3,
                "metric_name": "gross_margin",
                "value": "0.745000",
                "unit": "ratio",
                "currency": None,
                "source": "sec_edgar_public",
                "source_record_id": f"sec-fund:NVDA:gross_margin:{period_end}:0001045810-26-000100",
                "ingested_at": collected,
                "schema_version": 1,
            },
        },
        {
            "dataset": "news_events",
            "record": {
                "news_id": "sec:0001045810-26-000100",
                "symbol": "NVDA",
                "entity": "NVIDIA CORP",
                "title": "NVDA SEC Form 10-Q",
                "content": "SEC EDGAR Form 10-Q accession=0001045810-26-000100",
                "published_time": filed_iso,
                "event_time": filed_iso,
                "available_at": filed_iso,
                "event_type": "interim_report",
                "sentiment": "neutral",
                "importance": "high",
                "confidence": 0.95,
                "language": "en",
                "canonical_url": "https://www.sec.gov/Archives/edgar/data/1045810/000104581026000100/nvda-10q.htm",
                "source": "sec_edgar_public",
                "source_record_id": "sec-filing:NVDA:0001045810-26-000100",
                "ingested_at": collected,
                "schema_version": 1,
            },
        },
        {
            "dataset": "source_state",
            "record": {
                "source": "sec_edgar_public",
                "dataset_name": "fundamentals",
                "status": "healthy",
                "observed_at": collected,
                "event_time": collected,
                "available_at": collected,
                "last_success_at": collected,
                "last_event_time": filed_iso,
                "freshness_seconds": 864000,
                "error_count": 0,
                "message": "Collected 2 SEC fundamentals",
                "source_record_id": "sec-state:fundamentals:2026-12-15",
                "ingested_at": collected,
                "schema_version": 1,
            },
        },
    ]
    envelopes.sort(key=lambda e: (e["dataset"], e["record"]["source"], e["record"]["source_record_id"]))
    raw = b"".join(canonical_json_bytes(e) + b"\n" for e in envelopes)
    digest = sha256_bytes(raw)
    (tmp_path / "staging" / "incoming" / f"batch-{digest}.ndjson").write_bytes(raw)
    receipt = {
        "manifest_version": 1,
        "batch_id": f"sec-edgar-public-{digest}",
        "source": "sec_edgar_public",
        "provider": "SEC EDGAR",
        "origin": "https://data.sec.gov",
        "normalization_contract": {"name": "sam-research-core", "schema_version": 1},
        "collected_at": collected,
        "coverage": {
            "symbols": ["NVDA"],
            "normalized_symbols": {"NVDA": "NVDA"},
            "kline_interval": "filing",
            "lookback_days": 730,
            "ticker_window": "edgar-xbrl",
        },
        "records": {
            "total": 5,
            "by_dataset": {"instruments": 1, "fundamentals": 2, "news_events": 1, "source_state": 1},
        },
        "staging": {"file": f"batch-{digest}.ndjson", "sha256": digest, "bytes": len(raw)},
        "responses": [
            {
                "endpoint": "/submissions/CIK0001045810.json",
                "symbol": "NVDA",
                "request_path": "/submissions/CIK0001045810.json",
                "sha256": "a" * 64,
                "bytes": 2048,
            },
            {
                "endpoint": "/api/xbrl/companyfacts/CIK0001045810.json",
                "symbol": "NVDA",
                "request_path": "/api/xbrl/companyfacts/CIK0001045810.json",
                "sha256": "b" * 64,
                "bytes": 8192,
            },
        ],
        "provenance": {
            "authority": "official_sec_edgar_public_api",
            "authentication": "none",
            "trading_capability": "none",
        },
    }
    receipt_path = tmp_path / "receipts" / "incoming" / f"receipt-{digest}.json"
    receipt_path.write_bytes(canonical_json_bytes(receipt) + b"\n")

    summary = StagingConsumer(tmp_path).consume()
    assert summary.accepted_rows == 5
    manifest = SnapshotMaterializer(tmp_path).materialize()
    assert manifest["quality_summary"]["status"] == "pass"
    assert manifest["row_counts"]["fundamentals"] == 2
    assert manifest["row_counts"]["news_events"] == 1

    # Point-in-time query: invisible 1 second before filed_at, visible at filed_at
    store = ResearchStore(tmp_path)
    before = (filed_dt - timedelta(seconds=1)).isoformat().replace("+00:00", "Z")
    assert store.query_as_of("fundamentals", before, symbol="NVDA") == []
    assert len(store.query_as_of("fundamentals", filed_iso, symbol="NVDA")) == 2

    # Tampered SEC origin must fail closed
    receipt["origin"] = "https://evil.example"
    receipt_path.write_bytes(canonical_json_bytes(receipt) + b"\n")
    with pytest.raises(ManifestError, match="origin"):
        StagingConsumer(tmp_path).consume()


def test_hkex_public_and_news_public_staging_pass_quality_gates(tmp_path: Path) -> None:
    (tmp_path / "staging" / "incoming").mkdir(parents=True)
    (tmp_path / "receipts" / "incoming").mkdir(parents=True)
    (tmp_path / "receipts" / "processed").mkdir(parents=True)
    collected_dt = utc_now().replace(microsecond=0)
    collected = collected_dt.isoformat().replace("+00:00", "Z")
    bar_close_dt = (collected_dt - timedelta(hours=4)).replace(minute=0, second=0)
    bar_open_dt = bar_close_dt - timedelta(hours=6, minutes=30)
    bar_open = bar_open_dt.isoformat().replace("+00:00", "Z")
    bar_close = bar_close_dt.isoformat().replace("+00:00", "Z")

    hk_envelopes = [
        {
            "dataset": "instruments",
            "record": {
                "instrument_id": "equity:0700.HK",
                "symbol": "0700.HK",
                "name": "Tencent Holdings",
                "asset_class": "equity",
                "exchange": "HKEX",
                "currency": "HKD",
                "active": True,
                "effective_time": "2026-01-01T00:00:00Z",
                "event_time": "2026-01-01T00:00:00Z",
                "available_at": "2026-01-01T00:00:00Z",
                "source": "hkex_public",
                "source_record_id": "hkex-instrument:0700.HK",
                "ingested_at": collected,
                "schema_version": 1,
            },
        },
        {
            "dataset": "market_bars",
            "record": {
                "symbol": "0700.HK",
                "asset_class": "equity",
                "exchange": "HKEX",
                "interval": "1d",
                "open_time": bar_open,
                "close_time": bar_close,
                "event_time": bar_close,
                "available_at": bar_close,
                "currency": "HKD",
                "open": "350.0000",
                "high": "355.0000",
                "low": "344.0000",
                "close": "345.4000",
                "volume": "15000000.00",
                "source": "hkex_public",
                "source_record_id": "hkex-bar-1d:0700.HK:2026-12-15",
                "ingested_at": collected,
                "schema_version": 1,
            },
        },
        {
            "dataset": "news_events",
            "record": {
                "news_id": "hkex:abc123",
                "symbol": "0700.HK",
                "entity": "Tencent Holdings",
                "title": "Tencent announces share repurchase update",
                "content": "HKEX buyback announcement",
                "published_time": bar_close,
                "event_time": bar_close,
                "available_at": bar_close,
                "event_type": "buyback",
                "sentiment": "positive",
                "importance": "high",
                "confidence": 0.85,
                "language": "en",
                "canonical_url": "https://hk.finance.yahoo.com/news/tencent-buyback",
                "source": "hkex_public",
                "source_record_id": "hkex-ann:0700.HK:abc123",
                "ingested_at": collected,
                "schema_version": 1,
            },
        },
        {
            "dataset": "source_state",
            "record": {
                "source": "hkex_public",
                "dataset_name": "market_bars",
                "status": "healthy",
                "observed_at": collected,
                "event_time": collected,
                "available_at": collected,
                "last_success_at": collected,
                "last_event_time": bar_close,
                "freshness_seconds": 14400,
                "error_count": 0,
                "message": "Collected 1 HKEX bar",
                "source_record_id": "hkex-state:market_bars:2026-12-15",
                "ingested_at": collected,
                "schema_version": 1,
            },
        },
    ]
    hk_envelopes.sort(key=lambda e: (e["dataset"], e["record"]["source"], e["record"]["source_record_id"]))
    hk_raw = b"".join(canonical_json_bytes(e) + b"\n" for e in hk_envelopes)
    hk_digest = sha256_bytes(hk_raw)
    (tmp_path / "staging" / "incoming" / f"batch-{hk_digest}.ndjson").write_bytes(hk_raw)
    hk_receipt = {
        "manifest_version": 1,
        "batch_id": f"hkex-public-{hk_digest}",
        "source": "hkex_public",
        "provider": "HKEX via Yahoo Finance",
        "origin": "https://query1.finance.yahoo.com",
        "normalization_contract": {"name": "sam-research-core", "schema_version": 1},
        "collected_at": collected,
        "coverage": {
            "symbols": ["0700.HK"],
            "normalized_symbols": {"0700.HK": "0700.HK"},
            "kline_interval": "1d",
            "lookback_days": 14,
            "ticker_window": "1d-close",
        },
        "records": {
            "total": 4,
            "by_dataset": {"instruments": 1, "market_bars": 1, "news_events": 1, "source_state": 1},
        },
        "staging": {"file": f"batch-{hk_digest}.ndjson", "sha256": hk_digest, "bytes": len(hk_raw)},
        "responses": [
            {
                "endpoint": "/v8/finance/chart/0700.HK",
                "symbol": "0700.HK",
                "request_path": "/v8/finance/chart/0700.HK?range=6mo&interval=1d",
                "sha256": "c" * 64,
                "bytes": 1024,
            },
            {
                "endpoint": "/rss/2.0/headline",
                "symbol": "0700.HK",
                "request_path": "/rss/2.0/headline?s=0700.HK&region=HK&lang=en-US",
                "sha256": "d" * 64,
                "bytes": 512,
            },
        ],
        "provenance": {
            "authority": "public_hkex_market_data",
            "authentication": "none",
            "trading_capability": "none",
        },
    }
    (tmp_path / "receipts" / "incoming" / f"receipt-{hk_digest}.json").write_bytes(
        canonical_json_bytes(hk_receipt) + b"\n"
    )

    news_envelopes = [
        {
            "dataset": "instruments",
            "record": {
                "instrument_id": "crypto:BTC-USDT",
                "symbol": "BTC/USDT",
                "name": "BTC/USDT",
                "asset_class": "crypto",
                "exchange": "Binance",
                "currency": "USDT",
                "active": True,
                "effective_time": "2026-01-01T00:00:00Z",
                "event_time": "2026-01-01T00:00:00Z",
                "available_at": "2026-01-01T00:00:00Z",
                "source": "news_public",
                "source_record_id": "news-inst:BTC/USDT",
                "ingested_at": collected,
                "schema_version": 1,
            },
        },
        {
            "dataset": "news_events",
            "record": {
                "news_id": "np:deadbeef1234",
                "symbol": "BTC/USDT",
                "entity": "Cointelegraph",
                "title": "Bitcoin ETF inflows accelerate",
                "content": "Public RSS summary",
                "published_time": bar_close,
                "event_time": bar_close,
                "available_at": collected,
                "event_type": "industry_news",
                "sentiment": "positive",
                "importance": "medium",
                "confidence": 0.75,
                "language": "en",
                "canonical_url": "https://cointelegraph.com/news/btc-etf",
                "source": "news_public",
                "source_record_id": "news-public:deadbeef1234",
                "ingested_at": collected,
                "schema_version": 1,
            },
        },
        {
            "dataset": "source_state",
            "record": {
                "source": "news_public",
                "dataset_name": "news_events",
                "status": "healthy",
                "observed_at": collected,
                "event_time": collected,
                "available_at": collected,
                "last_success_at": collected,
                "last_event_time": bar_close,
                "freshness_seconds": 14400,
                "error_count": 0,
                "message": "Archived 1 public news item",
                "source_record_id": "news-public-state:news_events:2026-12-15",
                "ingested_at": collected,
                "schema_version": 1,
            },
        },
    ]
    news_envelopes.sort(key=lambda e: (e["dataset"], e["record"]["source"], e["record"]["source_record_id"]))
    news_raw = b"".join(canonical_json_bytes(e) + b"\n" for e in news_envelopes)
    news_digest = sha256_bytes(news_raw)
    (tmp_path / "staging" / "incoming" / f"batch-{news_digest}.ndjson").write_bytes(news_raw)
    news_receipt = {
        "manifest_version": 1,
        "batch_id": f"news-public-{news_digest}",
        "source": "news_public",
        "provider": "Sam Trader Public News",
        "origin": "local://sam-trader/market-intel/intel-hot",
        "normalization_contract": {"name": "sam-research-core", "schema_version": 1},
        "collected_at": collected,
        "coverage": {
            "symbols": ["BTC/USDT"],
            "normalized_symbols": {"BTC/USDT": "BTC/USDT"},
            "kline_interval": "rss",
            "lookback_days": 60,
            "ticker_window": "public-news",
        },
        "records": {
            "total": 3,
            "by_dataset": {"instruments": 1, "news_events": 1, "source_state": 1},
        },
        "staging": {"file": f"batch-{news_digest}.ndjson", "sha256": news_digest, "bytes": len(news_raw)},
        "responses": [
            {
                "endpoint": "/local/intel_hot",
                "symbol": "ALL",
                "request_path": "/local/intel_hot?items=1&lookback_days=60",
                "sha256": news_digest,
                "bytes": len(news_raw),
            }
        ],
        "provenance": {
            "authority": "public_rss_news_archive",
            "authentication": "none",
            "trading_capability": "none",
        },
    }
    (tmp_path / "receipts" / "incoming" / f"receipt-{news_digest}.json").write_bytes(
        canonical_json_bytes(news_receipt) + b"\n"
    )

    summary = StagingConsumer(tmp_path).consume()
    assert summary.receipts_processed == 2
    assert summary.accepted_rows == 7
    manifest = SnapshotMaterializer(tmp_path).materialize()
    assert manifest["quality_summary"]["status"] == "pass"
    assert manifest["row_counts"]["market_bars"] == 1
    assert manifest["row_counts"]["news_events"] == 2
