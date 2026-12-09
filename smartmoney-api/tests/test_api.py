from __future__ import annotations

import json
import time
from pathlib import Path

from fastapi.testclient import TestClient

from app.main import create_app


def write_fixture(root: Path, filename: str, data: dict, age_seconds: float = 5.0) -> None:
    payload = {
        "meta": {
            "generatedAt": "2026-12-03T18:00:00Z",
            "generatedTs": time.time() - age_seconds,
            "asOf": "2026-12-03T17:59:55Z",
        },
        "data": data,
    }
    (root / filename).write_text(json.dumps(payload), encoding="utf-8")


def test_endpoints_and_safety_contract(tmp_path: Path):
    write_fixture(tmp_path, "health.json", {"overall": "healthy", "checks": []})
    write_fixture(tmp_path, "overview.json", {"timeline": []})
    write_fixture(
        tmp_path,
        "opportunities.json",
        {"available": True, "coins": [{"symbol": "BTC"}, {"symbol": "ETH"}], "recentScoreLog": [], "hourlySeries": {}},
    )
    write_fixture(
        tmp_path,
        "intel.json",
        {
            "available": True,
            "items": [
                {"id": "1", "source": "Lookonchain", "channel": "xmon", "urgent": True},
                {"id": "2", "source": "Ai姨", "channel": "xmon", "urgent": False},
            ],
        },
    )
    write_fixture(tmp_path, "dryrun_portfolio.json", {"available": True, "currentEquity": 997.9})
    write_fixture(
        tmp_path,
        "equities.json",
        {
            "available": True,
            "items": [
                {"symbol": "ANT", "group": "ai_semi"},
                {"symbol": "SPY", "group": "macro_etf"},
            ],
            "seriesBySymbol": {"ANT": {}, "SPY": {}},
        },
    )
    write_fixture(
        tmp_path,
        "timetable.json",
        {
            "available": True,
            "bounds": {"minTs": 1700000000, "maxTs": 1800000000},
            "events": [
                {"eventId": "m1", "swimlane": "macro", "symbols": ["SPY", "BTC"], "occurredTs": 1750000000},
                {"eventId": "e1", "swimlane": "us_equity", "symbols": ["ANT"], "occurredTs": 1760000000},
            ],
            "priceOverlay": {"BTC": [], "SPY": []},
            "priceOverlayDaily": {"BTC": [], "SPY": []},
        },
    )

    client = TestClient(create_app(runtime_dir=tmp_path, max_stale_seconds=300), base_url="http://localhost")

    r = client.get("/healthz")
    assert r.status_code == 200
    assert r.json()["dataReady"] is True

    for path in (
        "/api/smart-money/health",
        "/api/smart-money/overview",
        "/api/smart-money/opportunities?coin=BTC",
        "/api/smart-money/intel?urgentOnly=true",
        "/api/smart-money/dryrun-portfolio",
        "/api/smart-money/equities?group=ai_semi",
        "/api/smart-money/timetable?swimlane=macro",
    ):
        resp = client.get(path)
        assert resp.status_code == 200
        body = resp.json()
        assert body["schemaVersion"] == "smartmoney.v1"
        assert body["actionable"] is False
        assert body["safety"]["dryRun"] is True
        assert body["safety"]["liveTradingEnabled"] is False
        assert body["safety"]["orderEndpointsExposed"] is False
        assert resp.headers["cache-control"] == "no-store"

    assert len(client.get("/api/smart-money/opportunities?coin=BTC").json()["data"]["coins"]) == 1
    assert len(client.get("/api/smart-money/intel?urgentOnly=true").json()["data"]["items"]) == 1
    assert len(client.get("/api/smart-money/equities?symbol=ANT").json()["data"]["items"]) == 1
    assert len(client.get("/api/smart-money/timetable?symbol=ANT").json()["data"]["events"]) == 1
    assert len(client.get("/api/smart-money/timetable?startTs=1755000000&endTs=1765000000").json()["data"]["events"]) == 1
    assert "priceOverlayDaily" in client.get("/api/smart-money/timetable").json()["data"]


def test_stale_missing_and_method_not_allowed(tmp_path: Path):
    write_fixture(tmp_path, "health.json", {"overall": "healthy"}, age_seconds=999.0)
    client = TestClient(create_app(runtime_dir=tmp_path, max_stale_seconds=60), base_url="http://localhost")

    stale_resp = client.get("/api/smart-money/health")
    assert stale_resp.status_code == 200
    assert stale_resp.json()["stale"] is True
    assert stale_resp.json()["sourceState"] == "stale"

    missing_resp = client.get("/api/smart-money/whales")
    assert missing_resp.status_code == 503

    for method in ("post", "put", "delete", "patch"):
        res = getattr(client, method)("/api/smart-money/health")
        assert res.status_code == 405


def test_calibration_and_event_study_endpoints(tmp_path: Path):
    write_fixture(tmp_path, "health.json", {"overall": "healthy", "checks": []})
    write_fixture(tmp_path, "overview.json", {"timeline": []})
    write_fixture(
        tmp_path,
        "calibration.json",
        {
            "available": True,
            "scoreLogCount": 2962,
            "scoreEvalCount": 2576,
            "onlineBuckets": [{"key": "lt60", "count": 2211, "winRatePct": 36.7}],
            "dimensionOnlineIc": [{"dimension": "聪明钱共识", "onlineIc": 0.042}],
        },
    )
    write_fixture(
        tmp_path,
        "event_study.json",
        {
            "available": True,
            "asOf": "2026-12-09T17:00:00Z",
            "summary": {"eventsScanned": 500, "outcomesComputed": 450, "calibratedCategories": 12, "totalCategories": 14},
            "categories": [
                {"category": "CRYPTO_OPEX", "swimlane": "macro", "sampleCount": 34},
                {"category": "EARNINGS", "swimlane": "us_equity", "sampleCount": 44},
            ],
            "recentOutcomes": [
                {"eventId": "e1", "category": "CRYPTO_OPEX", "swimlane": "macro", "symbol": "BTC", "ret24hPct": 1.2},
                {"eventId": "e2", "category": "EARNINGS", "swimlane": "us_equity", "symbol": "NVDA", "ret24hPct": -2.4},
            ],
        },
    )

    client = TestClient(create_app(runtime_dir=tmp_path, max_stale_seconds=300), base_url="http://localhost")
    cal = client.get("/api/smart-money/calibration")
    assert cal.status_code == 200
    assert cal.json()["data"]["scoreEvalCount"] == 2576
    assert cal.json()["safety"]["orderEndpointsExposed"] is False

    es = client.get("/api/smart-money/event-study", params={"category": "CRYPTO_OPEX", "symbol": "BTC"})
    assert es.status_code == 200
    body = es.json()["data"]
    assert len(body["categories"]) == 1
    assert len(body["recentOutcomes"]) == 1
    assert body["recentOutcomes"][0]["symbol"] == "BTC"

    assert client.post("/api/smart-money/event-study").status_code == 405
    assert client.post("/api/smart-money/calibration").status_code == 405


def test_shadow_portfolio_endpoint(tmp_path: Path):
    now = time.time()
    # Fallback when shadow_portfolio.json is absent
    client = TestClient(create_app(runtime_dir=tmp_path, max_stale_seconds=300), base_url="http://localhost")
    empty = client.get("/api/smart-money/shadow-portfolio")
    assert empty.status_code == 200
    assert empty.json()["data"]["available"] is False
    assert empty.json()["safety"]["orderEndpointsExposed"] is False

    write_fixture(
        tmp_path,
        "shadow_portfolio.json",
        {
            "available": True,
            "assumptions": {"scoreThreshold": 70, "cooldownHours": 12},
            "summary": {
                "startingEquityUsd": 10000.0,
                "currentEquityUsd": 10018.0,
                "totalTrades": 17,
                "winRatePct": 40.0,
            },
            "equityCurve": [],
            "byCoin": [],
            "trades": [],
        },
    )
    res = client.get("/api/smart-money/shadow-portfolio")
    assert res.status_code == 200
    assert res.json()["data"]["available"] is True
    assert res.json()["data"]["summary"]["totalTrades"] == 17
    assert client.post("/api/smart-money/shadow-portfolio").status_code == 405
