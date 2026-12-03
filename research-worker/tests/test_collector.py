from __future__ import annotations

import hashlib
import json
import tempfile
import unittest
from datetime import UTC, datetime, timedelta
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from sam_research_worker.collector import (
    CollectorError,
    collect,
    validate_request_url,
)


NOW = datetime(2026, 8, 25, 2, 30, tzinfo=UTC)


def milliseconds(value: datetime) -> int:
    return int(value.timestamp() * 1000)


def raw_json(value):
    raw = json.dumps(value, sort_keys=True, separators=(",", ":")).encode()
    return value, raw


class FixtureFetcher:
    def __call__(self, path: str):
        parsed = urlsplit(path)
        query = parse_qs(parsed.query)
        symbol = query["symbol"][0]
        if parsed.path.endswith("/klines"):
            rows = []
            for offset in range(3):
                opening = datetime(2026, 8, 22 + offset, tzinfo=UTC)
                closing = opening + timedelta(days=1) - timedelta(milliseconds=1)
                rows.append(
                    [
                        milliseconds(opening), "100", "110", "90", str(101 + offset),
                        "123.45", milliseconds(closing), "0", 10, "0", "0", "0",
                    ]
                )
            # Current, unclosed candle must be filtered.
            rows.append(
                [
                    milliseconds(datetime(2026, 8, 25, tzinfo=UTC)),
                    "103", "111", "99", "105", "12",
                    milliseconds(datetime(2026, 8, 26, tzinfo=UTC) - timedelta(milliseconds=1)),
                    "0", 1, "0", "0", "0",
                ]
            )
            return raw_json(rows)
        ticker = {
            "symbol": symbol,
            "closeTime": milliseconds(NOW - timedelta(seconds=2)),
            "lastPrice": "123.45",
            "priceChangePercent": "-1.25",
            "quoteVolume": "987654.32",
        }
        return raw_json(ticker)


class CollectorTests(unittest.TestCase):
    def test_canonical_batch_and_extended_receipt(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            staging = root / "staging"
            receipts = root / "receipts"
            staging.mkdir()
            receipts.mkdir()
            result = collect(
                staging_root=staging,
                receipt_root=receipts,
                lookback_days=2,
                fetcher=FixtureFetcher(),
                collected_at=NOW,
            )
            self.assertEqual(result["datasets"], {
                "instruments": 2,
                "market_bars": 4,
                "market_metrics": 6,
                "source_state": 3,
            })
            batch = next(staging.glob("batch-*.ndjson"))
            receipt_file = next(receipts.glob("receipt-*.json"))
            digest = hashlib.sha256(batch.read_bytes()).hexdigest()
            self.assertEqual(batch.name, f"batch-{digest}.ndjson")
            self.assertEqual(receipt_file.name, f"receipt-{digest}.json")
            receipt_raw = receipt_file.read_bytes()
            receipt = json.loads(receipt_raw)
            self.assertEqual(
                receipt_raw,
                json.dumps(receipt, sort_keys=True, separators=(",", ":")).encode() + b"\n",
            )
            self.assertEqual(receipt["origin"], "https://data-api.binance.vision")
            self.assertEqual(receipt["provenance"]["trading_capability"], "none")
            self.assertEqual(len(receipt["responses"]), 4)
            lines = [json.loads(line) for line in batch.read_text().splitlines()]
            keys = [(item["dataset"], item["record"]["source"], item["record"]["source_record_id"]) for item in lines]
            self.assertEqual(keys, sorted(keys))
            instruments = [item["record"] for item in lines if item["dataset"] == "instruments"]
            self.assertEqual(
                {item["instrument_id"] for item in instruments},
                {"crypto:BTC-USDT", "crypto:ETH-USDT"},
            )
            metrics = [item["record"] for item in lines if item["dataset"] == "market_metrics"]
            self.assertEqual(
                {item["metric_name"] for item in metrics},
                {"last_price", "price_change_pct_24h", "quote_volume_24h"},
            )
            self.assertNotIn("fact_id", batch.read_text())
            self.assertNotIn("payload_sha256", batch.read_text())

    def test_public_url_allowlist_rejects_other_hosts_paths_and_keys(self):
        valid = "https://data-api.binance.vision/api/v3/ticker/24hr?symbol=BTCUSDT"
        validate_request_url(valid)
        invalid = [
            "https://api.binance.com/api/v3/ticker/24hr?symbol=BTCUSDT",
            "https://data-api.binance.vision/api/v3/order?symbol=BTCUSDT",
            "https://data-api.binance.vision/api/v3/ticker/24hr?symbol=BNBUSDT",
            "https://user:pass@data-api.binance.vision/api/v3/ticker/24hr?symbol=BTCUSDT",
        ]
        for url in invalid:
            with self.subTest(url=url), self.assertRaises(CollectorError):
                validate_request_url(url)

    def test_receipt_is_commit_marker_and_collision_fails_closed(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            staging = root / "staging"
            receipts = root / "receipts"
            staging.mkdir()
            receipts.mkdir()
            collect(
                staging_root=staging,
                receipt_root=receipts,
                lookback_days=1,
                fetcher=FixtureFetcher(),
                collected_at=NOW,
            )
            receipt = next(receipts.glob("receipt-*.json"))
            receipt.write_text("tampered\n")
            with self.assertRaises(CollectorError, msg="immutable receipt collision must fail"):
                collect(
                    staging_root=staging,
                    receipt_root=receipts,
                    lookback_days=1,
                    fetcher=FixtureFetcher(),
                    collected_at=NOW,
                )

    def test_malformed_daily_candle_and_oversized_decimal_fail_closed(self):
        class MutatingFetcher(FixtureFetcher):
            def __init__(self, mode: str):
                self.mode = mode

            def __call__(self, path: str):
                payload, raw = super().__call__(path)
                if path.startswith("/api/v3/klines"):
                    if self.mode == "misaligned":
                        payload[0][0] += 1
                    elif self.mode == "decimal":
                        payload[1][1] = "1e-100000"
                    raw = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()
                return payload, raw

        for mode in ("misaligned", "decimal"):
            with self.subTest(mode=mode), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                (root / "staging").mkdir()
                (root / "receipts").mkdir()
                with self.assertRaises(CollectorError):
                    collect(
                        staging_root=root / "staging",
                        receipt_root=root / "receipts",
                        lookback_days=2,
                        fetcher=MutatingFetcher(mode),
                        collected_at=NOW,
                    )


if __name__ == "__main__":
    unittest.main()
