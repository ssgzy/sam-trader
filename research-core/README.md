# Sam Research Core

Phase 4 的本地数据核心。它只负责研究数据，不连接交易所、不持有密钥，也不调用 Freqtrade。

设计目标：

- 规范化事实以不可变 Parquet 文件保存；重复导入幂等，已有文件永不覆盖。
- 每次物化生成内容寻址、只读的 DuckDB 快照。
- `CURRENT.json` 通过同目录临时文件和原子替换发布，读者不会看到半成品。
- 每条事实都有来源、源记录 ID、摄取时间、可见时间、模式版本与载荷摘要。
- 所有历史查询必须传入 `as_of`，并按 `available_at <= as_of` 过滤，防止未来数据泄漏。
- 内置固定 fixture 覆盖 BTC、ETH、NVDA、0700.HK、9988.HK；无网络请求。

## 数据目录

```text
/data
├── facts/                         # append-only normalized Parquet
│   └── <dataset>/v1/<partition>/part-<digest>.parquet
├── snapshots/
│   └── s-<digest>/
│       ├── readmodel.duckdb       # immutable read model
│       └── manifest.json
├── staging/incoming/              # worker-only raw normalized NDJSON batches
├── receipts/incoming/             # worker-only commit receipts
├── receipts/processed/            # consumer-only atomic result sidecars
└── CURRENT.json                   # atomic pointer to the published snapshot
```

不要把单个 `CURRENT.json` 作为 Docker bind mount；发布需要在它的父目录内执行原子替换。物化进程应挂载整个 `/data` 为可写且使用 `network_mode: none`；API 将整个 `/data` 只读挂载。

## 快速开始

```bash
python -m venv .venv
. .venv/bin/activate
pip install -e '.[test]'

sam-research-core bootstrap --data-root ./data
sam-research-core ingest-fixtures --data-root ./data
sam-research-core ingest-staging --data-root ./data
sam-research-core materialize --data-root ./data
sam-research-core verify --data-root ./data
sam-research-core status --data-root ./data
```

`bootstrap` 可在完全空的数据目录上发布一个包含所有空表的有效快照。`ingest-fixtures` 只写事实层；要让 API 看到新事实，必须再运行 `materialize`。

## 离线 staging 闸门

`ingest-staging` 不访问网络，只消费已有 receipt 正式提交的批次。worker 只能挂载
`staging/incoming` 与 `receipts/incoming`；不得看到或挂载
`receipts/processed`。消费者逐项验证固定的扩展审计 receipt、原始响应摘要、文件名、
文件类型、字节数、SHA-256、规范化契约、数据集计数、每行模式与封闭分类法。

提交文件必须严格配对：

```text
staging/incoming/batch-<sha256>.ndjson
receipts/incoming/receipt-<same-sha256>.json
```

没有 receipt 的规范批次会被忽略；坏 receipt、符号链接、路径逃逸、未知文件、超限
数据或未来时间会让整次消费失败。成功后只在 `receipts/processed` 原子追加结果
sidecar，原始 batch 和 receipt 永不删除。再次消费同一 receipt 是幂等操作。

## 安全的时间点查询

Python 调用方应使用 `ResearchStore.query_as_of(...)`。DuckDB 内也提供同名表宏：

```sql
SELECT * FROM news_events_as_of('2025-01-15T00:00:00Z');
SELECT * FROM historical_outcomes_as_of('2025-01-15T00:00:00Z');
```

底层表保留完整历史以便审计；回测和历史报告不得直接查询底层表。

## 数据集

- `instruments`
- `market_bars`
- `market_metrics`
- `fundamentals`
- `news_events`
- `historical_outcomes`
- `source_state`
- `provenance_records`

快照另外包含 `quality_results` 和 `snapshot_metadata`。分类法位于包内 `taxonomy.py`，模式位于 `schema.py`。

## 当前边界

核心仍不包含网络采集器。CLI 不接收 URL、API key 或交易凭据；网络采集必须由独立、
受限、只写 incoming 目录的 worker 完成。当前 v1 staging allowlist 仅支持
`instruments`、`market_bars`、`market_metrics`、`source_state`。
