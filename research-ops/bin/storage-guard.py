#!/usr/bin/env python3
"""Enforce the bounded microSD budget and immutable snapshot retention."""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import stat
from datetime import datetime, timezone
from pathlib import Path
from typing import NoReturn


SNAPSHOT_ID = re.compile(r"s-[0-9a-f]{64}\Z")
PRODUCTION_ROOT = Path("/srv/sam-trader-data")


def fail(message: str) -> NoReturn:
    raise SystemExit(f"STOP: {message}")


def positive_integer(name: str, default: int) -> int:
    raw = os.environ.get(name, str(default))
    try:
        value = int(raw)
    except ValueError:
        fail(f"{name} must be an integer")
    if value <= 0:
        fail(f"{name} must be positive")
    return value


def reject_symlinks(root: Path) -> None:
    for directory, directories, files in os.walk(root, followlinks=False):
        for name in [*directories, *files]:
            path = Path(directory) / name
            if path.is_symlink():
                fail(f"symlinks are not allowed in the research data root: {path}")


def tree_size(root: Path) -> int:
    if not root.exists():
        return 0
    total = 0
    seen: set[tuple[int, int]] = set()
    for directory, _, files in os.walk(root, followlinks=False):
        for name in files:
            path = Path(directory) / name
            metadata = path.lstat()
            if not stat.S_ISREG(metadata.st_mode):
                fail(f"unexpected non-regular data entry: {path}")
            inode = (metadata.st_dev, metadata.st_ino)
            if inode not in seen:
                seen.add(inode)
                total += metadata.st_size
    return total


def current_snapshot(root: Path) -> str | None:
    pointer = root / "CURRENT.json"
    if not pointer.exists():
        return None
    try:
        payload = json.loads(pointer.read_text(encoding="utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as error:
        fail(f"cannot parse CURRENT.json while enforcing retention: {error}")
    snapshot_id = payload.get("snapshot_id")
    if not isinstance(snapshot_id, str) or not SNAPSHOT_ID.fullmatch(snapshot_id):
        fail("CURRENT.json has an invalid snapshot_id")
    return snapshot_id


def snapshot_sort_key(path: Path) -> tuple[datetime, str]:
    manifest = path / "manifest.json"
    try:
        payload = json.loads(manifest.read_text(encoding="utf-8"))
        raw_created = str(payload["created_at"]).replace("Z", "+00:00")
        created = datetime.fromisoformat(raw_created)
        if created.tzinfo is None:
            fail(f"snapshot created_at must include a timezone: {manifest}")
        created = created.astimezone(timezone.utc)
    except (KeyError, OSError, UnicodeDecodeError, json.JSONDecodeError, ValueError) as error:
        fail(f"cannot rank snapshot safely: {manifest}: {error}")
    return created, path.name


def prune_snapshots(root: Path, keep: int) -> list[str]:
    snapshots_root = root / "snapshots"
    snapshots_root.mkdir(mode=0o750, parents=True, exist_ok=True)
    current = current_snapshot(root)
    snapshots: list[Path] = []
    for entry in snapshots_root.iterdir():
        if not entry.is_dir() or entry.is_symlink() or not SNAPSHOT_ID.fullmatch(entry.name):
            fail(f"unexpected entry in snapshots directory: {entry}")
        snapshots.append(entry)
    snapshots.sort(key=snapshot_sort_key, reverse=True)

    protected = {path.name for path in snapshots[:keep]}
    if current:
        protected.add(current)
    protected.update(path.name for path in snapshots if (path / "PINNED").is_file())

    removed: list[str] = []
    for snapshot in snapshots:
        if snapshot.name in protected:
            continue
        resolved = snapshot.resolve(strict=True)
        if resolved.parent != snapshots_root.resolve(strict=True):
            fail(f"refusing to prune a path outside snapshots root: {resolved}")
        shutil.rmtree(resolved)
        removed.append(snapshot.name)
    return removed


def check_limit(label: str, actual: int, maximum: int) -> None:
    if actual > maximum:
        fail(f"{label} uses {actual} bytes, above its {maximum}-byte cap")


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--data-root", default=str(PRODUCTION_ROOT), type=Path)
    parser.add_argument("--prune", action="store_true")
    args = parser.parse_args()

    root = args.data_root.resolve(strict=True)
    if root != PRODUCTION_ROOT and not os.environ.get("SAM_RESEARCH_ALLOW_TEST_ROOT"):
        fail("production storage enforcement is restricted to /srv/sam-trader-data")
    if args.data_root.is_symlink() or not root.is_dir():
        fail("data root must be a real directory, not a symlink")
    reject_symlinks(root)
    for relative in (
        "facts",
        "snapshots",
        "staging",
        "staging/incoming",
        "receipts",
        "receipts/incoming",
        "receipts/processed",
    ):
        directory = root / relative
        if not directory.is_dir() or directory.is_symlink():
            fail(f"required bounded data directory is missing: {directory}")

    keep = positive_integer("SAM_RESEARCH_KEEP_SNAPSHOTS", 2)
    removed = prune_snapshots(root, keep) if args.prune else []

    limits = {
        "data": positive_integer("SAM_RESEARCH_MAX_DATA_BYTES", 2 * 1024**3),
        "facts": positive_integer("SAM_RESEARCH_MAX_FACT_BYTES", 1024**3),
        "snapshots": positive_integer(
            "SAM_RESEARCH_MAX_SNAPSHOT_BYTES", 768 * 1024**2
        ),
        "staging": positive_integer(
            "SAM_RESEARCH_MAX_STAGING_BYTES", 256 * 1024**2
        ),
        "receipts": positive_integer(
            "SAM_RESEARCH_MAX_RECEIPT_BYTES", 32 * 1024**2
        ),
    }
    sizes = {
        "data": tree_size(root),
        "facts": tree_size(root / "facts"),
        "snapshots": tree_size(root / "snapshots"),
        "staging": tree_size(root / "staging"),
        "receipts": tree_size(root / "receipts"),
        "stagingIncoming": tree_size(root / "staging" / "incoming"),
        "receiptIncoming": tree_size(root / "receipts" / "incoming"),
        "receiptProcessed": tree_size(root / "receipts" / "processed"),
    }
    for label, maximum in limits.items():
        check_limit(label, sizes[label], maximum)

    minimum_free = positive_integer("SAM_RESEARCH_MIN_FREE_BYTES", 8 * 1024**3)
    filesystem = os.statvfs(root)
    free = filesystem.f_bavail * filesystem.f_frsize
    if free < minimum_free:
        fail(
            f"filesystem has only {free} available bytes; "
            f"at least {minimum_free} are required"
        )

    print(
        json.dumps(
            {
                "freeBytes": free,
                "limits": limits,
                "removedSnapshots": removed,
                "retainedSnapshots": keep,
                "sizes": sizes,
            },
            sort_keys=True,
        )
    )


if __name__ == "__main__":
    main()
