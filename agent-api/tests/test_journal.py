from __future__ import annotations

import json
import time
from pathlib import Path

from fastapi.testclient import TestClient

from app.main import create_app


def _write_snap(root: Path, name: str, data: dict) -> None:
    payload = {
        "meta": {"generatedAt": "2026-12-10T00:00:00Z", "generatedTs": time.time(), "asOf": "2026-12-10T00:00:00Z"},
        "data": data,
    }
    (root / name).write_text(json.dumps(payload), encoding="utf-8")


def _make_client(tmp_path: Path) -> tuple[TestClient, Path]:
    rt = tmp_path / "runtime"
    dt = tmp_path / "data"
    sec = tmp_path / "secrets"
    rt.mkdir()
    dt.mkdir()
    sec.mkdir()
    (sec / "deepseek.env").write_text("DEEPSEEK_API_KEY=\n", encoding="utf-8")

    _write_snap(
        rt,
        "opportunities.json",
        {"coins": [{"symbol": "BTC", "price": 51000.0}, {"symbol": "ETH", "price": 1500.0}]},
    )
    _write_snap(
        rt,
        "equities.json",
        {"items": [{"symbol": "NVDA", "price": 145.0}, {"symbol": "SPY", "price": 605.0}]},
    )
    _write_snap(
        rt,
        "shadow_portfolio.json",
        {
            "available": True,
            "assumptions": {"scoreThreshold": 70, "cooldownHours": 12},
            "summary": {
                "startingEquityUsd": 10000.0,
                "currentEquityUsd": 10018.0,
                "totalTrades": 15,
                "winRatePct": 40.0,
            },
            "equityCurve": [],
            "byCoin": [],
            "trades": [],
        },
    )

    app = create_app(runtime_dir=rt, data_dir=dt, secret_file=sec / "deepseek.env")
    return TestClient(app, base_url="http://localhost"), rt


def test_shadow_portfolio_and_origin_guards(tmp_path: Path):
    client, _ = _make_client(tmp_path)

    res = client.get("/api/journal/shadow-portfolio")
    assert res.status_code == 200
    body = res.json()
    assert body["safety"]["orderEndpointsExposed"] is False
    assert body["data"]["available"] is True
    assert body["data"]["summary"]["currentEquityUsd"] == 10018.0

    # Method guard: PUT rejected 405; agent history DELETE still 405
    assert client.put("/api/journal/trades", json={}).status_code == 405
    assert client.delete("/api/agent/history").status_code == 405

    # Cross-origin mutation rejected 403
    bad = client.post(
        "/api/journal/trades",
        json={
            "symbol": "BTC",
            "market": "crypto",
            "side": "long",
            "entryPrice": 50000,
            "stopLossPrice": 49000,
            "thesis": "测试跨源拒绝逻辑",
        },
        headers={"Origin": "https://evil.example.com"},
    )
    assert bad.status_code == 403

    # Telegram hard isolation still returns 403
    tg = client.get("/api/hermes/sessions?source=telegram")
    assert tg.status_code == 403


def test_virtual_trade_discipline_mark_to_market_and_close(tmp_path: Path):
    client, _ = _make_client(tmp_path)
    ts_headers = {"Origin": "https://sam-pi.tail6000d9.ts.net"}

    # Missing stopLossPrice -> 422
    no_sl = client.post(
        "/api/journal/trades",
        json={"symbol": "BTC", "side": "long", "entryPrice": 50000, "thesis": "想试试看"},
        headers=ts_headers,
    )
    assert no_sl.status_code == 422

    # Short thesis (<4 chars) -> 422/400
    short_thesis = client.post(
        "/api/journal/trades",
        json={"symbol": "BTC", "side": "long", "entryPrice": 50000, "stopLossPrice": 49000, "thesis": "冲"},
        headers=ts_headers,
    )
    assert short_thesis.status_code in (400, 422)

    # Wrong directional SL for LONG (SL >= entry) -> 400
    bad_sl = client.post(
        "/api/journal/trades",
        json={"symbol": "BTC", "side": "long", "entryPrice": 50000, "stopLossPrice": 50500, "thesis": "突破回踩做多"},
        headers=ts_headers,
    )
    assert bad_sl.status_code == 400

    # Wrong directional SL for SHORT (SL <= entry) -> 400
    bad_short_sl = client.post(
        "/api/journal/trades",
        json={"symbol": "BTC", "side": "short", "entryPrice": 50000, "stopLossPrice": 49500, "thesis": "阻力位做空"},
        headers=ts_headers,
    )
    assert bad_short_sl.status_code == 400

    # Create valid LONG BTC trade with low R:R (0.8 < 1.2) -> allowed (201) with explicit rrWarning!
    low_rr = client.post(
        "/api/journal/trades",
        json={
            "symbol": "btc",
            "market": "crypto",
            "side": "long",
            "entryPrice": 50000,
            "stopLossPrice": 49000,
            "takeProfitPrice": 50800,
            "notionalUsd": 2000,
            "thesis": "低盈亏比测试样本，验证系统告警提示",
            "tags": ["突破", "测试"],
        },
        headers=ts_headers,
    )
    assert low_rr.status_code == 201
    t1 = low_rr.json()["data"]["trade"]
    assert t1["symbol"] == "BTC"
    assert t1["stopDistancePct"] == 2.0
    assert t1["maxRiskUsd"] == 40.0
    assert t1["rrRatio"] == 0.8
    assert t1["rrWarning"] is not None and "1.2" in t1["rrWarning"]
    # Live mark BTC=51000 (+2% on $2000 = +$40, +1.0R, tpReached=True)
    assert t1["markPrice"] == 51000.0
    assert t1["unrealizedPnlUsd"] == 40.0
    assert t1["unrealizedR"] == 1.0
    assert t1["tpReached"] is True
    assert t1["slBreached"] is False

    # Create valid SHORT NVDA trade where live price 145 breached SL 142
    nvda = client.post(
        "/api/journal/trades",
        json={
            "symbol": "NVDA",
            "market": "us_equity",
            "side": "short",
            "entryPrice": 140.0,
            "stopLossPrice": 142.0,
            "takeProfitPrice": 134.0,
            "notionalUsd": 1400.0,
            "thesis": "财报前高位背离，博弈回踩缺口",
        },
        headers=ts_headers,
    )
    assert nvda.status_code == 201
    t2 = nvda.json()["data"]["trade"]
    assert t2["rrRatio"] == 3.0
    assert t2["rrWarning"] is None
    assert t2["slBreached"] is True

    # Close BTC trade at 52000 (+4% on $2000 = +$80, +2.0R)
    closed = client.patch(
        f"/api/journal/trades/{t1['id']}",
        json={
            "status": "closed",
            "exitPrice": 52000,
            "exitReason": "tp_hit",
            "reviewLesson": "顺势持有到目标位，纪律执行到位",
        },
        headers=ts_headers,
    )
    assert closed.status_code == 200
    c1 = closed.json()["data"]["trade"]
    assert c1["status"] == "closed"
    assert c1["realizedPnlUsd"] == 80.0
    assert c1["realizedPnlPct"] == 4.0
    assert c1["realizedR"] == 2.0

    # List trades & verify summary
    listed = client.get("/api/journal/trades").json()["data"]
    assert listed["summary"]["totalTrades"] == 2
    assert listed["summary"]["closedTrades"] == 1
    assert listed["summary"]["openTrades"] == 1
    assert listed["summary"]["realizedPnlUsd"] == 80.0
    assert listed["summary"]["winRatePct"] == 100.0
    assert listed["summary"]["lowRrCount"] == 1
    assert listed["summary"]["slBreachedOpenCount"] == 1
    assert len(listed["equityCurve"]) == 3

    # Delete both trades and confirm clean state
    assert client.delete(f"/api/journal/trades/{t1['id']}", headers=ts_headers).status_code == 200
    assert client.delete(f"/api/journal/trades/{t2['id']}", headers=ts_headers).status_code == 200
    assert client.delete("/api/journal/trades/vt_nonexistent", headers=ts_headers).status_code == 404
    assert client.get("/api/journal/trades").json()["data"]["summary"]["totalTrades"] == 0


def test_event_overrides_crud(tmp_path: Path):
    client, _ = _make_client(tmp_path)
    headers = {"Origin": "http://localhost"}

    # Blank override rejected 400
    blank = client.post(
        "/api/journal/event-overrides",
        json={"eventId": "macro:cpi:2026-12-10", "personalNote": "   "},
        headers=headers,
    )
    assert blank.status_code == 400

    # Upsert override with colon & slash in eventId
    ev_id = "macro:cpi/us:2026-12-10"
    up1 = client.post(
        "/api/journal/event-overrides",
        json={
            "eventId": ev_id,
            "customImpactMinutes": 720,
            "customSeverity": "critical",
            "personalNote": "CPI 公布前 2h 严禁重仓",
        },
        headers=headers,
    )
    assert up1.status_code == 200
    assert up1.json()["data"]["override"]["customImpactMinutes"] == 720

    # Upsert update
    up2 = client.post(
        "/api/journal/event-overrides",
        json={
            "eventId": ev_id,
            "customImpactMinutes": 1440,
            "customSeverity": "high",
            "personalNote": "消化期拉长至 24h",
        },
        headers=headers,
    )
    assert up2.status_code == 200
    assert up2.json()["data"]["override"]["customImpactMinutes"] == 1440

    listed = client.get("/api/journal/event-overrides").json()["data"]
    assert listed["count"] == 1
    assert listed["byEventId"][ev_id]["personalNote"] == "消化期拉长至 24h"

    # Delete with path param containing colons and slashes
    deleted = client.delete(f"/api/journal/event-overrides/{ev_id}", headers=headers)
    assert deleted.status_code == 200
    assert deleted.json()["data"]["deleted"] is True
    assert client.get("/api/journal/event-overrides").json()["data"]["count"] == 0
