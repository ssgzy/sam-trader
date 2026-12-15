from __future__ import annotations

import json
import sqlite3
import time
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

from app.deepseek import (
    SYSTEM_PROMPT,
    build_initial_user_prompt,
    build_offline_fallback_markdown,
)
from app.main import create_app
from app.quant import build_quant_context_and_gate, compute_cross_100x_liq_price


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


def _seed_journal_db(db_path: Path, rows: list[dict]) -> None:
    con = sqlite3.connect(str(db_path))
    con.execute("PRAGMA journal_mode = WAL")
    con.execute(
        """
        CREATE TABLE IF NOT EXISTS virtual_trades (
            id TEXT PRIMARY KEY,
            created_ts REAL NOT NULL,
            created_at TEXT NOT NULL,
            updated_ts REAL NOT NULL,
            updated_at TEXT NOT NULL,
            symbol TEXT NOT NULL,
            market TEXT NOT NULL,
            side TEXT NOT NULL,
            status TEXT NOT NULL,
            entry_price REAL NOT NULL,
            stop_loss_price REAL NOT NULL,
            take_profit_price REAL,
            notional_usd REAL NOT NULL,
            leverage REAL NOT NULL DEFAULT 1.0,
            stop_distance_pct REAL NOT NULL,
            max_risk_usd REAL NOT NULL,
            rr_ratio REAL,
            rr_warning TEXT,
            thesis TEXT NOT NULL,
            tags_json TEXT NOT NULL DEFAULT '[]',
            linked_event_id TEXT,
            linked_event_title TEXT,
            agent_session_id TEXT,
            exit_price REAL,
            exit_ts REAL,
            exit_at TEXT,
            exit_reason TEXT,
            review_lesson TEXT NOT NULL DEFAULT '',
            realized_pnl_usd REAL,
            realized_pnl_pct REAL,
            realized_r REAL
        )
        """
    )
    for idx, r in enumerate(rows):
        ts = float(r.get("ts", 1700000000.0 + idx * 3600))
        con.execute(
            """
            INSERT INTO virtual_trades (
                id, created_ts, created_at, updated_ts, updated_at,
                symbol, market, side, status,
                entry_price, stop_loss_price, take_profit_price,
                notional_usd, leverage, stop_distance_pct, max_risk_usd,
                rr_ratio, rr_warning, thesis,
                exit_price, exit_ts, exit_at, exit_reason,
                review_lesson, realized_pnl_usd, realized_pnl_pct, realized_r
            ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
            """,
            (
                r["id"],
                ts,
                r.get("created_at", "2026-12-10T00:00:00Z"),
                ts,
                r.get("created_at", "2026-12-10T00:00:00Z"),
                r["symbol"],
                r.get("market", "crypto"),
                r.get("side", "long"),
                r["status"],
                float(r.get("entry_price", 100.0)),
                float(r.get("stop_loss_price", 98.0)),
                r.get("take_profit_price"),
                float(r.get("notional_usd", 1000.0)),
                float(r.get("leverage", 1.0)),
                2.0,
                20.0,
                r.get("rr_ratio"),
                r.get("rr_warning"),
                r.get("thesis", "测试交易计划逻辑"),
                r.get("exit_price"),
                r.get("exit_ts", ts + 1800 if r["status"] == "closed" else None),
                r.get("exit_at", "2026-12-10T01:00:00Z" if r["status"] == "closed" else None),
                r.get("exit_reason"),
                r.get("review_lesson", ""),
                r.get("realized_pnl_usd"),
                r.get("realized_pnl_pct"),
                r.get("realized_r"),
            ),
        )
    con.commit()
    con.close()


def test_empirical_intelligence_blocks_populated_and_prompt_fallback(tmp_path: Path):
    rt = tmp_path / "runtime"
    dt = tmp_path / "data"
    sec = tmp_path / "secrets"
    rt.mkdir()
    dt.mkdir()
    sec.mkdir()
    (sec / "deepseek.env").write_text("DEEPSEEK_API_KEY=\n", encoding="utf-8")

    now_ts = time.time()
    write_snap(
        rt,
        "opportunities.json",
        {
            "coins": [
                {
                    "symbol": "BTC",
                    "price": 96200.0,
                    "score": {"total": 74.5, "direction": "long", "verdict": "等待触发"},
                }
            ]
        },
    )
    write_snap(rt, "whales.json", {"consensus": [{"coin": "BTC", "bias": "long", "longNotionalUsd": 8_000_000, "shortNotionalUsd": 2_000_000}], "whales": []})
    write_snap(rt, "equities.json", {"items": []})
    write_snap(rt, "tape_pool.json", {})
    write_snap(rt, "traders.json", {})
    write_snap(rt, "intel.json", {"items": []})
    write_snap(rt, "predictions.json", {"available": True, "items": []})

    write_snap(
        rt,
        "timetable.json",
        {
            "available": True,
            "nowTs": now_ts,
            "upcomingHighlights": [
                {
                    "eventId": "macro:2026-12-16:fomc",
                    "title": "美联储 FOMC 利率决议",
                    "category": "FOMC",
                    "swimlane": "macro",
                    "severity": "critical",
                    "occurredAt": "2026-12-16T19:00:00Z",
                    "hoursAway": 18.0,
                    "symbols": ["SPY", "BTC", "ETH"],
                },
                {
                    "eventId": "earnings:BHP:2026-12-15",
                    "title": "BHP 财报发布",
                    "category": "EARNINGS",
                    "swimlane": "us_equity",
                    "severity": "medium",
                    "occurredAt": "2026-12-15T21:00:00Z",
                    "hoursAway": 6.5,
                    "symbols": ["BHP", "SPY"],
                },
            ],
            "events": [
                {
                    "eventId": "hl:fill:btc-recent",
                    "title": "巨鲸 BTC 大额成交",
                    "sourceName": "WHALE_FILL",
                    "swimlane": "whale",
                    "severity": "high",
                    "occurredAt": "2026-12-15T10:00:00Z",
                    "occurredTs": now_ts - 6 * 3600,
                    "symbols": ["BTC"],
                    "eventStudyRef": {"category": "WHALE_FILL"},
                }
            ],
        },
    )
    write_snap(
        rt,
        "event_study.json",
        {
            "available": True,
            "asOf": "2026-12-15T13:50:13Z",
            "summary": {"eventsScanned": 972, "outcomesComputed": 649, "calibratedCategories": 10},
            "categories": [
                {
                    "category": "MACRO_FOMC",
                    "label": "美联储 FOMC 议息",
                    "swimlane": "macro",
                    "sampleCount": 6,
                    "horizons": {
                        "1h": {"n": 6, "avgRetPct": 0.15, "winRatePct": 50.0},
                        "4h": {"n": 6, "avgRetPct": -0.42, "winRatePct": 33.3},
                        "24h": {"n": 6, "avgRetPct": -0.85, "winRatePct": 33.3},
                    },
                    "mfe24hAvgPct": 2.4,
                    "mae24hAvgPct": -3.1,
                    "volAmpRatio": 2.181,
                    "isCalibrated": True,
                },
                {
                    "category": "WHALE_FILL",
                    "label": "HL 巨鲸大额成交",
                    "swimlane": "whale",
                    "sampleCount": 62,
                    "horizons": {
                        "1h": {"n": 62, "avgRetPct": 0.08, "winRatePct": 52.0},
                        "4h": {"n": 62, "avgRetPct": 0.19, "winRatePct": 54.0},
                        "24h": {"n": 62, "avgRetPct": 0.44, "winRatePct": 56.5},
                    },
                    "mfe24hAvgPct": 3.2,
                    "mae24hAvgPct": -2.1,
                    "volAmpRatio": 0.489,
                    "isCalibrated": True,
                },
            ],
        },
    )
    write_snap(
        rt,
        "calibration.json",
        {
            "available": True,
            "scoreLogCount": 5274,
            "scoreEvalCount": 4477,
            "onlineSummary": {"count": 4477, "winRatePct": 35.1, "avgRetPct": 0.016, "netEvPct": -0.074},
            "onlineBuckets": [
                {"key": "lt60", "label": "<60 不建议", "count": 4040, "winRatePct": 35.8, "avgRetPct": 0.038, "netEvPct": -0.052},
                {"key": "60_69", "label": "60-69 观察", "count": 300, "winRatePct": 29.3, "avgRetPct": -0.144, "netEvPct": -0.234},
                {"key": "70_84", "label": "70-84 等触发", "count": 137, "winRatePct": 25.5, "avgRetPct": -0.28, "netEvPct": -0.37},
            ],
            "dimensionOnlineIc": [
                {"dimension": "市场趋势", "weight": 26, "backtestIc": 0.037, "onlineIc": 0.0546, "sampleCount": 4477, "statusNote": "线上正相关有效"},
                {"dimension": "聪明钱共识", "weight": 20, "backtestIc": None, "onlineIc": 0.0447, "sampleCount": 4477, "statusNote": "线上正相关有效"},
                {"dimension": "衍生品", "weight": 24, "backtestIc": 0.14, "onlineIc": -0.0001, "sampleCount": 4477, "statusNote": "线上接近中性"},
                {"dimension": "关键位置", "weight": 8, "backtestIc": -0.064, "onlineIc": -0.1252, "sampleCount": 4477, "statusNote": "线上显著负相关"},
                {"dimension": "量能资金流", "weight": 12, "backtestIc": 0.014, "onlineIc": -0.0358, "sampleCount": 4477, "statusNote": "线上显著负相关"},
            ],
            "byCoin": [
                {"coin": "BTC", "count": 684, "winRatePct": 35.8, "avgRetPct": 0.056, "netEvPct": -0.034},
            ],
        },
    )

    _seed_journal_db(
        dt / "journal.db",
        [
            {"id": "vt_1", "symbol": "BTC", "side": "long", "status": "closed", "rr_ratio": 0.85, "realized_pnl_usd": -40.0, "realized_r": -1.0, "exit_reason": "sl_hit", "review_lesson": "BTC 追高且 R:R 仅 0.85，直接被扫损", "ts": 1700001000},
            {"id": "vt_2", "symbol": "BTC", "side": "long", "status": "closed", "rr_ratio": 0.95, "realized_pnl_usd": -30.0, "realized_r": -0.75, "exit_reason": "manual_cut_loss", "review_lesson": "BTC 低盈亏比二次踩坑，没等回踩 S1", "ts": 1700002000},
            {"id": "vt_3", "symbol": "BTC", "side": "short", "status": "closed", "rr_ratio": 2.4, "realized_pnl_usd": 80.0, "realized_r": 2.0, "exit_reason": "tp_hit", "review_lesson": "BTC 阻力位挂单耐心等回踩，执行完美", "ts": 1700003000},
            {"id": "vt_4", "symbol": "ETH", "side": "long", "status": "closed", "rr_ratio": 1.8, "realized_pnl_usd": -25.0, "realized_r": -0.8, "exit_reason": "sl_hit", "review_lesson": "ETH 逆大盘趋势硬做多，止损认赔", "ts": 1700004000},
            {"id": "vt_5", "symbol": "SOL", "side": "long", "status": "closed", "rr_ratio": 2.5, "realized_pnl_usd": 60.0, "realized_r": 1.5, "exit_reason": "tp_hit", "review_lesson": "SOL 顺势突破持有到 TP1", "ts": 1700005000},
            {"id": "vt_6", "symbol": "DOGE", "side": "short", "status": "closed", "rr_ratio": 1.1, "realized_pnl_usd": -20.0, "realized_r": -0.5, "exit_reason": "sl_hit", "review_lesson": "DOGE 情绪盘低 R:R 逆势做空教训", "ts": 1700006000},
            {"id": "vt_7", "symbol": "BTC", "side": "long", "status": "open", "rr_ratio": 2.1, "review_lesson": "", "ts": 1700007000},
        ],
    )

    fake_bars = [
        {"ts": 1700000000 + i * 3600, "open": 95000 + i * 20, "high": 95200 + i * 20, "low": 94800 + i * 20, "close": 95100 + i * 20, "volume": 100.0}
        for i in range(60)
    ]

    app = create_app(runtime_dir=rt, data_dir=dt, secret_file=sec / "deepseek.env")
    client = TestClient(app, base_url="http://localhost")

    # Telegram 403 isolation must remain strictly intact
    assert client.get("/api/hermes/sessions?source=telegram").status_code == 403

    with patch("app.quant.fetch_binance_klines", return_value=fake_bars):
        resp = client.post(
            "/api/agent/analyze",
            json={"symbol": "BTC", "side": "long", "capitalUsd": 2000, "maxRiskPct": 2.0, "habitSliderPct": 5.0},
            headers={"Origin": "http://localhost"},
        )
        assert resp.status_code == 200
        events = [json.loads(ln[5:].strip()) for ln in resp.text.splitlines() if ln.startswith("data:")]
        quant = next(e for e in events if e["type"] == "quant")["quant"]
        fallback_md = "".join(e["delta"] for e in events if e["type"] == "content")

    # 1) eventStudyContext assertions
    es = quant["eventStudyContext"]
    assert es["available"] is True
    assert es["matchedCount"] == 2  # FOMC (upcoming macro) + WHALE_FILL (recent BTC); unrelated BHP earnings excluded
    assert es["maxVolAmpRatio"] == 2.181
    fomc_c = es["matchedCatalysts"][0]
    assert fomc_c["category"] == "MACRO_FOMC"
    assert fomc_c["categoryLabel"] == "美联储 FOMC 议息"
    assert fomc_c["sampleCount"] == 6
    assert fomc_c["ret1hAvgPct"] == 0.15
    assert fomc_c["ret4hAvgPct"] == -0.42
    assert fomc_c["ret24hAvgPct"] == -0.85
    assert fomc_c["winRate24hPct"] == 33.3
    assert fomc_c["mfe24hAvgPct"] == 2.4
    assert fomc_c["mae24hAvgPct"] == -3.1
    assert fomc_c["volAmpRatio"] == 2.181
    assert fomc_c["isCalibrated"] is True
    assert es["matchedCatalysts"][1]["category"] == "WHALE_FILL"
    assert es["matchedCatalysts"][1]["timing"] == "recent"

    # 2) calibrationContext assertions (missing v2Calibration handled gracefully)
    cal = quant["calibrationContext"]
    assert cal["available"] is True
    assert cal["scoreEvalCount"] == 4477
    assert cal["scoreInverted"] is True
    assert cal["scoreInversionWarning"] is not None and "70-84" in cal["scoreInversionWarning"]
    assert [d["dimension"] for d in cal["positiveIcDimensions"]] == ["市场趋势", "聪明钱共识"]
    assert [d["dimension"] for d in cal["negativeIcDimensions"]] == ["关键位置", "量能资金流"]
    assert cal["symbolOnlineStats"]["coin"] == "BTC"
    assert cal["hasV2Calibration"] is False
    assert cal["v2Calibration"] is None

    # 3) personalJournalContext assertions
    pj = quant["personalJournalContext"]
    assert pj["available"] is True
    assert pj["hasHistory"] is True
    assert pj["totalTrades"] == 7
    assert pj["openTrades"] == 1
    assert pj["closedTrades"] == 6
    assert pj["winCount"] == 2
    assert pj["lossCount"] == 4
    assert pj["winRatePct"] == 33.3
    assert pj["lowRrCount"] == 3
    assert pj["lowRrLossCount"] == 3
    assert pj["symbolStats"]["symbol"] == "BTC"
    assert pj["symbolStats"]["closedTrades"] == 3
    assert pj["symbolStats"]["lowRrLossCount"] == 2
    assert len(pj["recentLessons"]) == 5
    # Priority: BTC losing trades first (most recent first), then BTC win, then other symbol losses
    assert [l["tradeId"] for l in pj["recentLessons"][:3]] == ["vt_2", "vt_1", "vt_3"]
    assert set(l["tradeId"] for l in pj["recentLessons"][3:]) == {"vt_6", "vt_4"}

    # 4) Empirical warnings injected into accountWarnings without breaking verdict/sizing contracts
    warnings = quant["accountWarnings"]
    assert any("倒挂" in w for w in warnings)
    assert any("FOMC" in w and "2.18x" in w for w in warnings)
    assert any("低盈亏比" in w and "BTC" in w for w in warnings)
    assert quant["verdict"] in ("ALLOW_MARKET", "LIMIT_ONLY", "NO_TRADE")
    assert quant["sizing100xCross"]["safeSliderPct"] > 0.0

    # 5) DeepSeek SYSTEM_PROMPT, initial prompt, and offline fallback coverage
    assert "eventStudyContext" in SYSTEM_PROMPT
    assert "calibrationContext" in SYSTEM_PROMPT
    assert "personalJournalContext" in SYSTEM_PROMPT
    prompt_txt = build_initial_user_prompt(quant, "请重点看是否应该追多")
    assert "eventStudyContext" in prompt_txt
    assert "calibrationContext" in prompt_txt
    assert "personalJournalContext" in prompt_txt
    assert "高分桶倒挂" in prompt_txt
    assert "实证情报与个人复盘校验" in fallback_md
    assert "美联储 FOMC 议息" in fallback_md
    assert "关键位置" in fallback_md
    assert "BTC 低盈亏比二次踩坑" in fallback_md


def test_empirical_intelligence_graceful_missing_and_v2_calibration(tmp_path: Path):
    rt = tmp_path / "runtime"
    dt = tmp_path / "data"
    rt.mkdir()
    dt.mkdir()

    # Only minimal price snapshot; event_study.json, calibration.json, timetable.json, journal.db ALL missing!
    write_snap(rt, "opportunities.json", {"coins": [{"symbol": "ETH", "price": 3200.0}]})
    fake_bars = [
        {"ts": 1700000000 + i * 3600, "open": 3100 + i * 2, "high": 3120 + i * 2, "low": 3080 + i * 2, "close": 3110 + i * 2, "volume": 50.0}
        for i in range(60)
    ]

    with patch("app.quant.fetch_binance_klines", return_value=fake_bars):
        q_missing = build_quant_context_and_gate(rt, "ETH", "long", data_dir=None)

    assert q_missing["eventStudyContext"]["available"] is False
    assert q_missing["eventStudyContext"]["matchedCatalysts"] == []
    assert q_missing["calibrationContext"]["available"] is False
    assert q_missing["calibrationContext"]["scoreInverted"] is False
    assert q_missing["calibrationContext"]["scoreInversionWarning"] is None
    assert q_missing["calibrationContext"]["hasV2Calibration"] is False
    assert q_missing["personalJournalContext"]["available"] is False
    assert q_missing["personalJournalContext"]["hasHistory"] is False
    assert q_missing["personalJournalContext"]["recentLessons"] == []
    assert build_offline_fallback_markdown(q_missing)

    # Empty journal.db (table exists, 0 rows) + non-inverted calibration.json WITH optional v2Calibration
    _seed_journal_db(dt / "journal.db", [])
    write_snap(
        rt,
        "calibration.json",
        {
            "available": True,
            "scoreEvalCount": 500,
            "onlineBuckets": [
                {"key": "lt60", "label": "<60", "count": 400, "winRatePct": 34.0, "netEvPct": -0.08},
                {"key": "70_84", "label": "70-84", "count": 100, "winRatePct": 48.0, "netEvPct": 0.25},
            ],
            "dimensionOnlineIc": [
                {"dimension": "市场趋势", "weight": 45, "onlineIc": 0.062, "sampleCount": 500, "statusNote": "有效"},
            ],
            "v2Calibration": {
                "available": True,
                "version": "v2.walkforward.1",
                "shadowOnly": True,
                "split": {"method": "chronological_70_30_walk_forward", "totalEvaluated": 500, "trainCount": 350, "oosCount": 150, "purgedOosCount": 110, "zeroLookahead": True},
                "weightFitting": {"v2Weights": {"市场趋势": 45, "聪明钱共识": 55, "关键位置": 0}},
                "metrics": {
                    "v1": {"trainIc": 0.01, "oosIc": 0.02, "trainBuckets": [{"key": "lt60"}] * 50},
                    "v2": {"trainIc": 0.07, "oosIc": 0.08, "oosBuckets": [{"key": "70_84"}] * 50},
                    "deltas": {"oosIcDelta": 0.06},
                },
                "inversionAlert": {"active": False, "v2InversionResolved": True, "oosV2SpreadPct": 0.45, "message": "V2 修复倒挂"},
            },
        },
    )

    with patch("app.quant.fetch_binance_klines", return_value=fake_bars):
        q_v2 = build_quant_context_and_gate(rt, "ETH", "long", data_dir=dt)

    assert q_v2["personalJournalContext"]["available"] is True
    assert q_v2["personalJournalContext"]["hasHistory"] is False
    assert q_v2["personalJournalContext"]["closedTrades"] == 0
    assert q_v2["calibrationContext"]["scoreInverted"] is False
    assert q_v2["calibrationContext"]["scoreInversionWarning"] is None
    assert q_v2["calibrationContext"]["hasV2Calibration"] is True
    assert q_v2["calibrationContext"]["v2Calibration"]["v2Weights"]["聪明钱共识"] == 55
    assert q_v2["calibrationContext"]["v2Calibration"]["metricsSummary"]["v2OosIc"] == 0.08
    assert "trainBuckets" not in json.dumps(q_v2["calibrationContext"]["v2Calibration"])
    fb_v2 = build_offline_fallback_markdown(q_v2)
    assert "聪明钱共识 55%" in fb_v2

    # Edge cases: hoursAway == 0.0 must still fire high-vol warning; open-only symbol must not format "NoneR"
    write_snap(
        rt,
        "timetable.json",
        {
            "available": True,
            "upcomingHighlights": [
                {
                    "eventId": "macro:cpi:now",
                    "title": "美国 CPI 公布瞬间",
                    "category": "CPI",
                    "swimlane": "macro",
                    "severity": "critical",
                    "hoursAway": 0.0,
                    "symbols": ["BTC", "ETH", "SPY"],
                }
            ],
        },
    )
    write_snap(
        rt,
        "event_study.json",
        {
            "available": True,
            "categories": [
                {
                    "category": "MACRO_CPI",
                    "label": "美国 CPI 通胀",
                    "sampleCount": 12,
                    "horizons": {"24h": {"avgRetPct": 0.25, "winRatePct": 58.3}},
                    "mfe24hAvgPct": 1.9,
                    "mae24hAvgPct": -1.7,
                    "volAmpRatio": 1.75,
                    "isCalibrated": True,
                }
            ],
        },
    )
    _seed_journal_db(
        dt / "journal.db",
        [{"id": "vt_open_eth", "symbol": "ETH", "side": "long", "status": "open", "rr_ratio": 2.2, "ts": 1700009000}],
    )
    with patch("app.quant.fetch_binance_klines", return_value=fake_bars):
        q_edge = build_quant_context_and_gate(rt, "ETH", "long", data_dir=dt)

    assert any("美国 CPI 公布瞬间" in w and "1.75x" in w for w in q_edge["accountWarnings"])
    edge_prompt = build_initial_user_prompt(q_edge, "")
    edge_fb = build_offline_fallback_markdown(q_edge)
    assert "NoneR" not in edge_prompt
    assert "均R —" in edge_prompt
    assert "NoneR" not in edge_fb
    assert "—%" not in edge_fb


