from __future__ import annotations

import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.config import Settings
from app.main import SAFETY, create_app
from conftest import build_snapshot


CONTRACT_KEYS = {
    "schemaVersion",
    "sourceState",
    "asOf",
    "generatedAt",
    "stale",
    "freshness",
    "provenance",
    "missingSources",
    "actionable",
    "safety",
    "data",
}
FORBIDDEN_PUBLIC_KEYS = {
    "content",
    "source_record_id",
    "sourceRecordId",
    "payload_sha256",
    "payloadSha256",
    "database_path",
    "databasePath",
    "fact_watermark",
    "factWatermark",
}


def assert_contract(payload: dict, state: str = "live") -> None:
    assert CONTRACT_KEYS <= payload.keys()
    assert payload["schemaVersion"] == "research.v1"
    assert payload["sourceState"] == state
    assert payload["actionable"] is False
    assert payload["safety"] == dict(SAFETY)
    assert payload["safety"] == {
        "dryRun": True,
        "liveTrading": False,
        "autoExecution": False,
        "humanApprovalRequired": True,
        "orderEndpointsExposed": False,
    }


def assert_no_raw_fields(value) -> None:
    if isinstance(value, dict):
        assert not FORBIDDEN_PUBLIC_KEYS.intersection(value)
        for child in value.values():
            assert_no_raw_fields(child)
    elif isinstance(value, list):
        for child in value:
            assert_no_raw_fields(child)


def test_status_contract_and_snapshot_summary(client: TestClient) -> None:
    response = client.get("/api/research/status")
    assert response.status_code == 200
    payload = response.json()
    assert_contract(payload)
    assert payload["stale"] is False
    assert payload["missingSources"] == []
    assert payload["data"]["service"] == "ready"
    assert payload["data"]["snapshotId"] == "research-001"
    assert payload["data"]["rowCounts"]["instruments"] == 2
    assert payload["data"]["coverage"]["state"] == "partial"
    assert "funding_rate" in payload["data"]["coverage"]["marketMetrics"]["missingMetrics"]
    assert set(payload["data"]["availableDatasets"]) == {
        "instruments",
        "market_bars",
        "market_metrics",
        "fundamentals",
        "news_events",
        "historical_outcomes",
        "source_state",
    }


def test_instruments_list_detail_and_unknown(client: TestClient) -> None:
    response = client.get("/api/research/instruments", params={"assetClass": "equity"})
    assert response.status_code == 200
    payload = response.json()
    assert_contract(payload)
    assert payload["data"]["page"]["total"] == 1
    assert payload["data"]["items"][0]["instrumentId"] == "nvda"

    detail = client.get("/api/research/instruments/BTC-USD")
    assert detail.status_code == 200
    assert detail.json()["data"]["instrumentId"] == "btc-usd"

    missing = client.get("/api/research/instruments/UNKNOWN")
    assert missing.status_code == 404
    assert_contract(missing.json())
    assert missing.json()["error"]["code"] == "instrument_not_found"


def test_bars_metrics_and_fundamentals(client: TestClient) -> None:
    bars = client.get("/api/research/instruments/btc-usd/bars", params={"interval": "1d"})
    assert bars.status_code == 200
    bars_payload = bars.json()
    assert_contract(bars_payload)
    assert [item["barId"] for item in bars_payload["data"]["items"]] == ["bar-old", "bar-new"]
    assert bars_payload["data"]["items"][1]["close"] == 62500.0

    metrics = client.get(
        "/api/research/instruments/BTC-USD/metrics",
        params={"metricName": "volatility_20d"},
    )
    assert metrics.status_code == 200
    assert metrics.json()["data"]["items"][0]["value"] == 0.42

    fundamentals = client.get(
        "/api/research/instruments/NVDA/fundamentals",
        params={"fiscalYear": 2025},
    )
    assert fundamentals.status_code == 200
    item = fundamentals.json()["data"]["items"][0]
    assert item["metricName"] == "revenue"
    assert item["currency"] == "USD"


def test_news_detail_never_exposes_raw_document(client: TestClient) -> None:
    listing = client.get("/api/research/news-events", params={"instrument": "NVDA"})
    assert listing.status_code == 200
    assert listing.json()["data"]["page"]["total"] == 1
    detail = client.get("/api/research/news-events/event-nvda-guidance")
    assert detail.status_code == 200
    payload = detail.json()
    assert payload["data"]["title"] == "NVIDIA raises revenue guidance"
    assert "full raw article" not in json.dumps(payload)
    assert_no_raw_fields(payload)

    missing = client.get("/api/research/news-events/event-does-not-exist")
    assert missing.status_code == 404
    assert missing.json()["error"]["code"] == "event_not_found"


def test_historical_cases_and_provenance(client: TestClient) -> None:
    cases = client.get(
        "/api/research/historical-cases",
        params={"instrument": "NVDA", "eventType": "guidance_increase", "horizonDays": 5},
    )
    assert cases.status_code == 200
    payload = cases.json()
    assert_contract(payload)
    assert payload["data"]["items"] == [
        {
            "caseId": "case-nvda-5d",
            "eventId": "event-nvda-guidance",
            "symbol": "NVDA",
            "eventType": "guidance_increase",
            "anchorTime": payload["data"]["items"][0]["anchorTime"],
            "horizonDays": 5,
            "outcomeTime": payload["data"]["items"][0]["outcomeTime"],
            "returnPct": 5.8,
            "maxDrawdownPct": -3.2,
            "source": "fixture",
        }
    ]

    provenance = client.get("/api/research/provenance", params={"source": "fixture"})
    assert provenance.status_code == 200
    provenance_payload = provenance.json()
    assert_contract(provenance_payload)
    assert provenance_payload["data"]["items"][0]["state"] == "live"
    assert_no_raw_fields(provenance_payload)


@pytest.mark.parametrize(
    ("path", "params"),
    [
        ("/api/research/instruments", {"limit": 201}),
        ("/api/research/instruments/BTC-USD/bars", {"limit": 1001}),
        ("/api/research/news-events", {"limit": 201}),
        ("/api/research/historical-cases", {"horizonDays": 0}),
        (
            "/api/research/instruments/BTC-USD/bars",
            {"start": "2026-01-02T00:00:00Z", "end": "2026-01-01T00:00:00Z"},
        ),
        ("/api/research/instruments/BTC-USD/bars", {"start": "2026-01-01T00:00:00"}),
    ],
)
def test_invalid_requests_are_422(client: TestClient, path: str, params: dict) -> None:
    response = client.get(path, params=params)
    assert response.status_code == 422
    payload = response.json()
    assert_contract(payload)
    assert payload["error"]["code"] == "invalid_request"


def test_service_has_no_mutating_routes(client: TestClient) -> None:
    post = client.post("/api/research/status", json={})
    assert post.status_code == 405
    assert_contract(post.json())
    assert post.headers["allow"] == "GET"

    route_methods = set()
    for route in client.app.routes:
        if getattr(route, "path", "").startswith("/api/research/"):
            route_methods.update(getattr(route, "methods", set()))
    assert route_methods <= {"GET", "HEAD"}


def test_no_snapshot_is_503_but_liveness_stays_up(tmp_path: Path) -> None:
    settings = Settings(data_root=tmp_path, pointer_path=tmp_path / "CURRENT.json")
    client = TestClient(create_app(settings))
    response = client.get("/api/research/status")
    assert response.status_code == 503
    payload = response.json()
    assert_contract(payload, state="unavailable")
    assert payload["asOf"] is None
    assert payload["error"]["code"] == "snapshot_unavailable"
    health = client.get("/healthz")
    assert health.status_code == 200
    assert health.json()["dataReady"] is False


def test_stale_source_is_partial_and_non_actionable(tmp_path: Path) -> None:
    build_snapshot(tmp_path, source_status="stale")
    settings = Settings(
        data_root=tmp_path,
        pointer_path=tmp_path / "CURRENT.json",
        max_stale_seconds=3_600,
        verify_sha256=True,
        expected_sources=("fixture",),
    )
    response = TestClient(create_app(settings)).get("/api/research/status")
    assert response.status_code == 200
    payload = response.json()
    assert_contract(payload, state="partial")
    assert payload["stale"] is True
    assert payload["freshness"]["state"] == "stale"
    assert payload["missingSources"] == ["fixture:market_bars"]


def test_checksum_mismatch_is_503(data_root: Path) -> None:
    pointer_path = data_root / "CURRENT.json"
    pointer = json.loads(pointer_path.read_text(encoding="utf-8"))
    pointer["content_sha256"] = "0" * 64
    pointer_path.write_text(json.dumps(pointer), encoding="utf-8")
    settings = Settings(data_root=data_root, pointer_path=pointer_path, verify_sha256=True)
    response = TestClient(create_app(settings)).get("/api/research/status")
    assert response.status_code == 503
    assert response.json()["sourceState"] == "unavailable"


def test_pointer_cannot_escape_data_root(data_root: Path) -> None:
    pointer_path = data_root / "CURRENT.json"
    pointer = json.loads(pointer_path.read_text(encoding="utf-8"))
    pointer["database_path"] = "../outside.duckdb"
    pointer_path.write_text(json.dumps(pointer), encoding="utf-8")
    settings = Settings(data_root=data_root, pointer_path=pointer_path, verify_sha256=False)
    response = TestClient(create_app(settings)).get("/api/research/status")
    assert response.status_code == 503
    assert response.json()["error"]["code"] == "snapshot_unavailable"


def test_unsupported_schema_version_is_503(data_root: Path) -> None:
    pointer_path = data_root / "CURRENT.json"
    pointer = json.loads(pointer_path.read_text(encoding="utf-8"))
    pointer["schema_version"] = 2
    pointer_path.write_text(json.dumps(pointer), encoding="utf-8")
    settings = Settings(data_root=data_root, pointer_path=pointer_path, verify_sha256=False)
    response = TestClient(create_app(settings)).get("/api/research/status")
    assert response.status_code == 503
    assert response.json()["error"]["code"] == "snapshot_unavailable"


def test_security_headers_and_docs_disabled(client: TestClient) -> None:
    response = client.get("/api/research/status")
    assert response.headers["cache-control"] == "no-store"
    assert response.headers["x-content-type-options"] == "nosniff"
    assert response.headers["x-frame-options"] == "DENY"
    assert client.get("/openapi.json").status_code == 404
    assert client.get("/docs").status_code == 404


def test_historical_cases_deduplicates_revisions_by_outcome_id(tmp_path: Path) -> None:
    import hashlib
    from datetime import UTC, datetime, timedelta
    import duckdb

    build_snapshot(tmp_path)
    db_path = tmp_path / "snapshots" / "research-001.duckdb"
    now = datetime.now(UTC).replace(microsecond=0)
    con = duckdb.connect(str(db_path))
    con.execute("ALTER TABLE historical_outcomes ADD COLUMN outcome_id VARCHAR")
    con.execute("ALTER TABLE historical_outcomes ADD COLUMN event_type VARCHAR")
    con.execute(
        "UPDATE historical_outcomes SET outcome_id = 'oc-nvda-1', event_type = 'earnings', "
        "available_at = ?, ingested_at = ?",
        [(now - timedelta(minutes=5)).isoformat(), (now - timedelta(minutes=5)).isoformat()],
    )
    con.execute(
        """
        INSERT INTO historical_outcomes (
            fact_id, symbol, source, source_record_id, event_time, available_at,
            ingested_at, schema_version, payload_sha256, origin_event_id,
            anchor_time, horizon_days, outcome_time, return_pct, max_drawdown_pct,
            outcome_id, event_type
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            "case-nvda-5d-rev2",
            "NVDA",
            "fixture",
            "raw-case-rev2",
            (now - timedelta(days=5)).isoformat(),
            (now - timedelta(minutes=2)).isoformat(),
            (now - timedelta(minutes=2)).isoformat(),
            1,
            "9" * 64,
            "event-nvda-guidance",
            (now - timedelta(days=10)).isoformat(),
            5,
            (now - timedelta(days=5)).isoformat(),
            7.25,
            -2.1,
            "oc-nvda-1",
            "earnings",
        ),
    )
    con.close()
    pointer_path = tmp_path / "CURRENT.json"
    pointer = json.loads(pointer_path.read_text(encoding="utf-8"))
    pointer["content_sha256"] = hashlib.sha256(db_path.read_bytes()).hexdigest()
    pointer_path.write_text(json.dumps(pointer), encoding="utf-8")

    settings = Settings(
        data_root=tmp_path,
        pointer_path=pointer_path,
        max_stale_seconds=3_600,
        verify_sha256=True,
        expected_sources=("fixture",),
    )
    resp = TestClient(create_app(settings)).get("/api/research/historical-cases", params={"instrument": "NVDA"})
    assert resp.status_code == 200
    body = resp.json()["data"]
    assert body["page"]["total"] == 1
    assert len(body["items"]) == 1
    assert body["items"][0]["caseId"] == "oc-nvda-1"
    assert body["items"][0]["returnPct"] == 7.25


def test_ny_weekend_overlap_helper() -> None:
    from datetime import UTC, datetime
    from app.read_model import _ny_weekend_overlap_seconds

    # Friday 2026-12-04 16:00 EST (21:00 UTC) -> Monday 2026-12-07 18:00 EST (23:00 UTC)
    fri_close = datetime(2026, 12, 4, 21, 0, tzinfo=UTC)
    mon_evening = datetime(2026, 12, 7, 23, 0, tzinfo=UTC)
    wall = int((mon_evening - fri_close).total_seconds())
    wknd = _ny_weekend_overlap_seconds(fri_close, mon_evening)
    assert wknd == 48 * 3600
    assert wall - wknd == 26 * 3600

    # Pure weekday: Mon 21:00 UTC -> Tue 22:00 UTC has 0 weekend overlap
    mon_close = datetime(2026, 12, 7, 21, 0, tzinfo=UTC)
    tue_after = datetime(2026, 12, 8, 22, 0, tzinfo=UTC)
    assert _ny_weekend_overlap_seconds(mon_close, tue_after) == 0


def test_hkt_weekend_overlap_helper() -> None:
    from datetime import UTC, datetime
    from app.read_model import _hkt_weekend_overlap_seconds

    # Friday 2026-12-04 16:00 HKT (08:00 UTC) -> Monday 2026-12-07 10:00 HKT (02:00 UTC)
    fri_close = datetime(2026, 12, 4, 8, 0, tzinfo=UTC)
    mon_morning = datetime(2026, 12, 7, 2, 0, tzinfo=UTC)
    wknd = _hkt_weekend_overlap_seconds(fri_close, mon_morning)
    assert wknd == 48 * 3600


def test_fundamentals_collection_endpoint_filters_and_read_only(client: TestClient) -> None:
    resp = client.get("/api/research/fundamentals", params={"symbol": "NVDA", "metric": "revenue", "limit": 10})
    assert resp.status_code == 200
    payload = resp.json()
    assert_contract(payload)
    assert payload["data"]["page"]["total"] == 1
    assert payload["data"]["items"][0]["symbol"] == "NVDA"
    assert payload["data"]["items"][0]["metricName"] == "revenue"
    assert payload["data"]["items"][0]["value"] == 44_100_000_000.0
    assert_no_raw_fields(payload)

    empty = client.get("/api/research/fundamentals", params={"symbol": "NVDA", "metric": "debt_total"})
    assert empty.status_code == 200
    assert empty.json()["data"]["page"]["total"] == 0

    bad = client.get("/api/research/fundamentals", params={"limit": 501})
    assert bad.status_code == 422

    post = client.post("/api/research/fundamentals", json={})
    assert post.status_code == 405


def test_all_four_sources_live_with_sec_quarterly_and_hkex_freshness(tmp_path: Path) -> None:
    import hashlib
    from datetime import UTC, datetime, timedelta
    import duckdb

    build_snapshot(tmp_path)
    db_path = tmp_path / "snapshots" / "research-001.duckdb"
    now = datetime.now(UTC).replace(microsecond=0)
    recent = (now - timedelta(minutes=15)).isoformat()
    old_filing = (now - timedelta(days=45)).isoformat()
    hkex_bar_ts = (now - timedelta(hours=36)).isoformat()

    con = duckdb.connect(str(db_path))
    con.execute("DELETE FROM source_state")
    rows = [
        ("st-1", "binance_public_data_api", "market_bars", "healthy", recent, recent, recent, recent, recent, 0, 0, "ok", "r1", recent, 1, "1" * 64),
        ("st-2", "sec_edgar_public", "fundamentals", "healthy", recent, recent, recent, recent, old_filing, 45 * 86400, 0, "ok", "r2", recent, 1, "2" * 64),
        ("st-3", "sec_edgar_public", "news_events", "healthy", recent, recent, recent, recent, (now - timedelta(days=5)).isoformat(), 5 * 86400, 0, "ok", "r3", recent, 1, "3" * 64),
        ("st-4", "hkex_public", "market_bars", "healthy", recent, recent, recent, recent, hkex_bar_ts, 36 * 3600, 0, "ok", "r4", recent, 1, "4" * 64),
        ("st-5", "hkex_public", "news_events", "healthy", recent, recent, recent, recent, (now - timedelta(days=2)).isoformat(), 2 * 86400, 0, "ok", "r5", recent, 1, "5" * 64),
        ("st-6", "news_public", "news_events", "healthy", recent, recent, recent, recent, recent, 0, 0, "ok", "r6", recent, 1, "6" * 64),
    ]
    con.executemany("INSERT INTO source_state VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)", rows)
    con.close()

    pointer_path = tmp_path / "CURRENT.json"
    pointer = json.loads(pointer_path.read_text(encoding="utf-8"))
    pointer["content_sha256"] = hashlib.sha256(db_path.read_bytes()).hexdigest()
    pointer_path.write_text(json.dumps(pointer), encoding="utf-8")

    expected = ("binance_public_data_api", "sec_edgar_public", "hkex_public", "news_public")
    settings = Settings(
        data_root=tmp_path,
        pointer_path=pointer_path,
        max_stale_seconds=108_000,
        verify_sha256=True,
        expected_sources=expected,
    )
    resp = TestClient(create_app(settings)).get("/api/research/status")
    assert resp.status_code == 200
    payload = resp.json()
    assert payload["sourceState"] == "live"
    assert payload["missingSources"] == []
    assert payload["stale"] is False
    assert any("HKEX" in x for x in payload["data"]["coverage"]["implementedNow"])
    assert any("SEC EDGAR" in x for x in payload["data"]["coverage"]["implementedNow"])
    assert any("optional" in x.lower() for x in payload["data"]["coverage"]["notYetImplemented"])

    # If SEC collector stops running (last_success_at 3 days old), status MUST turn stale/partial
    con = duckdb.connect(str(db_path))
    dead_obs = (now - timedelta(days=3)).isoformat()
    con.execute("UPDATE source_state SET observed_at = ?, last_success_at = ? WHERE source = 'sec_edgar_public'", [dead_obs, dead_obs])
    con.close()
    pointer["content_sha256"] = hashlib.sha256(db_path.read_bytes()).hexdigest()
    pointer_path.write_text(json.dumps(pointer), encoding="utf-8")

    resp2 = TestClient(create_app(settings)).get("/api/research/status")
    assert resp2.status_code == 200
    payload2 = resp2.json()
    assert payload2["stale"] is True
    assert payload2["sourceState"] == "partial"
