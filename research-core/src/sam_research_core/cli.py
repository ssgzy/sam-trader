"""Offline command-line entry point."""

from __future__ import annotations

import argparse
import json
import sys
from typing import Any, Sequence

from .compaction import CompactionPolicy, FactCompactor
from .errors import ResearchCoreError
from .fixtures import fixture_records
from .reader import ResearchStore, json_compatible
from .staging import StagingConsumer, StagingPolicy
from .storage import FactWriter, SnapshotMaterializer, StoragePolicy


def _positive(value: str) -> int:
    parsed = int(value)
    if parsed <= 0:
        raise argparse.ArgumentTypeError("must be positive")
    return parsed


def _non_negative(value: str) -> int:
    parsed = int(value)
    if parsed < 0:
        raise argparse.ArgumentTypeError("must be non-negative")
    return parsed


def _at_least_two(value: str) -> int:
    parsed = int(value)
    if parsed < 2:
        raise argparse.ArgumentTypeError("must be at least 2")
    return parsed


def _policy(args: argparse.Namespace) -> StoragePolicy:
    return StoragePolicy(
        min_free_bytes=args.min_free_bytes,
        max_fact_bytes=args.max_fact_bytes,
        max_fact_files=args.max_fact_files,
        retain_snapshots=args.retain_snapshots,
    )


def _add_policy(parser: argparse.ArgumentParser) -> None:
    defaults = StoragePolicy()
    parser.add_argument("--min-free-bytes", type=_positive, default=defaults.min_free_bytes)
    parser.add_argument("--max-fact-bytes", type=_positive, default=defaults.max_fact_bytes)
    parser.add_argument("--max-fact-files", type=_positive, default=defaults.max_fact_files)
    parser.add_argument("--retain-snapshots", type=_positive, default=defaults.retain_snapshots)


def _staging_policy(args: argparse.Namespace) -> StagingPolicy:
    return StagingPolicy(
        max_batch_bytes=args.max_batch_bytes,
        max_receipt_bytes=args.max_receipt_bytes,
        max_records=args.max_records,
        max_line_bytes=args.max_line_bytes,
        max_receipts=args.max_receipts,
        max_future_seconds=args.max_future_seconds,
    )


def _add_staging_policy(parser: argparse.ArgumentParser) -> None:
    defaults = StagingPolicy()
    parser.add_argument("--max-batch-bytes", type=_positive, default=defaults.max_batch_bytes)
    parser.add_argument("--max-receipt-bytes", type=_positive, default=defaults.max_receipt_bytes)
    parser.add_argument("--max-records", type=_positive, default=defaults.max_records)
    parser.add_argument("--max-line-bytes", type=_positive, default=defaults.max_line_bytes)
    parser.add_argument("--max-receipts", type=_positive, default=defaults.max_receipts)
    parser.add_argument(
        "--max-future-seconds", type=_positive, default=defaults.max_future_seconds
    )


def _compaction_policy(args: argparse.Namespace) -> CompactionPolicy:
    return CompactionPolicy(
        min_fact_files=args.min_fact_files,
        min_partition_files=args.min_partition_files,
    )


def _add_compaction_policy(parser: argparse.ArgumentParser) -> None:
    defaults = CompactionPolicy()
    parser.add_argument(
        "--min-fact-files", type=_non_negative, default=defaults.min_fact_files
    )
    parser.add_argument(
        "--min-partition-files", type=_at_least_two, default=defaults.min_partition_files
    )
    parser.add_argument("--force", action="store_true")
    parser.add_argument("--dry-run", action="store_true")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="sam-research-core")
    subparsers = parser.add_subparsers(dest="command", required=True)
    for name in ("bootstrap", "materialize"):
        command = subparsers.add_parser(name)
        command.add_argument("--data-root", required=True)
        _add_policy(command)
    compact = subparsers.add_parser("compact")
    compact.add_argument("--data-root", required=True)
    _add_policy(compact)
    _add_compaction_policy(compact)
    for name in ("ingest-fixtures", "ingest-staging"):
        ingest = subparsers.add_parser(name)
        ingest.add_argument("--data-root", required=True)
        _add_policy(ingest)
        if name == "ingest-staging":
            _add_staging_policy(ingest)
    for name in ("status", "verify"):
        command = subparsers.add_parser(name)
        command.add_argument("--data-root", required=True)
    query = subparsers.add_parser("query")
    query.add_argument("--data-root", required=True)
    query.add_argument("--dataset", required=True)
    query.add_argument("--as-of", required=True)
    query.add_argument("--symbol")
    query.add_argument("--limit", type=_positive, default=100)
    return parser


def _print(payload: Any) -> None:
    print(json.dumps(payload, ensure_ascii=False, sort_keys=True, default=json_compatible))


def run(args: argparse.Namespace) -> None:
    if args.command == "bootstrap":
        _print(SnapshotMaterializer(args.data_root, _policy(args)).bootstrap())
    elif args.command == "materialize":
        _print(SnapshotMaterializer(args.data_root, _policy(args)).materialize())
    elif args.command == "compact":
        _print(
            FactCompactor(
                args.data_root,
                storage_policy=_policy(args),
                compaction_policy=_compaction_policy(args),
            )
            .compact(force=args.force, dry_run=args.dry_run)
            .to_dict()
        )
    elif args.command == "ingest-fixtures":
        _print(FactWriter(args.data_root, _policy(args)).append_many(fixture_records()).to_dict())
    elif args.command == "ingest-staging":
        _print(
            StagingConsumer(
                args.data_root,
                storage_policy=_policy(args),
                staging_policy=_staging_policy(args),
            ).consume().to_dict()
        )
    elif args.command == "status":
        store = ResearchStore(args.data_root)
        _print({"status": "published", **store.manifest})
    elif args.command == "verify":
        _print(ResearchStore(args.data_root).verify())
    elif args.command == "query":
        _print(
            ResearchStore(args.data_root).query_as_of(
                args.dataset, args.as_of, symbol=args.symbol, limit=args.limit
            )
        )
    else:  # pragma: no cover - argparse enforces this.
        raise AssertionError(args.command)


def main(argv: Sequence[str] | None = None) -> int:
    try:
        run(build_parser().parse_args(argv))
        return 0
    except (ResearchCoreError, ValueError) as exc:
        print(json.dumps({"status": "error", "error": str(exc)}), file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
