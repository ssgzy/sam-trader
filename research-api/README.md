# Sam Trader Research API

Read-only FastAPI adapter for an immutable, versioned DuckDB research snapshot. It is designed
for a native ARM64 Raspberry Pi container, a read-only root filesystem, and an internal Docker
network with no host port.

## Snapshot contract

The production default pointer is `/data/CURRENT.json`:

```json
{
  "manifest_version": 1,
  "snapshot_id": "research-20260825T010000Z",
  "created_at": "2026-08-25T01:00:00Z",
  "database_path": "snapshots/research-20260825T010000Z.duckdb",
  "content_sha256": "<64 lowercase hex characters>",
  "row_counts": {},
  "schema_versions": {}
}
```

`database_path` must be relative to `/data`, remain inside that directory after symlink
resolution, and end in `.duckdb` or `.ddb`. The service verifies the checksum, opens DuckDB with
`read_only=True`, disables external access and extension auto-installation, and performs only
fixed parameterized `SELECT` queries. Pointer or snapshot errors make business endpoints return
HTTP 503; `/healthz` remains a process liveness endpoint and reports `dataReady: false`.

## GET endpoints

- `/api/research/status`
- `/api/research/instruments`
- `/api/research/instruments/{instrumentId}`
- `/api/research/instruments/{instrumentId}/bars`
- `/api/research/instruments/{instrumentId}/metrics`
- `/api/research/instruments/{instrumentId}/fundamentals`
- `/api/research/news-events`
- `/api/research/news-events/{eventId}`
- `/api/research/historical-cases`
- `/api/research/provenance`

Every business response uses `schemaVersion: research.v1`, reports `live`, `partial`, or
`unavailable` source state, provides freshness/provenance/missing-source fields, is explicitly
non-actionable, and repeats the immutable safety envelope. Raw news bodies, source record IDs,
hashes, local file paths, and watermark paths are never returned.

All collection limits have server-side caps. Unknown instruments/events return 404, invalid
filters return 422, and non-GET methods return 405. There are no execution, order, credential, or
outbound network integrations in this service.

## Runtime environment

| Variable | Default | Meaning |
| --- | --- | --- |
| `SAM_RESEARCH_DATA_ROOT` | `/data` | Trusted snapshot root |
| `SAM_RESEARCH_POINTER` | `/data/CURRENT.json` | Active snapshot pointer |
| `SAM_RESEARCH_MAX_STALE_SECONDS` | `86400` | Global freshness threshold |
| `SAM_RESEARCH_VERIFY_SHA256` | `true` | Require and verify snapshot checksum |
| `SAM_RESEARCH_EXPECTED_SOURCES` | empty | Comma-separated source names required for `live` |
| `SAM_RESEARCH_ALLOWED_HOSTS` | deployment-safe defaults | Comma-separated trusted HTTP hosts |

Recommended runtime controls are `read_only: true`, a small `/tmp` tmpfs, all Linux capabilities
dropped, `no-new-privileges`, `/srv/sam-trader/research-data:/data:ro`, internal network only, and
no `ports` entry.

## Tests

The test suite builds a temporary DuckDB snapshot and covers all endpoint families, response and
safety contracts, limit validation, 404/422/503 behavior, checksum and path containment,
GET-only routing, raw-document redaction, and security headers.

```bash
python -m pytest
```
