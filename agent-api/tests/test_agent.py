from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

from app.main import create_app
from app.quant import compute_cross_100x_liq_price


def write_snap(root: Path, name: str, data: dict) -> None:
    (root / name).write_text(json.dumps({"meta": {}, "data": data}), encoding="utf-8")


def test_cross_100x_liq_math():
    # At 5% slider on 100x Cross (= 5x effective account leverage), ~19.4% drop wipes out Long
    liq_5pct = compute_cross_100x_liq_price(100000.0, "long", 5.0, 100.0)
    assert 80000.0 <= liq_5pct <= 81200.0
    # At 5% slider on 50x Cross (= 2.5x effective account leverage), ~39.4% drop wipes out Long
    liq_5pct_50x = compute_cross_100x_liq_price(100000.0, "long", 5.0, 50.0)
    assert 60000.0 <= liq_5pct_50x <= 61200.0
    # At 1% slider on 100x Cross (= 1x effective account leverage), ~99.4% drop required
    liq_1pct = compute_cross_100x_liq_price(100000.0, "long", 1.0, 100.0)
    assert liq_1pct < 1000.0


def test_agent_endpoints_and_hard_veto(tmp_path: Path):
    rt = tmp_path / "runtime"
    dt = tmp_path / "data"
    sec = tmp_path / "secrets"
    rt.mkdir()
    dt.mkdir()
    sec.mkdir()
    (sec / "deepseek.env").write_text("DEEPSEEK_API_KEY=\n", encoding="utf-8")

    # Seed snapshots with an imminent FOMC landmine (1.5h away -> must trigger hard NO_TRADE veto)
    write_snap(rt, "opportunities.json", {"coins": [{"symbol": "BTC", "price": 96000.0, "score": {"total": 72.0, "direction": "long", "verdict": "等待触发"}}]})
    write_snap(rt, "whales.json", {"consensus": [{"coin": "BTC", "bias": "long", "longNotionalUsd": 5_000_000, "shortNotionalUsd": 1_000_000}], "whales": []})
    write_snap(rt, "timetable.json", {"upcomingHighlights": [{"eventId": "fomc", "title": "美联储 FOMC 利率决议", "swimlane": "macro", "severity": "critical", "hoursAway": 1.5, "symbols": ["BTC", "SPY"]}]})
    write_snap(rt, "equities.json", {"items": []})
    write_snap(rt, "tape_pool.json", {})
    write_snap(rt, "traders.json", {})
    write_snap(rt, "intel.json", {"items": []})
    write_snap(
        rt,
        "predictions.json",
        {
            "available": True,
            "items": [
                {
                    "id": 1,
                    "coin": "BTC",
                    "status": "active",
                    "anchor": 98500.0,
                    "anchorSrc": "ETF周五收盘",
                    "constraintTxt": "ETF周末锁死",
                    "expectDir": "short",
                    "expectPx": 94000.0,
                    "invalidatePx": 99000.0,
                    "invalidateCond": "1h站上99000",
                    "expectedReaction": "解套抛压",
                    "hoursRemaining": 36.0,
                }
            ],
        },
    )

    fake_bars = [
        {"ts": 1700000000 + i * 3600, "open": 95000 + i * 20, "high": 95200 + i * 20, "low": 94800 + i * 20, "close": 95100 + i * 20, "volume": 100.0}
        for i in range(60)
    ]

    app = create_app(runtime_dir=rt, data_dir=dt, secret_file=sec / "deepseek.env")
    client = TestClient(app, base_url="http://localhost")

    st = client.get("/api/agent/status")
    assert st.status_code == 200
    assert st.json()["safety"]["orderEndpointsExposed"] is False
    assert st.json()["data"]["deepseekConfigured"] is False
    assert st.json()["data"]["supportedModels"] == ["deepseek-v4-pro", "deepseek-flash"]
    assert st.json()["data"]["defaultModel"] == "deepseek-v4-pro"

    # PUT/DELETE must be rejected 405
    assert client.delete("/api/agent/history").status_code == 405

    # Cross-origin POST must be rejected 403
    bad_origin = client.post("/api/agent/analyze", json={"symbol": "BTC"}, headers={"Origin": "https://evil.example.com"})
    assert bad_origin.status_code == 403

    with patch("app.quant.fetch_binance_klines", return_value=fake_bars):
        resp = client.post(
            "/api/agent/analyze",
            json={"symbol": "BTC", "side": "long", "capitalUsd": 2000, "maxRiskPct": 2.0, "habitSliderPct": 5.0},
            headers={"Origin": "http://localhost"},
        )
        assert resp.status_code == 200
        events = [json.loads(ln[5:].strip()) for ln in resp.text.splitlines() if ln.startswith("data:")]
        quant_ev = next(e for e in events if e["type"] == "quant")
        assert quant_ev["quant"]["verdict"] == "NO_TRADE"
        # Even when NO_TRADE, theoretical safeSliderPct must still be calculated (> 0) rather than zeroed!
        assert quant_ev["quant"]["sizing100xCross"]["safeSliderPct"] > 0.0
        assert quant_ev["quant"]["sizing100xCross"]["tradeAllowed"] is False
        assert len(quant_ev["quant"]["activePredictions"]) == 1
        assert quant_ev["quant"]["activePredictions"][0]["anchor"] == 98500.0
        assert any("FOMC" in r for r in quant_ev["quant"]["vetoReasons"])

    hist = client.get("/api/agent/history").json()["data"]["items"]
    assert len(hist) == 1
    assert hist[0]["verdict"] == "NO_TRADE"
    sid = hist[0]["sessionId"]

    # Simulate 1 hour later follow-up: FOMC passed and price moved cleanly up to ~98,500
    write_snap(rt, "timetable.json", {"upcomingHighlights": []})
    later_bars = [
        {"ts": 1700003600 + i * 3600, "open": 97300 + i * 20, "high": 97500 + i * 20, "low": 97100 + i * 20, "close": 97400 + i * 20, "volume": 120.0}
        for i in range(60)
    ]
    with patch("app.quant.fetch_binance_klines", return_value=later_bars):
        chat_resp = client.post(
            "/api/agent/chat",
            json={"sessionId": sid, "message": "过了 1 小时的线了，现在怎么样，继续做多？", "model": "deepseek-v4-pro"},
            headers={"Origin": "http://localhost"},
        )
        assert chat_resp.status_code == 200
        chat_events = [json.loads(ln[5:].strip()) for ln in chat_resp.text.splitlines() if ln.startswith("data:")]
        qupd = next(e for e in chat_events if e["type"] == "quant_update")
        assert qupd["quant"]["price"] > 98000

    detail = client.get(f"/api/agent/history/{sid}").json()["data"]
    assert detail["quant"]["price"] > 98000
    assert "_initialQuant" not in detail["quant"]
    assert len(detail["messages"]) == 4
