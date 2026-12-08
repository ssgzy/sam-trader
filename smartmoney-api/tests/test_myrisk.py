from __future__ import annotations

import importlib.util
import json
import time
import unittest
from pathlib import Path
import tempfile

from fastapi.testclient import TestClient

from app.main import create_app


def _load_exporter_module():
    script_path = Path(__file__).resolve().parent.parent / "bin" / "export_okx_myrisk.py"
    spec = importlib.util.spec_from_file_location("export_okx_myrisk", script_path)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class OkxMyRiskSimulatedTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.exporter = _load_exporter_module()

    def test_hedge_mode_partial_long_sl_never_masks_short_or_full_long(self) -> None:
        pos_rows = [
            {
                "instId": "BTC-USDT-SWAP",
                "posSide": "long",
                "pos": "10",
                "avgPx": "70000",
                "markPx": "69500",
                "liqPx": "56000",
                "lever": "100",
                "mgnMode": "cross",
                "notionalUsd": "6950",
                "upl": "-50",
            },
            {
                "instId": "BTC-USDT-SWAP",
                "posSide": "short",
                "pos": "10",
                "avgPx": "70000",
                "markPx": "69500",
                "liqPx": "83000",
                "lever": "100",
                "mgnMode": "cross",
                "notionalUsd": "6950",
                "upl": "50",
            },
        ]
        # Only 4 out of 10 LONG contracts have a closing sell stop-loss
        pending_algos = [
            {
                "algoId": "a1",
                "instId": "BTC-USDT-SWAP",
                "ordType": "conditional",
                "tdMode": "cross",
                "posSide": "long",
                "side": "sell",
                "sz": "4",
                "slTriggerPx": "68000",
            }
        ]
        positions, summary = self.exporter.evaluate_positions_and_stops(pos_rows, pending_algos, 1200.0)
        by_side = {p["side"]: p for p in positions}

        # LONG is only 40% covered -> partial (NOT full!)
        self.assertFalse(by_side["long"]["hasStopLossOrder"])
        self.assertEqual(by_side["long"]["stopLossState"], "partial")
        self.assertEqual(by_side["long"]["stopLossCoveragePct"], 40.0)
        self.assertEqual(by_side["long"]["stopLossPrices"], [68000.0])

        # SHORT has 0% coverage -> none (zero leak from LONG's SL!)
        self.assertFalse(by_side["short"]["hasStopLossOrder"])
        self.assertEqual(by_side["short"]["stopLossState"], "none")
        self.assertEqual(by_side["short"]["stopLossCoveragePct"], 0.0)
        self.assertEqual(by_side["short"]["stopLossPrices"], [])

        self.assertEqual(summary["nakedWithoutStopCount"], 2)
        self.assertEqual(summary["partialStopCount"], 1)
        self.assertEqual(summary["riskState"], "danger")

    def test_split_orders_and_deduplicated_close_fraction_full_coverage(self) -> None:
        pos_rows = [
            {
                "instId": "ETH-USDT-SWAP",
                "posSide": "long",
                "pos": "10",
                "avgPx": "3500",
                "markPx": "3550",
                "liqPx": "2900",
                "lever": "100",
                "mgnMode": "cross",
                "notionalUsd": "3550",
                "upl": "50",
            },
            {
                "instId": "SOL-USDT-SWAP",
                "posSide": "short",
                "pos": "25",
                "avgPx": "180",
                "markPx": "178",
                "liqPx": "215",
                "lever": "100",
                "mgnMode": "cross",
                "notionalUsd": "4450",
                "upl": "50",
                "closeOrderAlgo": [
                    {
                        "algoId": "sol-full-1",
                        "posSide": "short",
                        "closeFraction": "1",
                        "slTriggerPx": "186",
                    }
                ],
            },
        ]
        pending_algos = [
            # Split 4 + 6 = 10 contracts on ETH long
            {
                "algoId": "eth-1",
                "instId": "ETH-USDT-SWAP",
                "tdMode": "cross",
                "posSide": "long",
                "side": "sell",
                "sz": "4",
                "slTriggerPx": "3450",
            },
            {
                "algoId": "eth-2",
                "instId": "ETH-USDT-SWAP",
                "tdMode": "cross",
                "posSide": "long",
                "side": "sell",
                "sz": "6",
                "slTriggerPx": "3420",
            },
            # Duplicate representation of sol-full-1 in orders-algo-pending (sz="" and closeFraction="1")
            {
                "algoId": "sol-full-1",
                "instId": "SOL-USDT-SWAP",
                "tdMode": "cross",
                "posSide": "short",
                "side": "buy",
                "sz": "",
                "closeFraction": "1",
                "slTriggerPx": "186",
            },
        ]
        positions, summary = self.exporter.evaluate_positions_and_stops(pos_rows, pending_algos, 5000.0)
        by_sym = {p["symbol"]: p for p in positions}

        self.assertTrue(by_sym["ETH"]["hasStopLossOrder"])
        self.assertEqual(by_sym["ETH"]["stopLossState"], "full")
        self.assertEqual(by_sym["ETH"]["stopLossCoveragePct"], 100.0)

        self.assertTrue(by_sym["SOL"]["hasStopLossOrder"])
        self.assertEqual(by_sym["SOL"]["stopLossState"], "full")
        self.assertEqual(by_sym["SOL"]["stopLossCoveredQty"], 25.0)
        self.assertEqual(by_sym["SOL"]["stopLossPrices"], [186.0])

        self.assertEqual(summary["nakedWithoutStopCount"], 0)

    def test_open_order_preset_sl_and_net_non_reduce_only_are_rejected(self) -> None:
        pos_rows = [
            {
                "instId": "BTC-USDT-SWAP",
                "posSide": "long",
                "pos": "5",
                "avgPx": "70000",
                "markPx": "70000",
                "lever": "100",
                "mgnMode": "cross",
                "notionalUsd": "3500",
            },
            {
                "instId": "DOGE-USDT-SWAP",
                "posSide": "net",
                "pos": "100",
                "avgPx": "0.25",
                "markPx": "0.25",
                "lever": "50",
                "mgnMode": "cross",
                "notionalUsd": "2500",
            },
        ]
        pending_algos = [
            # Open-long conditional order (side=buy, NOT closing side=sell!) carrying preset slTriggerPx
            {
                "algoId": "open-long-preset",
                "instId": "BTC-USDT-SWAP",
                "tdMode": "cross",
                "posSide": "long",
                "side": "buy",
                "sz": "5",
                "slTriggerPx": "67000",
            },
            # Isolated margin SL should not cover a cross margin position
            {
                "algoId": "wrong-mgn",
                "instId": "BTC-USDT-SWAP",
                "tdMode": "isolated",
                "posSide": "long",
                "side": "sell",
                "sz": "5",
                "slTriggerPx": "67000",
            },
            # Net mode sell order WITHOUT reduceOnly and WITHOUT closeFraction -> rejected
            {
                "algoId": "net-not-ro",
                "instId": "DOGE-USDT-SWAP",
                "tdMode": "cross",
                "posSide": "net",
                "side": "sell",
                "reduceOnly": "false",
                "sz": "100",
                "slTriggerPx": "0.22",
            },
        ]
        positions, summary = self.exporter.evaluate_positions_and_stops(pos_rows, pending_algos, 3000.0)
        for p in positions:
            self.assertFalse(p["hasStopLossOrder"])
            self.assertEqual(p["stopLossState"], "none")
        self.assertEqual(summary["nakedWithoutStopCount"], 2)

        # Now add a genuine reduceOnly=true net closing stop-loss for DOGE
        pending_algos.append(
            {
                "algoId": "net-ro-ok",
                "instId": "DOGE-USDT-SWAP",
                "tdMode": "cross",
                "posSide": "net",
                "side": "sell",
                "reduceOnly": "true",
                "sz": "100",
                "slTriggerPx": "0.23",
            }
        )
        positions2, summary2 = self.exporter.evaluate_positions_and_stops(pos_rows, pending_algos, 3000.0)
        doge = next(p for p in positions2 if p["symbol"] == "DOGE")
        self.assertTrue(doge["hasStopLossOrder"])
        self.assertEqual(doge["stopLossState"], "full")
        self.assertEqual(summary2["nakedWithoutStopCount"], 1)

    def test_algo_query_error_marks_unverified_not_protected(self) -> None:
        pos_rows = [
            {
                "instId": "BTC-USDT-SWAP",
                "posSide": "long",
                "pos": "2",
                "avgPx": "70000",
                "markPx": "70000",
                "lever": "100",
                "mgnMode": "cross",
                "notionalUsd": "1400",
            }
        ]
        positions, summary = self.exporter.evaluate_positions_and_stops(
            pos_rows, [], 1500.0, algo_query_errors=["oco timeout"]
        )
        self.assertFalse(positions[0]["hasStopLossOrder"])
        self.assertEqual(positions[0]["stopLossState"], "unverified")
        self.assertFalse(summary["algoOrdersVerified"])
        self.assertEqual(summary["nakedWithoutStopCount"], 1)
        self.assertEqual(summary["riskState"], "danger")

    def test_myrisk_api_uses_strict_90s_staleness_window(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            # 120s old: still fresh for 300s Smart Money endpoints, MUST be stale for 90s myrisk!
            payload = {
                "meta": {
                    "generatedAt": "2026-12-07T02:00:00Z",
                    "generatedTs": time.time() - 120.0,
                    "asOf": "2026-12-07T02:00:00Z",
                },
                "data": {
                    "available": True,
                    "configured": True,
                    "error": None,
                    "account": {"totalEquityUsd": 1188.0},
                    "summary": {"openPositionCount": 0},
                    "positions": [],
                },
            }
            (root / "myrisk.json").write_text(json.dumps(payload), encoding="utf-8")
            (root / "overview.json").write_text(json.dumps(payload), encoding="utf-8")

            client = TestClient(
                create_app(runtime_dir=root, max_stale_seconds=300, myrisk_max_stale_seconds=90),
                base_url="http://localhost",
            )
            ov = client.get("/api/smart-money/overview").json()
            self.assertFalse(ov["stale"])
            self.assertEqual(ov["sourceState"], "live")

            mr = client.get("/api/smart-money/myrisk").json()
            self.assertTrue(mr["stale"])
            self.assertEqual(mr["sourceState"], "stale")
            self.assertEqual(mr["freshness"]["maxAgeSeconds"], 90)

            pred_payload = {
                "meta": {"generatedAt": "2026-12-08T02:40:00Z", "generatedTs": time.time() - 5.0},
                "data": {
                    "available": True,
                    "dbAvailable": True,
                    "methodologyUpdatedAt": "2026-12-08T01:54:00Z",
                    "methodologyMarkdown": "# 熬鹰推理链",
                    "summary": {"totalCount": 2, "activeCount": 1, "settledValidCount": 1, "calibrationTarget": 30, "hitCount": 1, "missCount": 0, "invalidatedCount": 0, "needsDeepReviewCount": 0, "hitRatePct": 100.0, "avgRealizedEvPct": 4.2, "failStepBreakdown": []},
                    "items": [
                        {"id": 1, "coin": "BTC", "status": "active", "anchor": 48764.5, "expectDir": "short", "expectPx": 47000.0},
                        {"id": 2, "coin": "ETH", "status": "hit", "anchor": 3200.0, "expectDir": "long", "expectPx": 3500.0},
                    ],
                },
            }
            (root / "predictions.json").write_text(json.dumps(pred_payload), encoding="utf-8")
            pr = client.get("/api/smart-money/predictions?coin=BTC&status=open").json()
            self.assertEqual(pr["sourceState"], "live")
            self.assertEqual(len(pr["data"]["items"]), 1)
            self.assertEqual(pr["data"]["items"][0]["anchor"], 48764.5)


if __name__ == "__main__":
    unittest.main()
