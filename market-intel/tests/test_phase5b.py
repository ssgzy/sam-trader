from __future__ import annotations

import json
import sqlite3
import sys
import tempfile
import unittest
from datetime import UTC, datetime, timedelta
from pathlib import Path


MARKET_INTEL = Path(__file__).resolve().parents[1]
RESEARCH_CORE_SRC = MARKET_INTEL.parent / "research-core" / "src"
for p in (str(MARKET_INTEL), str(RESEARCH_CORE_SRC)):
    if p not in sys.path:
        sys.path.insert(0, p)

import collect_equities as ce  # noqa: E402
import collect_sec_edgar as sec  # noqa: E402
import event_study as es  # noqa: E402
import intel_ingestor as ii  # noqa: E402


class FakeSecClient(sec.SecHttpClient):
    def __init__(self, responses: dict[str, bytes]) -> None:
        super().__init__(min_interval_s=0.2)
        self._responses = responses

    def get_bytes(self, url: str, timeout: float = 20.0, max_bytes: int = 48 * 1024 * 1024) -> bytes:
        del timeout, max_bytes
        if url not in self._responses:
            raise FileNotFoundError(url)
        return self._responses[url]


class Phase5BDataLakeTests(unittest.TestCase):
    def test_sec_edgar_collector_point_in_time_ytd_filter_and_phase4_staging(self) -> None:
        now = datetime.now(UTC).replace(microsecond=0)
        q3_end = (now - timedelta(days=45)).date()
        q3_start = q3_end - timedelta(days=90)
        q3_filed = (now - timedelta(days=10)).date()
        q3_accept = f"{q3_filed.isoformat()}T21:15:00.000Z"
        ytd_start = q3_end - timedelta(days=270)
        comp_end = q3_end - timedelta(days=365)
        comp_start = comp_end - timedelta(days=90)

        tickers_payload = {
            "0": {"cik_str": 1045810, "ticker": "NVDA", "title": "NVIDIA CORP"},
            "1": {"cik_str": 884394, "ticker": "SPY", "title": "SPDR S&P 500 ETF"},
        }
        submissions_payload = {
            "name": "NVIDIA CORP",
            "exchanges": ["Nasdaq"],
            "filings": {
                "recent": {
                    "accessionNumber": ["0001045810-26-000101", "0001045810-26-000102"],
                    "form": ["10-Q", "8-K"],
                    "filingDate": [q3_filed.isoformat(), q3_filed.isoformat()],
                    "acceptanceDateTime": [q3_accept, q3_accept],
                    "reportDate": [q3_end.isoformat(), q3_end.isoformat()],
                    "items": ["", ["2.02", "9.01"]],
                    "primaryDocument": ["nvda-10q.htm", "nvda-8k.htm"],
                    "primaryDocDescription": ["10-Q", "8-K"],
                }
            },
        }
        companyfacts_payload = {
            "facts": {
                "us-gaap": {
                    "Revenues": {
                        "units": {
                            "USD": [
                                # Valid single-quarter Q3
                                {
                                    "start": q3_start.isoformat(),
                                    "end": q3_end.isoformat(),
                                    "val": 40_000_000_000,
                                    "accn": "0001045810-26-000101",
                                    "fy": q3_end.year,
                                    "fp": "Q3",
                                    "form": "10-Q",
                                    "filed": q3_filed.isoformat(),
                                },
                                # 9-month YTD with same end date (MUST be excluded!)
                                {
                                    "start": ytd_start.isoformat(),
                                    "end": q3_end.isoformat(),
                                    "val": 110_000_000_000,
                                    "accn": "0001045810-26-000101",
                                    "fy": q3_end.year,
                                    "fp": "Q3",
                                    "form": "10-Q",
                                    "filed": q3_filed.isoformat(),
                                },
                                # Prior-year comparative column filed 400 days later (MUST be excluded!)
                                {
                                    "start": comp_start.isoformat(),
                                    "end": comp_end.isoformat(),
                                    "val": 25_000_000_000,
                                    "accn": "0001045810-26-000101",
                                    "fy": q3_end.year,
                                    "fp": "Q3",
                                    "form": "10-Q",
                                    "filed": q3_filed.isoformat(),
                                },
                            ]
                        }
                    },
                    "GrossProfit": {
                        "units": {
                            "USD": [
                                {
                                    "start": q3_start.isoformat(),
                                    "end": q3_end.isoformat(),
                                    "val": 30_000_000_000,
                                    "accn": "0001045810-26-000101",
                                    "fy": q3_end.year,
                                    "fp": "Q3",
                                    "form": "10-Q",
                                    "filed": q3_filed.isoformat(),
                                }
                            ]
                        }
                    },
                    "OperatingIncomeLoss": {
                        "units": {
                            "USD": [
                                {
                                    "start": q3_start.isoformat(),
                                    "end": q3_end.isoformat(),
                                    "val": 24_000_000_000,
                                    "accn": "0001045810-26-000101",
                                    "fy": q3_end.year,
                                    "fp": "Q3",
                                    "form": "10-Q",
                                    "filed": q3_filed.isoformat(),
                                }
                            ]
                        }
                    },
                    "EarningsPerShareDiluted": {
                        "units": {
                            "USD/shares": [
                                {
                                    "start": q3_start.isoformat(),
                                    "end": q3_end.isoformat(),
                                    "val": 1.25,
                                    "accn": "0001045810-26-000101",
                                    "fy": q3_end.year,
                                    "fp": "Q3",
                                    "form": "10-Q",
                                    "filed": q3_filed.isoformat(),
                                }
                            ]
                        }
                    },
                    "LongTermDebt": {
                        "units": {
                            "USD": [
                                {
                                    "end": q3_end.isoformat(),
                                    "val": 10_000_000_000,
                                    "accn": "0001045810-26-000101",
                                    "fy": q3_end.year,
                                    "fp": "Q3",
                                    "form": "10-Q",
                                    "filed": q3_filed.isoformat(),
                                }
                            ]
                        }
                    },
                }
            }
        }

        client = FakeSecClient(
            {
                sec.SEC_TICKERS_URL: json.dumps(tickers_payload).encode(),
                "https://data.sec.gov/submissions/CIK0001045810.json": json.dumps(submissions_payload).encode(),
                "https://data.sec.gov/api/xbrl/companyfacts/CIK0001045810.json": json.dumps(companyfacts_payload).encode(),
            }
        )

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            db = root / "sec_edgar.sqlite"
            cache = root / "sec_company_tickers.json"
            wl = root / "watchlist.json"
            wl.write_text(
                json.dumps(
                    {
                        "symbols": [
                            {"symbol": "SPY", "name": "SPY ETF", "group": "macro_etf"},
                            {"symbol": "NVDA", "name": "NVIDIA Corp.", "group": "ai_semi"},
                            {"symbol": "0700.HK", "name": "Tencent", "group": "hkex_tech"},
                            {"symbol": "NOFILER", "name": "No Filer", "group": "ai_semi"},
                        ]
                    }
                ),
                encoding="utf-8",
            )
            data_root = root / "data-root"
            (data_root / "staging" / "incoming").mkdir(parents=True)
            (data_root / "receipts" / "incoming").mkdir(parents=True)
            (data_root / "receipts" / "processed").mkdir(parents=True)

            res = sec.collect_sec_edgar(
                db_path=db,
                watchlist_path=wl,
                tickers_cache_path=cache,
                data_root=data_root,
                emit_phase4=True,
                client=client,
                collected_at=now,
            )
            self.assertEqual(res["companiesSynced"], 1)
            self.assertEqual(res["companies"]["NOFILER"]["status"], "skipped_no_cik")
            self.assertNotIn("SPY", res["companies"])
            self.assertNotIn("0700.HK", res["companies"])
            self.assertIsNotNone(res["phase4"])

            con = sqlite3.connect(str(db))
            con.row_factory = sqlite3.Row
            funds = {r["metric_name"]: r for r in con.execute("SELECT * FROM sec_fundamentals WHERE symbol='NVDA'")}
            filings = {r["form"]: r for r in con.execute("SELECT * FROM sec_filings WHERE symbol='NVDA'")}
            con.close()

            # Single-quarter revenue chosen (NOT 9M YTD 110B), comparative prior-year excluded
            self.assertEqual(len(funds), 5)
            self.assertAlmostEqual(funds["revenue"]["value"], 40_000_000_000.0)
            self.assertAlmostEqual(funds["gross_margin"]["value"], 0.75, places=4)
            self.assertAlmostEqual(funds["operating_margin"]["value"], 0.60, places=4)
            self.assertEqual(filings["8-K"]["event_type"], "earnings")

            # Verify staging batch passes research-core StagingConsumer validation cleanly
            from sam_research_core.staging import StagingConsumer

            staging_root = data_root / "staging" / "incoming"
            receipts_root = data_root / "receipts" / "incoming"
            rname = res["phase4"]["receipt"]
            digest = rname.removeprefix("receipt-").removesuffix(".json")
            verified = StagingConsumer(data_root)._verify_one(staging_root, receipts_root, rname, digest)
            self.assertEqual(verified.receipt["source"], "sec_edgar_public")
            self.assertEqual(len(verified.records_by_dataset["fundamentals"]), 5)
            self.assertEqual(len(verified.records_by_dataset["news_events"]), 2)

    def test_hkex_phase4_staging_and_news_public_staging(self) -> None:
        now = datetime.now(UTC).replace(microsecond=0)
        bar_date = (now - timedelta(days=2)).date().isoformat()
        pub_ts = int((now - timedelta(hours=3)).timestamp())

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            data_root = root / "data-root"
            (data_root / "staging" / "incoming").mkdir(parents=True)
            (data_root / "receipts" / "incoming").mkdir(parents=True)
            (data_root / "receipts" / "processed").mkdir(parents=True)

            # 1. HKEX Phase 4 staging batch
            hk_res = ce.emit_phase4_hkex_batch(
                data_root=data_root,
                collected_at=now,
                symbols_ordered=["0700.HK"],
                meta_by_sym={"0700.HK": {"displayName": "Tencent Holdings"}},
                bars_by_sym={
                    "0700.HK": [
                        {"date": bar_date, "open": 350.0, "high": 355.0, "low": 344.0, "close": 345.4, "volume": 10_000_000.0}
                    ]
                },
                announcements=[
                    {
                        "announcement_id": "ann001",
                        "symbol": "0700.HK",
                        "company_name": "Tencent Holdings",
                        "title": "Tencent expands share buyback program",
                        "summary": "HKEX repurchase notice",
                        "url": "https://hk.finance.yahoo.com/news/1",
                        "published_ts": pub_ts,
                        "event_type": "buyback",
                        "sentiment": "positive",
                        "importance": "high",
                    }
                ],
                responses_evidence=[
                    {
                        "endpoint": "/v8/finance/chart/0700.HK",
                        "symbol": "0700.HK",
                        "request_path": "/v8/finance/chart/0700.HK?range=6mo&interval=1d",
                        "sha256": "a" * 64,
                        "bytes": 1200,
                    },
                    {
                        "endpoint": "/rss/2.0/headline",
                        "symbol": "0700.HK",
                        "request_path": "/rss/2.0/headline?s=0700.HK&region=HK&lang=en-US",
                        "sha256": "b" * 64,
                        "bytes": 600,
                    },
                ],
            )
            self.assertEqual(hk_res["byDataset"]["market_bars"], 1)
            self.assertEqual(hk_res["byDataset"]["news_events"], 1)

            # 2. news_public Phase 4 staging batch
            intel_db = root / "intel_hot.sqlite"
            con = ii.init_db(intel_db)
            con.execute(
                "INSERT INTO news_items VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (
                    "yp:hk1",
                    "yahoo_public",
                    "public",
                    "Yahoo Finance",
                    "EQUITY_NEWS",
                    "us_equity",
                    "Tencent AI cloud revenue beats expectations",
                    "Strong demand in HK tech",
                    "https://example.com/tencent",
                    pub_ts,
                    ii.iso_from_ts(pub_ts),
                    pub_ts + 30,
                    '["0700.HK"]',
                    "positive",
                    "high",
                    1,
                    '["beats estimates"]',
                    "h_tencent_001",
                ),
            )
            con.commit()
            np_res = ii.emit_phase4_news_batch(
                con=con,
                data_root=data_root,
                collected_at=now,
                watchlist_symbols={"0700.HK", "NVDA"},
            )
            con.close()
            assert np_res is not None
            self.assertEqual(np_res["byDataset"]["news_events"], 1)

            from sam_research_core.staging import StagingConsumer

            staging_root = data_root / "staging" / "incoming"
            receipts_root = data_root / "receipts" / "incoming"
            for res_obj, expected_src in ((hk_res, "hkex_public"), (np_res, "news_public")):
                rname = res_obj["receipt"]
                digest = rname.removeprefix("receipt-").removesuffix(".json")
                verified = StagingConsumer(data_root)._verify_one(staging_root, receipts_root, rname, digest)
                self.assertEqual(verified.receipt["source"], expected_src)

    def test_event_study_scans_sec_filings_and_hkex_announcements(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            eq_db = root / "equities.db"
            sec_db = root / "sec_edgar.sqlite"
            out_db = root / "event_study.sqlite"
            wl = root / "watchlist.json"
            wl.write_text(json.dumps({"symbols": [{"symbol": "NVDA"}, {"symbol": "0700.HK"}]}), encoding="utf-8")

            econ = ce.init_db(eq_db)
            base_day = datetime(2026, 11, 10, tzinfo=UTC).date()
            for i in range(15):
                d = (base_day + timedelta(days=i)).isoformat()
                px_nvda = 100.0 + i * 2.0
                px_hk = 340.0 + i * 3.0
                econ.execute("INSERT INTO bars_1d VALUES ('NVDA',?,?,?,?,?,1000000,'USD','US',1)", (d, px_nvda, px_nvda + 2, px_nvda - 1, px_nvda + 1))
                econ.execute("INSERT INTO bars_1d VALUES ('0700.HK',?,?,?,?,?,2000000,'HKD','HKEX',1)", (d, px_hk, px_hk + 4, px_hk - 2, px_hk + 2))
            ann_ts = int(datetime(2026, 11, 14, 1, 0, tzinfo=UTC).timestamp())
            econ.execute(
                "INSERT INTO hkex_announcements VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                ("hk1", "0700.HK", "Tencent", "Tencent buyback", "", "https://ex/hk1", ann_ts, es.iso_from_ts(ann_ts), "buyback", "positive", "high", "yahoo_hk_rss", ann_ts),
            )
            econ.commit()
            econ.close()

            scon = sec.init_db(sec_db)
            sec_ts = int(datetime(2026, 11, 14, 13, 0, tzinfo=UTC).timestamp())
            scon.execute(
                "INSERT INTO sec_filings VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                ("0001045810-26-000501", "NVDA", "0001045810", "NVIDIA CORP", "8-K", "2026-11-14", es.iso_from_ts(sec_ts), sec_ts, "2026-11-14", "2.02", "doc.htm", "8-K", "earnings", "high", "NVDA SEC Form 8-K", "https://sec/1", sec_ts),
            )
            scon.commit()
            scon.close()

            as_of = int(datetime(2026, 11, 24, 23, 0, tzinfo=UTC).timestamp())
            res = es.run_event_study(
                out_db=out_db,
                eq_db=eq_db,
                intel_db=root / "missing.sqlite",
                sec_db=sec_db,
                sm_root=root / "missing_sm",
                tg_db=root / "missing_tg.sqlite",
                watchlist_path=wl,
                as_of_ts=as_of,
            )
            self.assertEqual(res["outcomesComputed"], 2)
            ocon = sqlite3.connect(str(out_db))
            cats = {r[0] for r in ocon.execute("SELECT category FROM event_outcomes")}
            ocon.close()
            self.assertEqual(cats, {"SEC_8K", "HKEX_EVENT"})


if __name__ == "__main__":
    unittest.main()
