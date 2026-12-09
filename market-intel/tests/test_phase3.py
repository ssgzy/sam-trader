from __future__ import annotations

import json
import sqlite3
import sys
import tempfile
import unittest
from datetime import UTC, datetime, timedelta
from pathlib import Path


MARKET_INTEL = Path(__file__).resolve().parents[1]
if str(MARKET_INTEL) not in sys.path:
    sys.path.insert(0, str(MARKET_INTEL))

import event_study as es  # noqa: E402
import intel_ingestor as ii  # noqa: E402


class FakePublicProvider(ii.NewsProvider):
    provider_id = "fake_public"
    display_name = "Fake Public Feed"
    tier = "public"

    def __init__(self, items: list[ii.NewsItem]) -> None:
        self._items = items

    def fetch(self, secret_env: dict[str, str], watchlist_symbols: set[str]) -> list[ii.NewsItem]:
        del secret_env, watchlist_symbols
        return list(self._items)


class FakeCommercialProvider(ii.NewsProvider):
    provider_id = "fake_commercial"
    display_name = "Fake Commercial Feed"
    tier = "commercial"
    env_key_name = "FAKE_COMMERCIAL_KEY"

    def fetch(self, secret_env: dict[str, str], watchlist_symbols: set[str]) -> list[ii.NewsItem]:
        key = self._get_key(secret_env)
        if not key:
            return []
        item = ii.make_news_item(
            provider=self.provider_id,
            provider_tier=self.tier,
            source_name="FakeCommercial",
            default_category="EQUITY_NEWS",
            default_market="us_equity",
            title="NVDA beats estimates and raises guidance",
            summary="Strong AI GPU demand",
            url="https://example.com/nvda-beats",
            published_ts=1796800000,
            watchlist_symbols=watchlist_symbols,
            seed_symbols=["NVDA"],
        )
        return [item] if item else []


class Phase3UnitTests(unittest.TestCase):
    def test_rss_bom_and_atom_parsing(self) -> None:
        rss_with_bom = (
            b"\xef\xbb\xbf<?xml version='1.0' encoding='utf-8'?>"
            b"<rss version='2.0'><channel><item>"
            b"<title>Federal Reserve cuts rates by 25 bps</title>"
            b"<description>FOMC statement released</description>"
            b"<link>https://www.federalreserve.gov/newsevents/pressreleases/test.htm</link>"
            b"<pubDate>Wed, 09 Dec 2026 14:00:00 GMT</pubDate>"
            b"</item></channel></rss>"
        )
        entries = ii.parse_rss_or_atom(rss_with_bom)
        self.assertEqual(len(entries), 1)
        self.assertIn("Federal Reserve", entries[0]["title"])

        atom_xml = (
            b"<?xml version='1.0' encoding='utf-8'?>"
            b"<feed xmlns='http://www.w3.org/2005/Atom'><entry>"
            b"<title>Bitcoin surges above resistance</title>"
            b"<summary>BTC ETF inflows jump</summary>"
            b"<link rel='alternate' href='https://example.com/btc'/>"
            b"<published>2026-12-09T10:00:00Z</published>"
            b"</entry></feed>"
        )
        a_entries = ii.parse_rss_or_atom(atom_xml)
        self.assertEqual(len(a_entries), 1)
        self.assertEqual(a_entries[0]["url"], "https://example.com/btc")

    def test_intel_ingestor_public_active_and_commercial_hotplug(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            db = root / "intel_hot.sqlite"
            wl = root / "watchlist.json"
            wl.write_text(json.dumps({"symbols": [{"symbol": "NVDA"}, {"symbol": "SPY"}]}), encoding="utf-8")
            sec = root / "news-provider.env"

            sample = ii.make_news_item(
                provider="fake_public",
                provider_tier="public",
                source_name="Yahoo Finance",
                default_category="EQUITY_NEWS",
                default_market="us_equity",
                title="SEC approves new Bitcoin ETF product",
                summary="BTC and NVDA rally",
                url="https://example.com/1",
                published_ts=1796800000,
                watchlist_symbols={"NVDA", "SPY"},
            )
            assert sample is not None
            self.assertEqual(sample.category, "REGULATION")
            self.assertIn("BTC", sample.symbols)
            self.assertTrue(sample.urgent)

            # Without secret file: commercial adapter must report awaiting_key
            res1 = ii.run_ingest(db, wl, sec, providers=(FakePublicProvider([sample]), FakeCommercialProvider()))
            self.assertEqual(res1["providers"]["fake_public"]["status"], "active")
            self.assertEqual(res1["providers"]["fake_commercial"]["status"], "awaiting_key")
            self.assertEqual(res1["totalStored"], 1)

            # With secret file: commercial adapter hot-plugs immediately
            sec.write_text("FAKE_COMMERCIAL_KEY=dummy_test_only_key\n", encoding="utf-8")
            res2 = ii.run_ingest(db, wl, sec, providers=(FakePublicProvider([sample]), FakeCommercialProvider()))
            self.assertEqual(res2["providers"]["fake_commercial"]["status"], "active")
            self.assertEqual(res2["totalStored"], 2)

            # Verify fetched_ts is preserved (not overwritten forward) on subsequent ingest
            con = sqlite3.connect(str(db))
            con.execute("UPDATE news_items SET fetched_ts = 1796800100 WHERE provider = 'fake_public'")
            con.commit()
            con.close()
            ii.run_ingest(db, wl, sec, providers=(FakePublicProvider([sample]), FakeCommercialProvider()))
            con = sqlite3.connect(str(db))
            fetched_after = con.execute("SELECT fetched_ts FROM news_items WHERE provider = 'fake_public'").fetchone()[0]
            con.close()
            self.assertEqual(fetched_after, 1796800100)

    def test_word_boundary_classification_and_secret_redaction(self) -> None:
        # "commission" must NOT trigger "miss" (negative); "issues" must NOT trigger "sues" (REGULATION/negative)
        sec_meeting = ii.make_news_item(
            provider="official_rss",
            provider_tier="public",
            source_name="SEC Press",
            default_category="REGULATION",
            default_market="us_equity",
            title="SEC Investor Advisory Committee to Host Virtual Meeting",
            summary="The Securities and Exchange Commission announced its agenda.",
            url="https://www.sec.gov/news/press-release/test-meeting",
            published_ts=1796800000,
            watchlist_symbols={"SPY", "NVDA"},
        )
        assert sec_meeting is not None
        self.assertEqual(sec_meeting.sentiment, "neutral")
        self.assertFalse(sec_meeting.urgent)

        eu_issues = ii.make_news_item(
            provider="yahoo_public",
            provider_tier="public",
            source_name="Yahoo Finance",
            default_category="EQUITY_NEWS",
            default_market="us_equity",
            title="How Can ETFs Cushion Amazon Risk After New EU Cloud Issues?",
            summary="Cloud market updates for AMZN investors.",
            url="https://example.com/amzn-issues",
            published_ts=1796800000,
            watchlist_symbols={"AMZN", "SPY"},
        )
        assert eu_issues is not None
        self.assertEqual(eu_issues.category, "EQUITY_NEWS")
        self.assertEqual(eu_issues.sentiment, "neutral")

        # Commercial secret redaction
        leaked = RuntimeError("GET https://api.benzinga.com/api/v2/news?token=SUPERSECRET123&apiKey=POLYKEY999 failed")
        redacted = ii._sanitize_error_message(leaked, {"BENZINGA_API_KEY": "SUPERSECRET123"})
        self.assertNotIn("SUPERSECRET123", redacted)
        self.assertNotIn("POLYKEY999", redacted)
        self.assertIn("[REDACTED]", redacted)

    def test_event_study_point_in_time_and_mfe_mae_math(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            eq_db = root / "equities.db"
            out_db = root / "event_study.sqlite"
            wl = root / "watchlist.json"
            wl.write_text(json.dumps({"symbols": [{"symbol": "SPY"}]}), encoding="utf-8")

            # Build synthetic 1h BTC series where bar hr spans [hr, hr+1):
            # event at hr=168 (t0=100), rises to 110 during [170,171), dips to 95 during [178,179),
            # closes 105 at end of 24th hour [191,192), and unclosed bar [192,193) jumps to 130 (must NOT leak!)
            base_dt = datetime(2026, 12, 1, 0, 0, tzinfo=UTC)
            base_ts = int(base_dt.timestamp())
            con = sqlite3.connect(str(eq_db))
            con.executescript(
                """
                CREATE TABLE bars_1h (symbol TEXT, market TEXT, ts INTEGER, open REAL, high REAL, low REAL, close REAL, volume REAL);
                CREATE TABLE bars_1d (symbol TEXT, bar_date TEXT, open REAL, high REAL, low REAL, close REAL, volume REAL, currency TEXT, exchange TEXT, updated_ts INTEGER);
                CREATE TABLE calendar_events (event_id TEXT, category TEXT, swimlane TEXT, title TEXT, summary TEXT, symbols_json TEXT, occurred_ts INTEGER, occurred_at TEXT, direction TEXT, severity TEXT, lead_minutes INTEGER, decay_minutes INTEGER, source TEXT, updated_ts INTEGER);
                """
            )
            ev_ts = base_ts + 168 * 3600
            for hr in range(240):
                ts = base_ts + hr * 3600
                o = h = l = c = 100.0
                if hr == 170:  # +2h..+3h peak
                    h, c = 110.0, 108.0
                elif hr == 178:  # +10h..+11h trough
                    l, c = 95.0, 97.0
                elif hr == 191:  # +23h..+24h closes at exact T+24h
                    c, h, l = 105.0, 106.0, 104.0
                elif hr == 192:  # +24h..+25h unclosed at as_of = ev_ts + 24.5h!
                    o, h, l, c = 105.0, 130.0, 105.0, 130.0
                con.execute("INSERT INTO bars_1h VALUES ('BTC','crypto',?,?,?,?,?,1000)", (ts, o, h, l, c))

            con.execute(
                "INSERT INTO calendar_events VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                ("opex:past", "CRYPTO_OPEX", "macro", "Past OpEx", "", '["BTC"]', ev_ts, es.iso_from_ts(ev_ts), "volatility", "high", 120, 240, "deribit", ev_ts),
            )
            future_ts = ev_ts + 48 * 3600
            con.execute(
                "INSERT INTO calendar_events VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                ("opex:future", "CRYPTO_OPEX", "macro", "Future OpEx", "", '["BTC"]', future_ts, es.iso_from_ts(future_ts), "volatility", "high", 120, 240, "deribit", future_ts),
            )
            con.commit()
            con.close()

            # as_of is +24.5h: bar 191 (closes +24h) is CLOSED, bar 192 (closes +25h, c=130) is UNCLOSED!
            as_of_ts = ev_ts + 24 * 3600 + 1800
            res = es.run_event_study(
                out_db=out_db,
                eq_db=eq_db,
                intel_db=root / "missing_intel.sqlite",
                sm_root=root / "missing_sm",
                tg_db=root / "missing_tg.sqlite",
                watchlist_path=wl,
                as_of_ts=as_of_ts,
            )
            self.assertEqual(res["outcomesComputed"], 1)

            ocon = sqlite3.connect(str(out_db))
            ocon.row_factory = sqlite3.Row
            rows = ocon.execute("SELECT * FROM event_outcomes").fetchall()
            ocon.close()
            self.assertEqual(len(rows), 1)
            row = rows[0]
            self.assertEqual(row["event_id"], "opex:past:BTC")
            self.assertAlmostEqual(row["ret_24h"], 5.0, places=2)
            self.assertAlmostEqual(row["mfe_24h"], 10.0, places=2)
            self.assertAlmostEqual(row["mae_24h"], -5.0, places=2)
            self.assertIsNone(row["ret_7d"])

    def test_event_study_premarket_cpi_gap_tick_filter_and_no_right_censoring(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            eq_db = root / "equities.db"
            intel_db = root / "intel_hot.sqlite"
            out_db = root / "event_study.sqlite"
            wl = root / "watchlist.json"
            wl.write_text(json.dumps({"symbols": [{"symbol": "SPY"}]}), encoding="utf-8")

            con = sqlite3.connect(str(eq_db))
            con.executescript(
                """
                CREATE TABLE bars_1h (symbol TEXT, market TEXT, ts INTEGER, open REAL, high REAL, low REAL, close REAL, volume REAL);
                CREATE TABLE bars_1d (symbol TEXT, bar_date TEXT, open REAL, high REAL, low REAL, close REAL, volume REAL, currency TEXT, exchange TEXT, updated_ts INTEGER);
                CREATE TABLE calendar_events (event_id TEXT, category TEXT, swimlane TEXT, title TEXT, summary TEXT, symbols_json TEXT, occurred_ts INTEGER, occurred_at TEXT, direction TEXT, severity TEXT, lead_minutes INTEGER, decay_minutes INTEGER, source TEXT, updated_ts INTEGER);
                """
            )
            # Prior close bar: 2026-11-11 15:30 EST (20:30Z..21:00Z) closes at 100.0
            t_prev_close = int(datetime(2026, 11, 11, 20, 30, tzinfo=UTC).timestamp())
            con.execute("INSERT INTO bars_1h VALUES ('SPY','us_equity',?,100.0,100.5,99.5,100.0,1000)", (t_prev_close,))
            # Post-CPI open bar: 2026-11-12 09:30 EST (14:30Z..15:30Z) gaps down to 98, low 97, close 99
            t_open = int(datetime(2026, 11, 12, 14, 30, tzinfo=UTC).timestamp())
            con.execute("INSERT INTO bars_1h VALUES ('SPY','us_equity',?,98.0,99.5,97.0,99.0,5000)", (t_open,))
            # Unaligned Yahoo 15m live tick snapshot at 14:46:07Z (must be filtered out!)
            con.execute("INSERT INTO bars_1h VALUES ('SPY','us_equity',?,92.0,92.0,92.0,92.0,0)", (t_open + 967,))
            # Second bar: 15:30Z..16:30Z
            t_bar2 = t_open + 3600
            con.execute("INSERT INTO bars_1h VALUES ('SPY','us_equity',?,99.0,101.0,98.5,100.5,3000)", (t_bar2,))

            # CPI at 08:30 EST (13:30Z) — 1 hour BEFORE market open!
            cpi_ts = int(datetime(2026, 11, 12, 13, 30, tzinfo=UTC).timestamp())
            con.execute(
                "INSERT INTO calendar_events VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                ("macro:2026-11-12:cpi", "CPI", "macro", "US CPI", "", '["SPY"]', cpi_ts, es.iso_from_ts(cpi_ts), "volatility", "critical", 120, 720, "bls", cpi_ts),
            )
            con.commit()
            con.close()

            # Insert 6 recent news items (only 1.5h old -> ret_1h available, ret_24h=None) + 1 future-fetched item
            icon = ii.init_db(intel_db)
            as_of_ts = t_bar2 + 3600  # 16:30Z
            for i in range(6):
                pub = t_open + 60 * i  # 14:30..14:35Z (2h before as_of)
                icon.execute(
                    "INSERT INTO news_items VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (f"yp:{i}", "yahoo_public", "public", "Yahoo", "EQUITY_NEWS", "us_equity", f"SPY Headline {i}", "", f"https://ex.com/{i}", pub, es.iso_from_ts(pub), pub + 60, '["SPY"]', "neutral", "low", 0, "[]", f"h{i}"),
                )
            # Item published before as_of but fetched AFTER as_of (must be rejected by available_at <= as_of!)
            icon.execute(
                "INSERT INTO news_items VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                ("yp:future_fetch", "yahoo_public", "public", "Yahoo", "EQUITY_NEWS", "us_equity", "Future fetched", "", "https://ex.com/ff", t_open, es.iso_from_ts(t_open), as_of_ts + 3600, '["SPY"]', "neutral", "low", 0, "[]", "hff"),
            )
            icon.commit()
            icon.close()

            es.run_event_study(
                out_db=out_db,
                eq_db=eq_db,
                intel_db=intel_db,
                sm_root=root / "missing_sm",
                tg_db=root / "missing_tg.sqlite",
                watchlist_path=wl,
                as_of_ts=as_of_ts,
            )

            ocon = sqlite3.connect(str(out_db))
            ocon.row_factory = sqlite3.Row
            cpi_row = ocon.execute("SELECT * FROM event_outcomes WHERE event_id='macro:2026-11-12:cpi:SPY'").fetchone()
            ff_row = ocon.execute("SELECT * FROM event_outcomes WHERE event_id LIKE '%future_fetch%'").fetchone()
            news_cat = ocon.execute("SELECT * FROM category_stats WHERE category='NEWS_EQUITY'").fetchone()
            ocon.close()

            assert cpi_row is not None
            # Anchor MUST be prior close 100.0 (NOT post-CPI 99.0), and gap down to 97.0 MUST be captured!
            self.assertAlmostEqual(cpi_row["anchor_price"], 100.0, places=3)
            self.assertAlmostEqual(cpi_row["ret_1h"], -1.0, places=2)
            self.assertAlmostEqual(cpi_row["mae_1h"], -3.0, places=2)
            # Future-fetched news MUST NOT leak
            self.assertIsNone(ff_row)
            # 1.5h-old NEWS_EQUITY (n_24h=0) MUST NOT be right-censored into is_calibrated=1!
            self.assertEqual(news_cat["n_24h"], 0)
            self.assertEqual(news_cat["is_calibrated"], 0)
            self.assertIsNone(news_cat["median_peak_hours"])


if __name__ == "__main__":
    unittest.main()
