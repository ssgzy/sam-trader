from __future__ import annotations

import hashlib
import importlib.util
import json
import sqlite3
import tempfile
import time
import unittest
from pathlib import Path

from fastapi.testclient import TestClient

from app.calibration_v2 import (
    DIMENSIONS,
    V1_WEIGHTS,
    compute_v2_calibration,
    fit_v2_weights,
    open_ro_calib,
    project_v2_shadow_portfolio,
    score_v2_from_parts,
)
from app.main import create_app


def _load_export_snapshots():
    script_path = Path(__file__).resolve().parent.parent / "bin" / "export_snapshots.py"
    spec = importlib.util.spec_from_file_location("export_snapshots_mod", script_path)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _create_calib_db(db_path: Path, rows: list[dict]) -> None:
    con = sqlite3.connect(str(db_path))
    try:
        con.execute(
            """
            CREATE TABLE score_log(
                ts INTEGER, coin TEXT, dir TEXT, total REAL, parts TEXT,
                price REAL, regime REAL, why TEXT, PRIMARY KEY(ts, coin, dir)
            )
            """
        )
        con.execute(
            """
            CREATE TABLE score_eval(
                ts INTEGER, coin TEXT, dir TEXT, total REAL, ret REAL,
                label TEXT, PRIMARY KEY(ts, coin, dir)
            )
            """
        )
        for r in rows:
            con.execute(
                "INSERT INTO score_log VALUES(?,?,?,?,?,?,?,?)",
                (
                    int(r["ts"]),
                    r["coin"],
                    r["dir"],
                    float(r["total"]),
                    json.dumps(r["parts"], ensure_ascii=False),
                    float(r.get("price", 100.0)),
                    float(r.get("regime", -10.0)),
                    str(r.get("why", "")),
                ),
            )
            if r.get("ret") is not None:
                con.execute(
                    "INSERT INTO score_eval VALUES(?,?,?,?,?,?)",
                    (
                        int(r["ts"]),
                        r["coin"],
                        r["dir"],
                        float(r["total"]),
                        float(r["ret"]),
                        str(r.get("label", "win" if float(r["ret"]) > 0 else "loss")),
                    ),
                )
        con.commit()
    finally:
        con.close()


def _build_inverted_dataset(n: int = 100, start_ts: int = 1796000000) -> list[dict]:
    """Synthetic dataset where Trend + Consensus predict wins, Key Level + Flow predict losses,
    and V1 score is inverted (>=70 loses, <60 wins)."""
    rows = []
    coins = ("BTC", "ETH", "SOL", "DOGE")
    for i in range(n):
        ts = start_ts + i * 3600
        coin = coins[i % len(coins)]
        is_winner = (i % 3 == 0)
        if is_winner:
            parts = {
                "市场趋势": 26,
                "聪明钱共识": 16,
                "衍生品": 10,
                "关键位置": 0,
                "量能资金流": 0,
                "消息面": 5,
            }
            v1_total = 55.0
            why = "趋势方向与持仓同向且 OI 配合；2 个鲸鱼同向持有；盈亏比仅 1:0.7，空间已被消化"
            ret = 2.4
            label = "win"
        elif i % 3 == 1:
            parts = {
                "市场趋势": 10,
                "聪明钱共识": 0,
                "衍生品": 24,
                "关键位置": 8,
                "量能资金流": 12,
                "消息面": 10,
            }
            v1_total = 74.0
            why = "价格在 24h 区间 85% 分位，接近压力"
            ret = -1.2
            label = "loss"
        else:
            parts = {
                "市场趋势": 3,
                "聪明钱共识": 0,
                "衍生品": 10,
                "关键位置": 5,
                "量能资金流": 9,
                "消息面": 0,
            }
            v1_total = 32.0
            why = ""
            ret = -1.2
            label = "loss"
        rows.append(
            {
                "ts": ts,
                "coin": coin,
                "dir": "short",
                "total": v1_total,
                "parts": parts,
                "price": 100.0 + (i % 10),
                "regime": -12.0,
                "why": why,
                "ret": ret,
                "label": label,
            }
        )
    return rows


class CalibrationV2Tests(unittest.TestCase):
    def test_walk_forward_zero_lookahead_leakage(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            base_rows = _build_inverted_dataset(n=100)
            db_a = tmp_path / "calib_a.db"
            _create_calib_db(db_a, base_rows)

            # Mutate ONLY OOS returns (last 30 rows) completely opposite to prove zero lookahead leakage
            mutated_rows = [dict(r) for r in base_rows]
            for r in mutated_rows[70:]:
                r["ret"] = -float(r["ret"])
                r["label"] = "win" if r["ret"] > 0 else "loss"
            db_b = tmp_path / "calib_b.db"
            _create_calib_db(db_b, mutated_rows)

            cal_a = compute_v2_calibration(db_a)
            cal_b = compute_v2_calibration(db_b)

            self.assertTrue(cal_a["available"])
            self.assertEqual(cal_a["split"]["trainCount"], 70)
            self.assertEqual(cal_a["split"]["oosCount"], 30)
            self.assertTrue(cal_a["split"]["zeroLookahead"])
            self.assertLess(cal_a["split"]["purgedOosCount"], cal_a["split"]["oosCount"])

            # Zero lookahead proof: training ICs and fitted V2 weights MUST be bit-for-bit identical
            self.assertEqual(cal_a["weightFitting"]["v2Weights"], cal_b["weightFitting"]["v2Weights"])
            self.assertEqual(cal_a["metrics"]["v2"]["trainIc"], cal_b["metrics"]["v2"]["trainIc"])
            self.assertNotEqual(cal_a["metrics"]["v2"]["oosIc"], cal_b["metrics"]["v2"]["oosIc"])

            w2 = cal_a["weightFitting"]["v2Weights"]
            self.assertEqual(sum(w2.values()), 100)
            self.assertEqual(w2["关键位置"], 0)
            self.assertEqual(w2["量能资金流"], 0)
            self.assertGreater(w2["市场趋势"], 0)
            self.assertGreater(w2["聪明钱共识"], 0)
            self.assertTrue(all(0 <= v <= 55 for v in w2.values()))
            self.assertGreater(cal_a["metrics"]["v2"]["oosIc"], cal_a["metrics"]["v1"]["oosIc"])

    def test_inversion_alert_triggers_and_clears(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            db_inv = tmp_path / "inv.db"
            _create_calib_db(db_inv, _build_inverted_dataset(n=100))
            cal_inv = compute_v2_calibration(db_inv)
            alert = cal_inv["inversionAlert"]
            self.assertTrue(alert["active"])
            self.assertEqual(alert["severity"], "critical")
            self.assertLess(alert["v1Gte70NetEvPct"], alert["v1Lt60NetEvPct"])
            self.assertLess(alert["v1SpreadPct"], 0)
            self.assertGreater(alert["v2SpreadPct"], 0)
            self.assertTrue(alert["v2InversionResolved"])
            self.assertGreater(alert["oosV2SpreadPct"], 0)
            neg_dims = {d["dimension"] for d in alert["negativeIcDimensions"]}
            self.assertIn("关键位置", neg_dims)
            self.assertIn("量能资金流", neg_dims)

            healthy_rows = []
            start_ts = 1796000000
            for i in range(60):
                high = (i % 2 == 0)
                healthy_rows.append(
                    {
                        "ts": start_ts + i * 3600,
                        "coin": "BTC",
                        "dir": "long",
                        "total": 78.0 if high else 40.0,
                        "parts": {
                            "市场趋势": 26 if high else 3,
                            "聪明钱共识": 16 if high else 0,
                            "衍生品": 18 if high else 5,
                            "关键位置": 8 if high else 0,
                            "量能资金流": 10 if high else 0,
                            "消息面": 0,
                        },
                        "price": 50000.0,
                        "ret": 2.4 if high else -1.2,
                        "label": "win" if high else "loss",
                    }
                )
            db_ok = tmp_path / "healthy.db"
            _create_calib_db(db_ok, healthy_rows)
            cal_ok = compute_v2_calibration(db_ok)
            self.assertFalse(cal_ok["inversionAlert"]["active"])
            self.assertEqual(cal_ok["inversionAlert"]["severity"], "none")

    def test_shadow_portfolio_dedup_cooldown_and_triple_barrier_clamp(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            rows = _build_inverted_dataset(n=60, start_ts=1796000000)
            last_eval_ts = rows[-1]["ts"]
            base_ts = last_eval_ts + 48 * 3600
            high_v2_parts = {
                "市场趋势": 26,
                "聪明钱共识": 16,
                "衍生品": 0,
                "关键位置": 0,
                "量能资金流": 0,
                "消息面": 0,
            }
            # 1) BTC long at base_ts (+8% live -> clamped to +2.4% TP -> net +2.28% / +$22.80)
            rows.append(
                {
                    "ts": base_ts,
                    "coin": "BTC",
                    "dir": "long",
                    "total": 55.0,
                    "parts": high_v2_parts,
                    "price": 100.0,
                    "ret": None,
                }
            )
            # 2) BTC long 4h later -> deduplicated by 12h per-(coin, dir) cooldown
            rows.append(
                {
                    "ts": base_ts + 4 * 3600,
                    "coin": "BTC",
                    "dir": "long",
                    "total": 55.0,
                    "parts": high_v2_parts,
                    "price": 101.0,
                    "ret": None,
                }
            )
            # 3) BTC short 13h later -> blocked by max 1 open per coin (24h window)
            rows.append(
                {
                    "ts": base_ts + 13 * 3600,
                    "coin": "BTC",
                    "dir": "short",
                    "total": 55.0,
                    "parts": high_v2_parts,
                    "price": 102.0,
                    "ret": None,
                }
            )
            # 4) ETH long at base_ts (-6% live -> clamped to -1.2% SL -> net -1.32% / -$13.20)
            rows.append(
                {
                    "ts": base_ts + 60,
                    "coin": "ETH",
                    "dir": "long",
                    "total": 55.0,
                    "parts": high_v2_parts,
                    "price": 100.0,
                    "ret": None,
                }
            )

            db_path = tmp_path / "shadow.db"
            _create_calib_db(db_path, rows)

            cal = compute_v2_calibration(db_path)
            live_prices = {"BTC": 108.0, "ETH": 94.0}
            now_ts = base_ts + 6 * 3600
            v2_sh = project_v2_shadow_portfolio(
                db_path, live_prices, v2_calibration=cal, now_timestamp=now_ts
            )

            self.assertTrue(v2_sh["available"])
            self.assertTrue(v2_sh["shadowOnly"])

            open_trades = [t for t in v2_sh["trades"] if t["status"] == "open"]
            self.assertEqual(len(open_trades), 2)
            by_coin = {t["coin"]: t for t in open_trades}

            self.assertEqual(by_coin["BTC"]["barrierState"], "tp_touched")
            self.assertEqual(by_coin["BTC"]["spotRetPct"], 8.0)
            self.assertEqual(by_coin["BTC"]["rawRetPct"], 2.4)
            self.assertEqual(by_coin["BTC"]["netRetPct"], 2.28)
            self.assertEqual(by_coin["BTC"]["pnlUsd"], 22.8)
            self.assertEqual(by_coin["BTC"]["split"], "out_of_sample")

            self.assertEqual(by_coin["ETH"]["barrierState"], "sl_touched")
            self.assertEqual(by_coin["ETH"]["spotRetPct"], -6.0)
            self.assertEqual(by_coin["ETH"]["rawRetPct"], -1.2)
            self.assertEqual(by_coin["ETH"]["netRetPct"], -1.32)
            self.assertEqual(by_coin["ETH"]["pnlUsd"], -13.2)

            s = v2_sh["summary"]
            self.assertEqual(s["startingEquityUsd"], 10000.0)
            self.assertEqual(s["unrealizedPnlUsd"], round(22.8 - 13.2, 2))
            self.assertEqual(s["currentEquityUsd"], round(10000.0 + s["realizedPnlUsd"] + s["unrealizedPnlUsd"], 2))
            self.assertEqual(v2_sh["oosSummary"]["openTrades"], 2)
            self.assertEqual(v2_sh["comparison"]["oosV2CurrentEquityUsd"], v2_sh["oosSummary"]["currentEquityUsd"])

    def test_weight_fitting_edge_cases_and_bounds(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            single_pos_rows = [
                {
                    "parts": {
                        "市场趋势": 26 if i % 2 == 0 else 3,
                        "聪明钱共识": 0,
                        "衍生品": 5 if i % 2 == 0 else 20,
                        "关键位置": 0 if i % 2 == 0 else 8,
                        "量能资金流": 0,
                        "消息面": 0,
                    },
                    "ret": 2.4 if i % 2 == 0 else -1.2,
                }
                for i in range(40)
            ]
            w_single, ics_single, fb_single = fit_v2_weights(single_pos_rows)
            self.assertFalse(fb_single)
            self.assertEqual(sum(w_single.values()), 100)
            self.assertEqual(w_single["市场趋势"], 100)
            self.assertEqual(w_single["衍生品"], 0)
            self.assertEqual(w_single["关键位置"], 0)
            self.assertIsNotNone(ics_single["市场趋势"])
            self.assertGreater(ics_single["市场趋势"], 0)

            all_neg_rows = [
                {
                    "parts": {d: (V1_WEIGHTS[d] if i % 2 == 0 else 0) for d in DIMENSIONS},
                    "ret": -1.2 if i % 2 == 0 else 2.4,
                }
                for i in range(40)
            ]
            w_fb, _, fb_flag = fit_v2_weights(all_neg_rows)
            self.assertTrue(fb_flag)
            self.assertEqual(w_fb, V1_WEIGHTS)
            self.assertEqual(sum(w_fb.values()), 100)

            self.assertEqual(score_v2_from_parts({d: 999.0 for d in DIMENSIONS}, V1_WEIGHTS), 100.0)
            self.assertEqual(score_v2_from_parts({d: -5.0 for d in DIMENSIONS}, V1_WEIGHTS), 0.0)

            missing_cal = compute_v2_calibration(tmp_path / "does_not_exist.db")
            self.assertFalse(missing_cal["available"])
            self.assertFalse(missing_cal["inversionAlert"]["active"])

            tiny_db = tmp_path / "tiny.db"
            _create_calib_db(tiny_db, _build_inverted_dataset(n=10))
            tiny_cal = compute_v2_calibration(tiny_db)
            self.assertFalse(tiny_cal["available"])
            self.assertEqual(tiny_cal["reason"], "insufficient_samples")
            tiny_sh = project_v2_shadow_portfolio(tiny_db, {})
            self.assertFalse(tiny_sh["available"])

    def test_readonly_pragma_never_mutates_calib_db(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "ro_test.db"
            _create_calib_db(db_path, _build_inverted_dataset(n=50))
            before_hash = hashlib.sha256(db_path.read_bytes()).hexdigest()

            con = open_ro_calib(db_path)
            self.assertIsNotNone(con)
            try:
                with self.assertRaises(sqlite3.OperationalError):
                    con.execute("INSERT INTO score_log VALUES(1,'BTC','long',50,'{}',100,0,'')")
            finally:
                con.close()

            cal = compute_v2_calibration(db_path)
            sh = project_v2_shadow_portfolio(db_path, {"BTC": 100.0}, v2_calibration=cal)
            self.assertTrue(cal["available"])
            self.assertTrue(sh["available"])
            after_hash = hashlib.sha256(db_path.read_bytes()).hexdigest()
            self.assertEqual(before_hash, after_hash)

    def test_exporter_and_fastapi_read_only_contract(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            sm_root = tmp_path / "sm"
            sm_root.mkdir()
            _create_calib_db(sm_root / "calib.db", _build_inverted_dataset(n=80))

            exporter = _load_export_snapshots()
            cal_data = exporter.export_calibration_analytics(sm_root)
            shadow_data = exporter.export_shadow_portfolio(
                sm_root,
                {"BTC": 105.0, "ETH": 105.0, "SOL": 105.0, "DOGE": 105.0},
                v2_calibration=cal_data["v2Calibration"],
            )

            self.assertTrue(cal_data["v2Calibration"]["available"])
            self.assertTrue(cal_data["inversionAlert"]["active"])
            self.assertTrue(shadow_data["v2Shadow"]["available"])
            self.assertEqual(
                shadow_data["v2Shadow"]["comparison"]["v1CurrentEquityUsd"],
                shadow_data["summary"]["currentEquityUsd"],
            )

            runtime_dir = tmp_path / "runtime"
            runtime_dir.mkdir()
            meta = {"generatedAt": "2026-12-15T14:00:00Z", "generatedTs": time.time(), "asOf": "2026-12-15T14:00:00Z"}
            (runtime_dir / "health.json").write_text(json.dumps({"meta": meta, "data": {"overall": "healthy"}}), encoding="utf-8")
            (runtime_dir / "overview.json").write_text(json.dumps({"meta": meta, "data": {"timeline": []}}), encoding="utf-8")
            (runtime_dir / "calibration.json").write_text(json.dumps({"meta": meta, "data": cal_data}), encoding="utf-8")
            (runtime_dir / "shadow_portfolio.json").write_text(json.dumps({"meta": meta, "data": shadow_data}), encoding="utf-8")

            client = TestClient(create_app(runtime_dir=runtime_dir, max_stale_seconds=300), base_url="http://localhost")

            r_cal = client.get("/api/smart-money/calibration")
            self.assertEqual(r_cal.status_code, 200)
            body_cal = r_cal.json()
            self.assertFalse(body_cal["safety"]["orderEndpointsExposed"])
            self.assertFalse(body_cal["actionable"])
            self.assertTrue(body_cal["data"]["v2Calibration"]["available"])
            self.assertTrue(body_cal["data"]["inversionAlert"]["active"])
            self.assertEqual(sum(body_cal["data"]["v2Calibration"]["weightFitting"]["v2Weights"].values()), 100)

            r_sh = client.get("/api/smart-money/shadow-portfolio")
            self.assertEqual(r_sh.status_code, 200)
            body_sh = r_sh.json()
            self.assertFalse(body_sh["safety"]["orderEndpointsExposed"])
            self.assertFalse(body_sh["actionable"])
            self.assertTrue(body_sh["data"]["v2Shadow"]["available"])
            self.assertTrue(body_sh["data"]["v2Shadow"]["shadowOnly"])
            self.assertIsNotNone(body_sh["data"]["v2Shadow"]["comparison"]["equityDeltaUsd"])

            for method in ("post", "put", "delete", "patch"):
                self.assertEqual(getattr(client, method)("/api/smart-money/calibration").status_code, 405)
                self.assertEqual(getattr(client, method)("/api/smart-money/shadow-portfolio").status_code, 405)

            # Graceful defaults when legacy snapshots omit v2 fields
            legacy_dir = tmp_path / "legacy_runtime"
            legacy_dir.mkdir()
            (legacy_dir / "calibration.json").write_text(
                json.dumps({"meta": meta, "data": {"available": True, "scoreEvalCount": 100}}),
                encoding="utf-8",
            )
            (legacy_dir / "shadow_portfolio.json").write_text(
                json.dumps({"meta": meta, "data": {"available": True, "summary": {"totalTrades": 1}}}),
                encoding="utf-8",
            )
            legacy_client = TestClient(create_app(runtime_dir=legacy_dir, max_stale_seconds=300), base_url="http://localhost")
            self.assertFalse(legacy_client.get("/api/smart-money/calibration").json()["data"]["v2Calibration"]["available"])
            self.assertFalse(legacy_client.get("/api/smart-money/shadow-portfolio").json()["data"]["v2Shadow"]["available"])

    def test_sec_edgar_and_hkex_export_hooks_and_pit_guard(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            exporter = _load_export_snapshots()
            now_i = int(time.time())

            # Graceful fallback when sec_edgar.sqlite does not exist
            empty_sec, empty_ev, empty_ts = exporter.export_sec_edgar(tmp_path / "missing_sec.sqlite")
            self.assertFalse(empty_sec["available"])
            self.assertEqual(empty_ev, [])
            self.assertIsNone(empty_ts)

            # Build synthetic sec_edgar.sqlite matching exact data-lake schema
            sec_db = tmp_path / "sec_edgar.sqlite"
            con = sqlite3.connect(str(sec_db))
            try:
                con.executescript(
                    """
                    CREATE TABLE meta(k TEXT PRIMARY KEY, v TEXT);
                    CREATE TABLE sec_filings(
                        accession_number TEXT PRIMARY KEY, symbol TEXT, cik TEXT, company_name TEXT,
                        form TEXT, filing_date TEXT, acceptance_at TEXT, accepted_ts INTEGER,
                        report_date TEXT, items TEXT, primary_document TEXT, primary_doc_description TEXT,
                        event_type TEXT, importance TEXT, title TEXT, url TEXT, fetched_ts INTEGER
                    );
                    CREATE TABLE sec_fundamentals(
                        symbol TEXT, cik TEXT, metric_name TEXT, period_end TEXT, period_start TEXT,
                        fiscal_year INTEGER, fiscal_quarter INTEGER, form TEXT, accession_number TEXT,
                        filed_date TEXT, filed_at TEXT, filed_ts INTEGER, value REAL, unit TEXT,
                        currency TEXT, xbrl_tag TEXT, fetched_ts INTEGER,
                        PRIMARY KEY(symbol, metric_name, period_end)
                    );
                    CREATE TABLE sec_sync_state(
                        symbol TEXT PRIMARY KEY, cik TEXT, company_name TEXT, status TEXT,
                        filings_count INTEGER, fundamentals_count INTEGER, latest_filing_at TEXT,
                        latest_period_end TEXT, error_message TEXT, updated_ts INTEGER
                    );
                    """
                )
                con.execute("INSERT INTO meta VALUES('last_sync_ts', ?)", (str(now_i - 60),))
                con.execute("INSERT INTO meta VALUES('last_sync_at', '2026-12-15T14:30:00Z')")
                con.execute(
                    "INSERT INTO sec_sync_state VALUES(?,?,?,?,?,?,?,?,?,?)",
                    ("NVDA", "0001045810", "NVIDIA CORP", "ok", 2, 2, "2026-12-14T20:00:00Z", "2026-10-25", "", now_i - 60),
                )
                # Material 8-K, Form 4, plus a future-dated filing that MUST be filtered out by PIT guard
                con.execute(
                    "INSERT INTO sec_filings VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    ("0001-26-000001", "NVDA", "0001045810", "NVIDIA CORP", "8-K", "2026-12-14",
                     "2026-12-14T20:00:00Z", now_i - 3600, "2026-12-14", "7.01", "doc.htm", "8-K",
                     "sec_filing", "high", "NVDA SEC Form 8-K (Items 7.01)", "https://sec.gov/1", now_i - 60),
                )
                con.execute(
                    "INSERT INTO sec_filings VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    ("0001-26-000002", "NVDA", "0001045810", "NVIDIA CORP", "4", "2026-12-13",
                     "2026-12-13T18:00:00Z", now_i - 7200, "2026-12-12", "", "f4.xml", "FORM 4",
                     "insider_transaction", "medium", "NVDA SEC Form 4", "https://sec.gov/2", now_i - 60),
                )
                con.execute(
                    "INSERT INTO sec_filings VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    ("0001-26-999999", "NVDA", "0001045810", "NVIDIA CORP", "8-K", "2026-12-20",
                     "2026-12-20T20:00:00Z", now_i + 86400, "2026-12-20", "2.02", "future.htm", "8-K",
                     "earnings", "high", "FUTURE LEAK MUST NOT APPEAR", "https://sec.gov/future", now_i - 60),
                )
                # Fundamentals + future-dated row that MUST be filtered out
                con.execute(
                    "INSERT INTO sec_fundamentals VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    ("NVDA", "0001045810", "revenue", "2026-10-25", "2026-07-27", 2027, 3, "10-Q",
                     "0001-26-000001", "2026-12-09", "2026-12-09T21:41:29Z", now_i - 50000,
                     115844000000.0, "USD", "USD", "us-gaap:Revenues", now_i - 60),
                )
                con.execute(
                    "INSERT INTO sec_fundamentals VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    ("NVDA", "0001045810", "gross_margin", "2026-10-25", "2026-07-27", 2027, 3, "10-Q",
                     "0001-26-000001", "2026-12-09", "2026-12-09T21:41:29Z", now_i - 50000,
                     0.748213, "ratio", None, "us-gaap:GrossProfit/us-gaap:Revenues", now_i - 60),
                )
                con.execute(
                    "INSERT INTO sec_fundamentals VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    ("NVDA", "0001045810", "revenue", "2027-01-25", "2026-10-26", 2027, 4, "10-K",
                     "0001-26-999999", "2026-12-20", "2026-12-20T21:00:00Z", now_i + 86400,
                     999999999999.0, "USD", "USD", "us-gaap:Revenues", now_i - 60),
                )
                con.commit()
            finally:
                con.close()

            sec_data, sec_events, sec_ts = exporter.export_sec_edgar(sec_db)
            self.assertTrue(sec_data["available"])
            self.assertIsNotNone(sec_ts)
            # PIT guard: future filing and future fundamental excluded
            self.assertEqual(sec_data["summary"]["totalFilings"], 2)
            self.assertEqual(sec_data["summary"]["totalFundamentals"], 2)
            self.assertEqual(len(sec_data["filings"]), 2)
            self.assertEqual(sec_data["fundamentalsBySymbol"]["NVDA"]["latest"]["revenue"]["value"], 115844000000.0)
            self.assertEqual(sec_data["fundamentalsBySymbol"]["NVDA"]["latest"]["gross_margin"]["value"], 0.748213)
            ev_cats = {e["studyCategory"] for e in sec_events}
            self.assertEqual(ev_cats, {"SEC_8K", "SEC_FORM4"})
            self.assertTrue(all(e["swimlane"] == "us_equity" for e in sec_events))
            self.assertIn("sec:0001-26-000001:NVDA", {e["eventId"] for e in sec_events})

            # Build synthetic equities.db with US NVDA + HKEX 0700.HK + hkex_announcements
            eq_db = tmp_path / "equities.db"
            econ = sqlite3.connect(str(eq_db))
            try:
                econ.executescript(
                    """
                    CREATE TABLE meta(k TEXT PRIMARY KEY, v TEXT);
                    CREATE TABLE latest_quotes(
                        symbol TEXT PRIMARY KEY, name TEXT, exchange TEXT, currency TEXT,
                        sector_group TEXT, price REAL, change_1d_pct REAL
                    );
                    CREATE TABLE equity_metrics(
                        symbol TEXT PRIMARY KEY, price REAL, change_1d_pct REAL, change_5d_pct REAL,
                        change_20d_pct REAL, rsi_14 REAL, sma_20 REAL, sma_50 REAL,
                        volatility_20d_pct REAL, volume_ratio_20d REAL, rs_vs_spy_20d_pct REAL,
                        corr_btc_30d REAL, bar_count INTEGER, as_of_date TEXT
                    );
                    CREATE TABLE earnings_calendar(
                        symbol TEXT, report_date TEXT, session TEXT, company_name TEXT,
                        eps_forecast TEXT, market_cap_usd REAL, is_watchlist INTEGER
                    );
                    CREATE TABLE bars_1d(
                        symbol TEXT, bar_date TEXT, open REAL, high REAL, low REAL, close REAL, volume REAL
                    );
                    CREATE TABLE bars_1h(symbol TEXT, ts INTEGER, close REAL);
                    CREATE TABLE calendar_events(
                        event_id TEXT PRIMARY KEY, source TEXT, category TEXT, swimlane TEXT,
                        symbols_json TEXT, title TEXT, summary TEXT, occurred_at TEXT,
                        occurred_ts INTEGER, direction TEXT, severity TEXT,
                        lead_minutes INTEGER, decay_minutes INTEGER
                    );
                    CREATE TABLE hkex_announcements(
                        announcement_id TEXT PRIMARY KEY, symbol TEXT, company_name TEXT, title TEXT,
                        summary TEXT, url TEXT, published_ts INTEGER, published_at TEXT,
                        event_type TEXT, sentiment TEXT, importance TEXT, source TEXT, fetched_ts INTEGER
                    );
                    """
                )
                econ.execute("INSERT INTO meta VALUES('last_daily_ts', ?)", (str(now_i - 120),))
                econ.execute("INSERT INTO latest_quotes VALUES('NVDA','NVIDIA','US','USD','ai_semi',140.0,2.5)")
                econ.execute("INSERT INTO latest_quotes VALUES('0700.HK','Tencent','HKEX','HKD','hkex_tech',420.0,1.2)")
                econ.execute(
                    "INSERT INTO equity_metrics VALUES('NVDA',140.0,2.5,4.0,10.0,60.0,135.0,130.0,35.0,1.2,5.0,0.4,10,'2026-12-15')"
                )
                econ.execute(
                    "INSERT INTO equity_metrics VALUES('0700.HK',420.0,1.2,3.0,8.0,55.0,410.0,400.0,25.0,1.1,2.0,0.2,10,'2026-12-15')"
                )
                econ.execute("INSERT INTO bars_1d VALUES('0700.HK','2026-12-15',415.0,425.0,414.0,420.0,1000000)")
                econ.execute(
                    "INSERT INTO hkex_announcements VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    ("hk1", "0700.HK", "Tencent", "腾讯发布 AI 新进展", "摘要", "https://hk.example/1",
                     now_i - 1800, "2026-12-15T13:30:00Z", "hkex_announcement", "positive", "high", "yahoo_hk_rss", now_i - 60),
                )
                # Future-dated HKEX announcement must be filtered out
                econ.execute(
                    "INSERT INTO hkex_announcements VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    ("hk_future", "0700.HK", "Tencent", "FUTURE", "摘要", "https://hk.example/f",
                     now_i + 86400, "2026-12-16T13:30:00Z", "hkex_announcement", "neutral", "medium", "yahoo_hk_rss", now_i - 60),
                )
                econ.commit()
            finally:
                econ.close()

            wl_path = tmp_path / "watchlist.json"
            wl_path.write_text(
                json.dumps(
                    {
                        "groups": [
                            {"id": "ai_semi", "label": "AI / 半导体"},
                            {"id": "hkex_tech", "label": "港股科技 (HKEX)"},
                        ],
                        "symbols": [
                            {"symbol": "NVDA", "name": "NVIDIA Corp.", "group": "ai_semi"},
                            {"symbol": "0700.HK", "name": "Tencent Holdings", "group": "hkex_tech"},
                        ],
                    }
                ),
                encoding="utf-8",
            )

            eq_data, tt_data, ov_eq, _ = exporter.export_equities_and_timetable(
                eq_db, wl_path, sec_events, sec_data=sec_data
            )
            by_sym = {i["symbol"]: i for i in eq_data["items"]}
            self.assertEqual(by_sym["0700.HK"]["market"], "hk_equity")
            self.assertEqual(by_sym["0700.HK"]["exchange"], "HKEX")
            self.assertEqual(by_sym["0700.HK"]["currency"], "HKD")
            self.assertIsNone(by_sym["0700.HK"]["secFundamentals"])
            self.assertIsNotNone(by_sym["NVDA"]["secFundamentals"])
            self.assertEqual(by_sym["NVDA"]["secFundamentals"]["latest"]["revenue"]["value"], 115844000000.0)
            self.assertEqual(eq_data["hkexSummary"]["count"], 1)
            self.assertEqual(len(eq_data["hkexAnnouncements"]), 1)
            self.assertTrue(eq_data["secEdgar"]["available"])
            self.assertEqual(ov_eq["hkexSummary"]["count"], 1)

            tt_sources = {e["source"] for e in tt_data["events"]}
            self.assertIn("sec_edgar_public", tt_sources)
            self.assertIn("hkex_public", tt_sources)
            hk_ev = next(e for e in tt_data["events"] if e["source"] == "hkex_public")
            self.assertEqual(hk_ev["eventId"], "hkex:hk1:0700.HK")
            self.assertEqual(hk_ev["swimlane"], "us_equity")
            self.assertEqual(hk_ev["studyCategory"], "HKEX_EVENT")

            # FastAPI read-only endpoint contract for /api/smart-money/sec-edgar & /api/smart-money/equities
            runtime_dir = tmp_path / "runtime"
            runtime_dir.mkdir()
            meta = {"generatedAt": "2026-12-15T14:30:00Z", "generatedTs": time.time(), "asOf": "2026-12-15T14:30:00Z"}
            (runtime_dir / "health.json").write_text(json.dumps({"meta": meta, "data": {"overall": "healthy"}}), encoding="utf-8")
            (runtime_dir / "overview.json").write_text(json.dumps({"meta": meta, "data": {"timeline": []}}), encoding="utf-8")
            (runtime_dir / "equities.json").write_text(json.dumps({"meta": meta, "data": eq_data}), encoding="utf-8")

            client = TestClient(create_app(runtime_dir=runtime_dir, max_stale_seconds=300), base_url="http://localhost")
            # Missing sec_edgar.json -> graceful unavailable
            miss_sec = client.get("/api/smart-money/sec-edgar")
            self.assertEqual(miss_sec.status_code, 200)
            self.assertFalse(miss_sec.json()["data"]["available"])
            self.assertFalse(miss_sec.json()["safety"]["orderEndpointsExposed"])

            # Populated sec_edgar.json
            (runtime_dir / "sec_edgar.json").write_text(json.dumps({"meta": meta, "data": sec_data}), encoding="utf-8")
            r_sec = client.get("/api/smart-money/sec-edgar", params={"symbol": "NVDA", "form": "8-K"})
            self.assertEqual(r_sec.status_code, 200)
            body_sec = r_sec.json()
            self.assertFalse(body_sec["safety"]["orderEndpointsExposed"])
            self.assertFalse(body_sec["actionable"])
            self.assertEqual(len(body_sec["data"]["filings"]), 1)
            self.assertEqual(body_sec["data"]["filings"][0]["form"], "8-K")
            self.assertIn("NVDA", body_sec["data"]["fundamentalsBySymbol"])

            r_hk = client.get("/api/smart-money/equities", params={"group": "hkex_tech", "symbol": "0700.HK"})
            self.assertEqual(r_hk.status_code, 200)
            self.assertEqual(len(r_hk.json()["data"]["items"]), 1)
            self.assertEqual(len(r_hk.json()["data"]["hkexAnnouncements"]), 1)
            self.assertEqual(len(r_hk.json()["data"]["secEdgar"]["recentFilings"]), 0)

            for method in ("post", "put", "delete", "patch"):
                self.assertEqual(getattr(client, method)("/api/smart-money/sec-edgar").status_code, 405)


if __name__ == "__main__":
    unittest.main()
