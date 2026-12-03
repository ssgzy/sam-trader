# Sam Trader public research worker

This one-shot worker collects a deliberately small, public-data-only crypto
slice for Phase 4. It uses Binance's official market-data-only origin:

```text
https://data-api.binance.vision
```

The executable permits only these GET paths:

- `/api/v3/klines` for `BTCUSDT` and `ETHUSDT`, interval `1d`, at most seven
  closed days;
- `/api/v3/ticker/24hr` for the same two symbols.

It has no API-key, account, wallet, order, withdrawal, Freqtrade, Docker, or
trading code. Redirects, other hosts/paths/symbols, responses over 256 KiB,
timeouts over ten seconds, broad backfills, malformed JSON, non-finite values,
and invalid OHLC data fail closed.

## Publication boundary

The worker can write only `/staging` and `/receipts`. The Pi Compose file maps
those to the host's `staging/incoming` and `receipts/incoming` directories. It
cannot see immutable facts, DuckDB snapshots, `CURRENT.json`, or processed
markers.

Each successful run writes:

1. a canonical, sorted `batch-<sha256>.ndjson` with normalized `instruments`,
   closed `market_bars`, three `market_metrics`, and `source_state` records;
2. an exact `receipt-<same sha256>.json`, committed last, containing raw
   response hashes, request paths, byte counts, source authority, and explicit
   `authentication:none` / `trading_capability:none` provenance.

Only the separate no-network core consumer may verify these artifacts and
append facts. An unreceipted staging file is never ingested.

## Runtime

The Docker image uses Python 3.11, has no third-party Python dependencies, and
runs as a non-root user. Production variables are bounded by the executable:

```text
SAM_RESEARCH_MAX_LOOKBACK_DAYS=1..7
SAM_RESEARCH_HTTP_TIMEOUT_SECONDS=1..10
SAM_RESEARCH_MAX_RESPONSE_BYTES=1024..262144
SAM_RESEARCH_BACKFILL_ENABLED=0
```

The initial release covers only BTC/ETH public market data. SEC, HKEX, company
fundamentals, news classification, and historical event learning are not
claimed by this worker and remain explicitly missing in the Research API.

Local no-network tests:

```bash
PYTHONPATH=src python3 -m unittest discover -s tests -v
```

