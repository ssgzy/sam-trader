"""Closed vocabularies used by the normalized fact layer.

Taxonomies are deliberately code-versioned. Unknown upstream labels must be
mapped explicitly rather than silently accepted into analytical tables.
"""

from __future__ import annotations

ASSET_CLASSES = frozenset({"crypto", "equity"})

EVENT_TYPES = frozenset(
    {
        "revenue_growth",
        "new_product",
        "contract_win",
        "ai_demand_increase",
        "buyback",
        "earnings_miss",
        "guidance_cut",
        "regulation",
        "lawsuit",
        "executive_departure",
        "conference",
        "product_event",
        "industry_news",
        "earnings",
        "sec_filing",
        "insider_transaction",
        "stock_split",
        "hkex_announcement",
        "annual_report",
        "interim_report",
        "company_news",
        "corporate_action",
        "macro_event",
        "crypto_opex",
        "whale_flow",
        "quant_signal",
        "onchain_alert",
    }
)

EVENT_SENTIMENT = {
    "revenue_growth": "positive",
    "new_product": "positive",
    "contract_win": "positive",
    "ai_demand_increase": "positive",
    "buyback": "positive",
    "earnings_miss": "negative",
    "guidance_cut": "negative",
    "regulation": "negative",
    "lawsuit": "negative",
    "executive_departure": "negative",
    "conference": "neutral",
    "product_event": "neutral",
    "industry_news": "neutral",
    "macro_event": "neutral",
    "crypto_opex": "neutral",
    "whale_flow": "neutral",
    "quant_signal": "neutral",
    "onchain_alert": "neutral",
}

SENTIMENTS = frozenset({"positive", "negative", "neutral"})
IMPORTANCE_LEVELS = frozenset({"low", "medium", "high", "critical"})
SOURCE_STATUSES = frozenset({"healthy", "stale", "error", "disabled"})

MARKET_METRICS = frozenset(
    {
        "volatility_20d",
        "funding_rate",
        "open_interest",
        "market_cap",
        "sma_20",
        "rsi_14",
        "last_price",
        "price_change_pct_24h",
        "quote_volume_24h",
    }
)

# Version-1 worker input is deliberately smaller than the complete internal
# schema surface. Expanding this set requires an explicit contract version.
STAGING_DATASETS = frozenset(
    {
        "instruments",
        "market_bars",
        "market_metrics",
        "fundamentals",
        "news_events",
        "historical_outcomes",
        "source_state",
    }
)

FUNDAMENTAL_METRICS = frozenset(
    {
        "revenue",
        "eps_diluted",
        "gross_margin",
        "operating_margin",
        "operating_cash_flow",
        "debt_total",
        "guidance_revenue",
    }
)

DATASETS = (
    "instruments",
    "market_bars",
    "market_metrics",
    "fundamentals",
    "news_events",
    "historical_outcomes",
    "source_state",
    "provenance_records",
)
