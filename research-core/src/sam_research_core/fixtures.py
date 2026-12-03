"""Deterministic, offline Phase 4 fixture dataset."""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from typing import Any

from .schema import SCHEMA_VERSION

UTC = timezone.utc
INGESTED_AT = datetime(2025, 1, 31, 0, 0, tzinfo=UTC)

INSTRUMENTS = (
    ("BTC", "Bitcoin", "crypto", "GLOBAL", "USD", Decimal("42000")),
    ("ETH", "Ethereum", "crypto", "GLOBAL", "USD", Decimal("2200")),
    ("NVDA", "NVIDIA Corporation", "equity", "NASDAQ", "USD", Decimal("120")),
    ("0700.HK", "Tencent Holdings", "equity", "HKEX", "HKD", Decimal("300")),
    ("9988.HK", "Alibaba Group", "equity", "HKEX", "HKD", Decimal("75")),
)


def _provenance(source: str, source_record_id: str) -> dict[str, Any]:
    return {
        "source": source,
        "source_record_id": source_record_id,
        "ingested_at": INGESTED_AT,
        "schema_version": SCHEMA_VERSION,
    }


def fixture_records() -> dict[str, list[dict[str, Any]]]:
    """Return new objects on each call so tests/callers cannot mutate globals."""

    records: dict[str, list[dict[str, Any]]] = {
        "instruments": [],
        "market_bars": [],
        "market_metrics": [],
        "fundamentals": [],
        "news_events": [],
        "historical_outcomes": [],
        "source_state": [],
    }
    effective = datetime(2025, 1, 1, 0, 0, tzinfo=UTC)
    close_by_symbol: dict[str, list[Decimal]] = {}

    for index, (symbol, name, asset_class, exchange, currency, base) in enumerate(INSTRUMENTS):
        records["instruments"].append(
            {
                "instrument_id": f"instrument:{symbol}",
                "symbol": symbol,
                "name": name,
                "asset_class": asset_class,
                "exchange": exchange,
                "currency": currency,
                "active": True,
                "effective_time": effective,
                "event_time": effective,
                "available_at": effective,
                **_provenance("fixture_reference", f"instrument-{symbol}"),
            }
        )
        closes: list[Decimal] = []
        for day in range(25):
            open_time = datetime(2025, 1, 1, tzinfo=UTC) + timedelta(days=day)
            close_time = open_time + timedelta(hours=23)
            drift = Decimal(day) * (Decimal("0.004") + Decimal(index) * Decimal("0.0004"))
            wave = Decimal((day % 5) - 2) * Decimal("0.001")
            close = (base * (Decimal("1") + drift + wave)).quantize(Decimal("0.0001"))
            opening = (close * Decimal("0.998")).quantize(Decimal("0.0001"))
            high = (max(opening, close) * Decimal("1.006")).quantize(Decimal("0.0001"))
            low = (min(opening, close) * Decimal("0.994")).quantize(Decimal("0.0001"))
            closes.append(close)
            records["market_bars"].append(
                {
                    "symbol": symbol,
                    "asset_class": asset_class,
                    "exchange": exchange,
                    "interval": "1d",
                    "open_time": open_time,
                    "close_time": close_time,
                    "event_time": close_time,
                    "available_at": close_time + timedelta(minutes=5),
                    "currency": currency,
                    "open": opening,
                    "high": high,
                    "low": low,
                    "close": close,
                    "volume": Decimal(1_000_000 + index * 100_000 + day * 10_000),
                    **_provenance("fixture_market", f"bar-{symbol}-{day:02d}"),
                }
            )
        close_by_symbol[symbol] = closes

        metric_time = datetime(2025, 1, 25, 23, 0, tzinfo=UTC)
        metric_values = (
            (
                ("volatility_20d", Decimal("0.32") + Decimal(index) / 100, "ratio", "20d"),
                ("funding_rate", Decimal("0.0001") + Decimal(index) / 100000, "ratio", "8h"),
                ("open_interest", Decimal("12000000000") + index * Decimal("100000000"), "USD", None),
                ("market_cap", base * Decimal("19000000"), currency, None),
            )
            if asset_class == "crypto"
            else (
                ("volatility_20d", Decimal("0.28") + Decimal(index) / 100, "ratio", "20d"),
                ("market_cap", base * Decimal("2500000000"), currency, None),
                ("sma_20", sum(closes[-20:]) / Decimal(20), currency, "20d"),
                ("rsi_14", Decimal("55") + index, "index", "14d"),
            )
        )
        for metric_name, value, unit, interval in metric_values:
            records["market_metrics"].append(
                {
                    "symbol": symbol,
                    "asset_class": asset_class,
                    "exchange": exchange,
                    "metric_time": metric_time,
                    "event_time": metric_time,
                    "available_at": metric_time + timedelta(minutes=10),
                    "metric_name": metric_name,
                    "value": value,
                    "unit": unit,
                    "interval": interval,
                    **_provenance("fixture_market", f"metric-{symbol}-{metric_name}"),
                }
            )

    for symbol, _name, asset_class, exchange, currency, base in INSTRUMENTS:
        if asset_class != "equity":
            continue
        filed_at = datetime(2025, 1, 3, 14, 0, tzinfo=UTC)
        values = (
            ("revenue", base * Decimal("100000000"), currency),
            ("eps_diluted", base / Decimal("40"), currency),
            ("gross_margin", Decimal("0.61"), "ratio"),
            ("operating_margin", Decimal("0.34"), "ratio"),
            ("operating_cash_flow", base * Decimal("18000000"), currency),
            ("debt_total", base * Decimal("12000000"), currency),
            ("guidance_revenue", base * Decimal("110000000"), currency),
        )
        for metric_name, value, unit in values:
            records["fundamentals"].append(
                {
                    "symbol": symbol,
                    "asset_class": asset_class,
                    "exchange": exchange,
                    "period_start": date(2024, 10, 1),
                    "period_end": date(2024, 12, 31),
                    "filed_at": filed_at,
                    "event_time": filed_at,
                    "available_at": filed_at + timedelta(minutes=15),
                    "fiscal_year": 2024,
                    "fiscal_quarter": 4,
                    "metric_name": metric_name,
                    "value": value,
                    "unit": unit,
                    "currency": currency if unit != "ratio" else None,
                    **_provenance("fixture_fundamental", f"fundamental-{symbol}-{metric_name}"),
                }
            )

    event_specs = (
        ("BTC", "Bitcoin", "industry_news", "neutral", "medium"),
        ("ETH", "Ethereum", "new_product", "positive", "medium"),
        ("NVDA", "NVIDIA Corporation", "ai_demand_increase", "positive", "high"),
        ("0700.HK", "Tencent Holdings", "buyback", "positive", "high"),
        ("9988.HK", "Alibaba Group", "regulation", "negative", "high"),
    )
    anchor = datetime(2025, 1, 4, 12, 0, tzinfo=UTC)
    for symbol, entity, event_type, sentiment, importance in event_specs:
        news_id = f"fixture-news-{symbol}-001"
        records["news_events"].append(
            {
                "news_id": news_id,
                "symbol": symbol,
                "entity": entity,
                "title": f"Fixture event for {entity}",
                "content": "Deterministic offline research fixture; not live market information.",
                "published_time": anchor,
                "event_time": anchor,
                "available_at": anchor + timedelta(minutes=10),
                "event_type": event_type,
                "sentiment": sentiment,
                "importance": importance,
                "confidence": 0.9,
                "language": "en",
                "canonical_url": None,
                **_provenance("fixture_news", news_id),
            }
        )
        closes = close_by_symbol[symbol]
        anchor_close = closes[3]
        for horizon in (1, 5, 20):
            end_index = 3 + horizon
            outcome_time = datetime(2025, 1, 1, 23, 0, tzinfo=UTC) + timedelta(days=end_index)
            window = closes[4 : end_index + 1]
            outcome_close = closes[end_index]
            return_pct = float((outcome_close / anchor_close - 1) * 100)
            max_drawdown_pct = float(min((value / anchor_close - 1) * 100 for value in window))
            outcome_id = f"outcome-{news_id}-{horizon}d"
            records["historical_outcomes"].append(
                {
                    "outcome_id": outcome_id,
                    "origin_event_id": news_id,
                    "symbol": symbol,
                    "event_type": event_type,
                    "anchor_time": anchor,
                    "horizon_days": horizon,
                    "outcome_time": outcome_time,
                    "event_time": outcome_time,
                    "available_at": outcome_time + timedelta(minutes=5),
                    "return_pct": return_pct,
                    "max_drawdown_pct": max_drawdown_pct,
                    **_provenance("fixture_outcome", outcome_id),
                }
            )

    state_specs = (
        ("fixture_reference", "instruments", effective),
        ("fixture_market", "market_bars", datetime(2025, 1, 25, 23, 5, tzinfo=UTC)),
        ("fixture_market", "market_metrics", datetime(2025, 1, 25, 23, 10, tzinfo=UTC)),
        ("fixture_fundamental", "fundamentals", datetime(2025, 1, 3, 14, 15, tzinfo=UTC)),
        ("fixture_news", "news_events", anchor + timedelta(minutes=10)),
        ("fixture_outcome", "historical_outcomes", datetime(2025, 1, 25, 23, 5, tzinfo=UTC)),
    )
    observed = datetime(2025, 1, 30, 0, 0, tzinfo=UTC)
    for source, dataset, last_event in state_specs:
        records["source_state"].append(
            {
                "dataset_name": dataset,
                "status": "healthy",
                "observed_at": observed,
                "event_time": observed,
                "available_at": observed,
                "last_success_at": last_event,
                "last_event_time": last_event,
                "freshness_seconds": int((observed - last_event).total_seconds()),
                "error_count": 0,
                "message": "offline deterministic fixture",
                **_provenance(source, f"state-{source}-{dataset}"),
            }
        )
    return records
