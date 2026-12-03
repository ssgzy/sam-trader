# Sam Trader Phase 4 Raspberry Pi operations bundle

This bundle adds a bounded, read-only Research Data Layer without changing the
trading plane. It is prepared for review and transfer to the Raspberry Pi; it
does not contact the Pi, Cloudflare, Google, or any market-data service by
itself.

## Resulting boundary

```text
Cloudflare Access (existing one-time email PIN)
  -> existing Tunnel (Host rewritten to localhost)
  -> sam-dashboard :8088 (only 127.0.0.1 is published)
       -> /api/*          -> existing dashboard-api
       -> /api/research/* -> sam-research-api :8002
                              | read-only
                              v
                         /srv/sam-trader-data

reviewed worker (ACK only) -- research_egress only --> staging + receipts only
ingester                  -- network_mode:none ----> validated immutable facts
materializer              -- network_mode:none ----> atomic snapshot + CURRENT.json
```

The Research API has no host port, joins exactly
`sam-dashboard_dashboard_internal`, mounts `/srv/sam-trader-data` read-only,
and receives neither a Docker socket nor a Freqtrade network/config/credential.
The ingester and materializer receive no network namespace. The one-shot worker
can reach only its dedicated egress bridge and can write only
`staging/incoming/` and `receipts/incoming/`; it cannot see
`receipts/processed/`, facts, snapshots, the Dashboard network, or Freqtrade.
The core ingester sees the full data root offline, verifies the strict extended
audit receipt and staged batch name/hash/size/count/coverage/provenance
contract, then writes its processed sidecar outside the worker's mounts before
appending facts.

## Important first-release behavior

The reviewed public-data worker is installed and built locally as
`sam-research-worker:1.0.0`, but deploy never creates its acknowledgement file.
The timer skips all network collection until the owner explicitly activates
that exact image. With no acknowledgement, the no-network ingester may safely
consume a previously completed, fully receipted staging batch, then the
materializer republishes the read model. Unreceipted, malformed, oversized, or
tampered staging remains rejected. Bootstrap creates a valid empty immutable
snapshot, so the API truthfully reports partial/missing sources rather than
inventing data.

The API always expects the four declared research source families:
`binance_public_data_api`, `sec_edgar_public`, `hkex_public`, and `news_public`.
The first crypto-only release therefore remains `sourceState=partial` and lists
SEC, HKEX, and news as missing; a healthy Binance run cannot falsely promote
the whole research platform to live.

Fixture ingestion, if used by developers, stays outside the production timer.
No broad backfill is enabled; the worker receives
`SAM_RESEARCH_BACKFILL_ENABLED=0` and a seven-day maximum lookback.

### Audited worker activation

After reviewing the worker source/image and after `verify-pi.sh` passes, inspect
the exact local image and create the ACK atomically as the Pi owner:

```bash
docker image inspect --format '{{.Id}}' sam-research-worker:1.0.0
/srv/sam-trader/research-ops/verify-pi.sh
ack_tmp="$(mktemp /srv/sam-trader/research-ops/.worker-ack.XXXXXX)"
printf '%s\n' 'I_ACKNOWLEDGE_PUBLIC_RESEARCH_EGRESS_ONLY' >"${ack_tmp}"
chmod 0600 "${ack_tmp}"
mv -- "${ack_tmp}" /srv/sam-trader/research-ops/ENABLE_NETWORK_WORKER
systemctl --user start sam-research-refresh.service
```

The refresh script rejects a symlink, different text, wrong owner/mode, or
missing local image. To disable future network collection without deleting
evidence, move the ACK out of `research-ops` and run the timer normally.
Every new deployment installs a clean operations tree with no ACK, so a rebuilt
worker never inherits approval granted to an older image; re-review and repeat
the activation step after each release.

## microSD storage gate

The Pi currently has no SSD and only about 11 GiB free. Every deploy/refresh
therefore fails closed unless all of these remain true:

- at least 8 GiB filesystem space remains available;
- the complete research data root is at most 2 GiB;
- facts are at most 1 GiB;
- facts are limited to 5,000 immutable Parquet files;
- snapshots are at most 768 MiB;
- staging is at most 256 MiB and receipts at most 32 MiB;
- each staged batch is at most 64 MiB, each line at most 1 MiB, and each batch
  at most 100,000 records;
- each receipt is at most 64 KiB, at most 1,000 receipts may be pending, and
  receipt timestamps may be no more than 300 seconds in the future;
- only the newest two immutable snapshots are retained (a `PINNED` snapshot is
  never deleted, but it can make the cap fail closed).

Retention deletes only validated, non-current snapshot directories matching
`/srv/sam-trader-data/snapshots/s-<64 hex>/`. It never prunes facts, staging,
unknown paths, `CURRENT.json`, or the current snapshot. An unexpected file,
symlink, oversized dataset, or low-free-space condition stops the refresh.

## Nginx integration, exactly

`bin/render-nginx.py` inserts two marked blocks into the live source config only
after proving the existing defensive shape is still present:

1. `sam_research_api` points only to `sam-research-api:8002`.
2. `location ^~ /api/research/` passes the full URI without stripping the
   prefix and accepts only `GET`.
3. `/api/research` without the trailing slash is `404`; non-GET methods,
   including `HEAD`, are `405`.
4. Access cookies, JWT assertions, Authorization, and request bodies are not
   forwarded to the Research API.
5. The existing generic `/api/` route remains unchanged.

The renderer rejects an unknown Nginx layout. It preserves the unconditional
`listen 8088 default_server; server_name _; return 403;` block and requires the
accepted origin server to contain `localhost`. It never adds
`dashboard.sammier.com` to the origin allowlist. This preserves Phase 3's
defense: Cloudflare rewrites the authenticated Tunnel request Host to
`localhost`, while a direct request bearing the public hostname still gets
`403`.

No file or command here changes the Cloudflare Tunnel, Access application,
one-time PIN policy, DNS, or Google Cloud.

## Expected release layout

The deployer expects this repository layout (the API, core, and worker source
paths may be overridden with their named deployment environment variables):

```text
research-api/Dockerfile
research-core/Dockerfile
research-worker/Dockerfile
work/phase4-pi-bundle/deploy-pi.sh
```

Production targets are fixed:

```text
/srv/sam-trader/research-api
/srv/sam-trader/research-core
/srv/sam-trader/research-worker
/srv/sam-trader/research-ops
/srv/sam-trader-data/facts
/srv/sam-trader-data/snapshots
/srv/sam-trader-data/staging/incoming
/srv/sam-trader-data/receipts/{incoming,processed}
```

The API and core images must execute correctly as the Pi owner's numeric UID
and GID. Both images must be built for `linux/arm64`; the deploy script refuses
to run on another architecture.

## Deployment and proof

Run these only on the Pi as the existing unprivileged Sam Trader owner:

```bash
./work/phase4-pi-bundle/deploy-pi.sh
/srv/sam-trader/research-ops/verify-pi.sh
```

The deployment:

- checks the existing Dashboard/Freqtrade loopback bindings and internal
  network;
- creates the data root with owner-only/group-read permissions;
- enforces the free-space and size gates before image builds;
- saves Nginx, previous service trees, and the previous atomic pointer under
  `/srv/sam-trader/backups/research-phase4-<UTC timestamp>`;
- bootstraps an empty snapshot only when `CURRENT.json` is absent;
- builds the reviewed worker image but deliberately does not create its ACK;
- validates the pointer path, manifest, regular-file status, and DuckDB SHA-256;
- starts the internal API, syntax-checks the candidate Nginx config inside the
  existing Dashboard image/network, then rebuilds only the Dashboard service;
- enables a daily unprivileged user timer at 02:17 local time (plus up to ten
  randomized minutes); and
- runs positive GET, non-GET, hostname-defense, network, mount, port, storage,
  and Freqtrade-negative tests.

Once a backup exists, any deploy error invokes rollback automatically. A known
backup can also be restored explicitly:

```bash
/srv/sam-trader/research-ops/rollback-pi.sh \
  --backup /srv/sam-trader/backups/research-phase4-YYYYmmddTHHMMSSZ
```

Rollback restores the saved Nginx source, previous service trees, and previous
`CURRENT.json`, rebuilds the Dashboard, and rechecks the origin 403 and
Freqtrade loopback binding. New release trees/pointers are moved into that
backup as recoverable quarantine; facts and immutable snapshots are not erased.

## Integration assumptions and residual risks

- The existing Dashboard Compose project/network is exactly
  `sam-dashboard_dashboard_internal`, its image is
  `sam-dashboard-web:1.0.0`, and its source config remains at
  `/srv/sam-trader/dashboard/nginx.conf`. Deployment stops instead of guessing
  if these assumptions are false.
- Compose provides an egress boundary, not a destination firewall. The reviewed
  worker therefore must retain its application-level HTTPS origin allowlist,
  five-second timeout, 256 KiB response cap, strict provenance receipts, and
  public-data-only/no-secret contract. Any source expansion requires a new
  review and explicit activation.
- A 2 GiB cap limits damage but does not replace SSD endurance monitoring.
  Repeated ingestion still writes immutable Parquet files to microSD. The
  crypto-only 1d/24h source therefore runs daily; do not increase cadence or
  enable historical backfills until external storage is installed.
- Snapshot retention is intentionally short. An old data pointer can outlive
  its snapshot after later refreshes; rollback should be performed promptly.
- Incoming batches, audit receipts, and processed sidecars are intentionally
  not auto-deleted. The pipeline stops at the 32 MiB receipt or 1,000-receipt
  cap; archiving them later needs a separate reviewed evidence-retention
  procedure. Daily collection delays, but does not remove, that maintenance.
- Receipt timestamps more than 300 seconds ahead are rejected. The Pi therefore
  needs a healthy system clock before the network worker is activated.
- This bundle exposes research reads through the already protected Dashboard
  hostname. Access authorization is still enforced at Cloudflare, not by the
  internal Research API. Direct LAN access remains prevented by the lack of a
  host port and the Dashboard's loopback-only binding.
