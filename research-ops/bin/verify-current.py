#!/usr/bin/env python3
"""Validate the atomic CURRENT.json pointer and its immutable DuckDB payload."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import stat
from pathlib import Path, PurePosixPath
from typing import NoReturn


SNAPSHOT_ID = re.compile(r"s-[0-9a-f]{64}\Z")
SHA256 = re.compile(r"[0-9a-f]{64}\Z")


def fail(message: str) -> NoReturn:
    raise SystemExit(f"STOP: {message}")


def regular_file_without_symlink(path: Path, label: str) -> None:
    try:
        metadata = path.lstat()
    except FileNotFoundError:
        fail(f"{label} is missing: {path}")
    if stat.S_ISLNK(metadata.st_mode) or not stat.S_ISREG(metadata.st_mode):
        fail(f"{label} must be a regular, non-symlink file: {path}")
    if metadata.st_mode & 0o022:
        fail(f"{label} must not be group- or other-writable: {path}")


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def load_json(path: Path, label: str) -> dict[str, object]:
    regular_file_without_symlink(path, label)
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as error:
        fail(f"{label} is not valid UTF-8 JSON: {error}")
    if not isinstance(value, dict):
        fail(f"{label} must contain a JSON object")
    return value


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--data-root", default="/srv/sam-trader-data", type=Path)
    args = parser.parse_args()

    root = args.data_root.resolve(strict=True)
    if root != Path("/srv/sam-trader-data") and not os.environ.get(
        "SAM_RESEARCH_ALLOW_TEST_ROOT"
    ):
        fail("production validation is restricted to /srv/sam-trader-data")
    if args.data_root.is_symlink() or not root.is_dir():
        fail("data root must be a real directory, not a symlink")

    pointer_path = root / "CURRENT.json"
    pointer = load_json(pointer_path, "CURRENT.json")
    required = {
        "manifest_version",
        "schema_version",
        "snapshot_id",
        "created_at",
        "database_path",
        "content_sha256",
    }
    missing = sorted(required - pointer.keys())
    if missing:
        fail(f"CURRENT.json is missing required fields: {', '.join(missing)}")
    if pointer["manifest_version"] != 1 or pointer["schema_version"] != 1:
        fail("unsupported CURRENT.json manifest or schema version")

    snapshot_id = pointer["snapshot_id"]
    database_path = pointer["database_path"]
    content_sha256 = pointer["content_sha256"]
    if not isinstance(snapshot_id, str) or not SNAPSHOT_ID.fullmatch(snapshot_id):
        fail("CURRENT.json snapshot_id is invalid")
    if not isinstance(content_sha256, str) or not SHA256.fullmatch(content_sha256):
        fail("CURRENT.json content_sha256 is invalid")
    if not isinstance(database_path, str):
        fail("CURRENT.json database_path must be a string")

    relative = PurePosixPath(database_path)
    expected_parts = ("snapshots", snapshot_id, "readmodel.duckdb")
    if relative.is_absolute() or relative.parts != expected_parts:
        fail(
            "database_path must be exactly "
            f"snapshots/{snapshot_id}/readmodel.duckdb"
        )

    database = root.joinpath(*relative.parts)
    regular_file_without_symlink(database, "snapshot database")
    resolved_database = database.resolve(strict=True)
    expected_parent = (root / "snapshots" / snapshot_id).resolve(strict=True)
    if resolved_database.parent != expected_parent:
        fail("snapshot database resolves outside its declared snapshot directory")
    actual_sha256 = sha256(resolved_database)
    if actual_sha256 != content_sha256:
        fail("snapshot database SHA-256 does not match CURRENT.json")

    manifest_path = expected_parent / "manifest.json"
    manifest = load_json(manifest_path, "snapshot manifest")
    for key in required:
        if manifest.get(key) != pointer.get(key):
            fail(f"snapshot manifest disagrees with CURRENT.json field: {key}")

    print(
        json.dumps(
            {
                "snapshot_id": snapshot_id,
                "database_path": database_path,
                "content_sha256": actual_sha256,
            },
            sort_keys=True,
        )
    )


if __name__ == "__main__":
    main()

