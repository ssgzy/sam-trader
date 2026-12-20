from __future__ import annotations

import json
import sqlite3
import sys
import time
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[1]
if str(_ROOT / "bin") not in sys.path:
    sys.path.insert(0, str(_ROOT / "bin"))

import export_hermes_workstreams as ehw
import export_snapshots as es


def _create_wallets_db(path: Path, with_indexes: bool = True) -> None:
    con = sqlite3.connect(str(path))
    con.executescript(
        """
        CREATE TABLE snapshots(ts INTEGER, addr TEXT, payload TEXT);
        CREATE TABLE fills(
            tid INTEGER PRIMARY KEY, addr TEXT, ts INTEGER, coin TEXT,
            dir TEXT, sz REAL, px REAL, pnl REAL, fee REAL
        );
        CREATE TABLE kv(k TEXT PRIMARY KEY, v TEXT);
        CREATE TABLE x_posts(key TEXT PRIMARY KEY, source TEXT, handle TEXT, ts INTEGER, text TEXT, url TEXT);
        CREATE TABLE ledger(hash TEXT PRIMARY KEY, addr TEXT, ts INTEGER, kind TEXT, usd REAL, token TEXT, dest TEXT);
        """
    )
    if with_indexes:
        con.execute("CREATE INDEX ix_snapshots_addr_ts ON snapshots(addr, ts)")
        con.execute("CREATE INDEX ix_fills_ts ON fills(ts)")
    now_s = int(time.time())
    now_ms = now_s * 1000
    snap1 = json.dumps(
        {
            "account_value": 5_000_000,
            "positions": {
                "BTC": {"szi": 20.0, "notional": 1_800_000, "entry": 90000, "upnl": 50000, "lev": 10, "liq": 81000, "roe": 12.5}
            },
        }
    )
    snap2 = json.dumps({"account_value": 120_000, "positions": {}})
    con.execute("INSERT INTO snapshots VALUES (?, ?, ?)", (now_s - 60, "0xaaa111", snap1))
    con.execute("INSERT INTO snapshots VALUES (?, ?, ?)", (now_s - 3600, "0xbbb222", snap2))
    con.execute("INSERT INTO kv VALUES (?, ?)", ("hl_last_ts:0xaaa111", str(now_ms - 600_000)))
    con.execute("INSERT INTO kv VALUES (?, ?)", ("hl_last_ts:0xbbb222", str((now_s - 40 * 86400) * 1000)))
    con.execute(
        "INSERT INTO fills VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (1001, "0xaaa111", now_ms - 600_000, "BTC", "Open Long", 3.0, 90000.0, 0.0, 12.0),
    )
    con.execute(
        "INSERT INTO fills VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (1002, "0xaaa111", now_ms - 300_000, "ETH", "Close Short", 10.0, 3000.0, 22000.0, 5.0),
    )
    con.execute(
        "INSERT INTO x_posts VALUES (?, ?, ?, ?, ?, ?)",
        ("k1", "ViralTraderX", "viralx", now_s - 120, "Long $BTC breakout looking clean", "https://example.com/1"),
    )
    con.execute(
        "INSERT INTO x_posts VALUES (?, ?, ?, ?, ?, ?)",
        ("k2", "Lookonchain", "lookonchain", now_s - 240, "Whale deposited 500 BTC", "https://example.com/2"),
    )
    con.commit()
    con.close()


def _create_aoying_db(path: Path, with_indexes: bool = True) -> None:
    con = sqlite3.connect(str(path))
    con.executescript(
        """
        CREATE TABLE snapshots(ts INTEGER, kind TEXT, payload TEXT);
        CREATE TABLE posts(id TEXT PRIMARY KEY, posted_at TEXT, text TEXT, url TEXT, media TEXT, first_seen INTEGER);
        CREATE TABLE kv(k TEXT PRIMARY KEY, v TEXT);
        CREATE TABLE okx_closes(sub_pos_id TEXT PRIMARY KEY, code TEXT, inst_id TEXT, close_time INTEGER, pnl REAL, pnl_ratio REAL);
        """
    )
    if with_indexes:
        con.execute("CREATE INDEX ix_snapshots_kind_ts ON snapshots(kind, ts)")
    now_s = int(time.time())
    primary_payload = {
        "ts": now_s - 60,
        "portfolio_id": "5075281354358777856",
        "nickname": "熬鹰资本",
        "badge": "CHAMPION",
        "aum": 3_000_000,
        "copy_aum": 2_200_000,
        "margin": 600_000,
        "copier_pnl_total": 8_000_000,
        "slots_now": 1000,
        "slots_max": 1000,
        "total_copy": 2000,
        "position_show": False,
        "sharpe": 1.2,
        "perf7": {"roi": 12.5, "pnl": 100000, "mdd": 8.0, "winRate": 60.0},
        "perf30": {"roi": 35.0, "pnl": 400000, "mdd": 15.0, "winRate": 64.0},
        "alloc": {"ETH": 70.0, "BTC": 30.0},
    }
    second_payload = {
        "ts": now_s - 30,
        "portfolio_id": "9999999999999999999",
        "nickname": "AlphaLeadBN",
        "badge": "TOP",
        "status": "ACTIVE",
        "last_trade_time": (now_s - 120) * 1000,
        "aum": 1_500_000,
        "copy_aum": 1_100_000,
        "margin": 350_000,
        "copier_pnl_total": 500_000,
        "slots_now": 250,
        "slots_max": 500,
        "total_copy": 600,
        "position_show": True,
        "sharpe": 2.4,
        "perf7": {"roi": 8.2, "pnl": 45000, "mdd": 3.2, "winRate": 75.0},
        "perf30": {"roi": 28.4, "pnl": 180000, "mdd": 9.1, "winRate": 71.0},
        "alloc": {"BTC": 100.0},
        "positions": [
            {
                "symbol": "BTCUSDT",
                "positionSide": "long",
                "positionAmount": 2.5,
                "entryPrice": 90000,
                "markPrice": 92000,
                "unrealizedProfit": 5000,
                "leverage": 10,
                "notionalValue": 230000,
                "collateral": 23000,
                "isolated": False,
            }
        ],
    }
    con.execute("INSERT INTO snapshots VALUES (?, ?, ?)", (now_s - 120, "binance", json.dumps(primary_payload)))
    con.execute("INSERT INTO snapshots VALUES (?, ?, ?)", (now_s - 60, "binance", json.dumps(primary_payload)))
    con.execute("INSERT INTO snapshots VALUES (?, ?, ?)", (now_s - 30, "binance:9999999999999999999", json.dumps(second_payload)))
    okx_pos = [
        {
            "instId": "BTC-USDT-SWAP",
            "posSide": "long",
            "lever": 5,
            "margin": 12000,
            "openAvgPx": 90000,
            "markPx": 91000,
            "upl": 650,
            "uplRatio": 0.054,
            "openTime": (now_s - 3600) * 1000,
        }
    ]
    con.execute("INSERT INTO snapshots VALUES (?, ?, ?)", (now_s - 45, "okx:OKX1", json.dumps(okx_pos)))
    for i in range(75):
        con.execute(
            "INSERT INTO okx_closes VALUES (?, ?, ?, ?, ?, ?)",
            (f"c{i}", "OKX1", "ETH-USDT-SWAP", (now_s - i * 600) * 1000, 450.0, 0.08),
        )
    con.commit()
    con.close()


def test_export_whales_expanded_schema_and_cache(tmp_path: Path):
    for with_idx in (True, False):
        sub = tmp_path / f"idx_{with_idx}"
        sub.mkdir()
        _create_wallets_db(sub / "wallets.db", with_indexes=with_idx)
        cfg = {
            "hl_wallets": [
                {
                    "alias": "FamousWhale",
                    "addr": "0xaaa111",
                    "role": "知名交易员",
                    "category": "famous_trader",
                    "tags": ["趋势", "实名"],
                    "x_handle": "@famous_trader",
                    "source": "leaderboard",
                    "mode": "normal",
                },
                {
                    "alias": "DormantOne",
                    "addr": "0xbbb222",
                    "role": "中长线",
                    "mode": "wake",
                },
            ]
        }
        cache: dict = {}
        data1, ev1, _ = es.export_whales(sub, cfg, cache=cache)
        data2, ev2, _ = es.export_whales(sub, cfg, cache=cache)

        assert data1["available"] is True
        assert data1["summary"]["totalCount"] == 2
        assert data1["summary"]["recentActive7dCount"] == 1
        assert data1["summary"]["wakeCount"] == 1
        assert data1["summary"]["categoryCounts"]["famous_trader"] == 1
        w0 = data1["whales"][0]
        assert w0["alias"] == "FamousWhale"
        assert w0["category"] == "famous_trader"
        assert w0["tags"] == ["趋势", "实名"]
        assert w0["xHandle"] == "famous_trader"
        assert w0["activityStatus"] == "active"
        assert w0["lastFillAt"] is not None
        assert len(ev1) == 2
        assert len(data2["recentFills"]) == len(data1["recentFills"]) == 2
        assert len(ev2) == len(ev1)


def test_export_traders_multi_binance_and_okx_closes_cap(tmp_path: Path):
    for with_idx in (True, False):
        sub = tmp_path / f"tr_{with_idx}"
        sub.mkdir()
        _create_aoying_db(sub / "aoying.db", with_indexes=with_idx)
        cfg = {
            "nickname": "熬鹰资本",
            "binance_portfolio_id": "5075281354358777856",
            "binance_watchlist": [
                {
                    "portfolio_id": "5075281354358777856",
                    "alias": "熬鹰资本",
                    "primary": True,
                    "category": "famous_trader",
                    "tags": ["主线"],
                },
                {
                    "portfolio_id": "9999999999999999999",
                    "alias": "AlphaLead",
                    "category": "binance_lead",
                    "tags": ["低回撤", "公开持仓"],
                },
            ],
            "okx_watchlist": [
                {"code": "OKX1", "alias": "OkxPro", "category": "copy_trader", "tags": ["高胜率"]},
            ],
        }
        cache: dict = {}
        data, events, _ = es.export_traders(sub, cfg, cache=cache)
        assert data["available"] is True
        assert data["binanceLead"]["nickname"] == "熬鹰资本"
        assert len(data["binanceTraders"]) == 2
        assert data["binanceTraders"][0]["isPrimary"] is True
        second = data["binanceTraders"][1]
        assert second["portfolioId"] == "9999999999999999999"
        assert second["positionShow"] is True
        assert second["positionCount"] == 1
        assert second["positions"][0]["symbol"] == "BTCUSDT"
        assert second["positions"][0]["positionSide"] == "long"
        assert data["summary"]["binanceCount"] == 2
        assert data["summary"]["binanceWithPositions"] == 1
        assert data["summary"]["okxCount"] == 1
        assert data["summary"]["okxWithPositions"] == 1
        assert len(data["recentCloses"]) == 75
        assert len(events) == 60


def test_export_intel_viral_trader_badges(tmp_path: Path):
    _create_wallets_db(tmp_path / "wallets.db", with_indexes=True)
    cfg = {
        "x_sources": [
            {"name": "ViralTraderX", "handle": "viralx", "category": "viral_trader", "tags": ["宏观", "网红"]},
            {"name": "Lookonchain", "handle": "lookonchain", "category": "onchain_intel", "tags": ["链上"]},
        ],
        "x_render": {"urgent_keywords": ["hack"]},
    }
    data, _, _ = es.export_intel(tmp_path, tmp_path / "missing_tg.sqlite", cfg)
    assert data["summary"]["viralTraderItems"] == 1
    by_src = {i["source"]: i for i in data["items"]}
    assert by_src["ViralTraderX"]["sourceCategory"] == "viral_trader"
    assert by_src["ViralTraderX"]["sourceTags"] == ["宏观", "网红"]
    assert by_src["Lookonchain"]["sourceCategory"] == "onchain_intel"


def test_export_tape_pool_incremental_volume_cache(tmp_path: Path):
    db = tmp_path / "tape.db"
    con = sqlite3.connect(str(db))
    con.executescript(
        """
        CREATE TABLE trades(tid INTEGER PRIMARY KEY, coin TEXT, ts INTEGER, px REAL, sz REAL, notional REAL, buyer TEXT, seller TEXT);
        CREATE INDEX ix_trades_ts ON trades(ts);
        CREATE TABLE seen(addr TEXT PRIMARY KEY, notional REAL, n INTEGER, nbuy INTEGER, coins TEXT, first_ts INTEGER, last_ts INTEGER, max_notional REAL);
        CREATE TABLE flow(id INTEGER PRIMARY KEY AUTOINCREMENT, ts INTEGER, coin TEXT, px REAL, sz REAL, notional REAL, whale TEXT, alias TEXT, side TEXT, cpty TEXT);
        CREATE TABLE kv(k TEXT PRIMARY KEY, v TEXT);
        """
    )
    now_s = int(time.time())
    con.execute("INSERT INTO trades VALUES (1, 'BTC', ?, 90000, 1, 90000, 'a', 'b')", (now_s - 300,))
    con.execute("INSERT INTO trades VALUES (2, 'BTC', ?, 90000, 2, 180000, 'a', 'b')", (now_s - 5,))
    con.commit()
    con.close()

    cache: dict = {}
    d1, _ = es.export_tape_pool(tmp_path, cache=cache)
    assert d1["stats"]["totalVolumeUsd"] == 270000.0
    assert "tape_vol" in cache

    # Insert a brand-new trade after cached base cutoff and verify incremental cache matches exact sum
    con = sqlite3.connect(str(db))
    con.execute("INSERT INTO trades VALUES (3, 'ETH', ?, 3000, 10, 30000, 'a', 'b')", (now_s,))
    con.commit()
    con.close()

    d2, _ = es.export_tape_pool(tmp_path, cache=cache)
    assert d2["stats"]["tradeCount"] == 3
    assert d2["stats"]["totalVolumeUsd"] == 300000.0


def test_export_hermes_workstreams_metadata():
    assert "sam-sec-edgar.timer" in ehw.SAM_TIMER_META
    assert "港股" in ehw.SAM_TIMER_META["sam-equities-intraday.timer"][0]
    assert "港股" in ehw.SAM_TIMER_META["sam-equities-daily.timer"][0]
    cal = next(c for c in ehw.CRONTAB_CATALOG if c["id"] == "cron_calibrate")
    assert "4 小时" in cal["desc"]
    assert cal["max_age_min"] <= 360
