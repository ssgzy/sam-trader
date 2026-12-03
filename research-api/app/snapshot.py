from __future__ import annotations

import hashlib
import json
import re
import threading
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path, PurePosixPath
from typing import Any, Iterator

import duckdb

from .config import Settings


SHA256_PATTERN = re.compile(r"[0-9a-fA-F]{64}")
SNAPSHOT_ID_PATTERN = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}")
SAFE_DATASET_NAMES = frozenset(
    {
        "instruments",
        "market_bars",
        "market_metrics",
        "fundamentals",
        "news_events",
        "historical_outcomes",
        "provenance_records",
        "quality_results",
        "snapshot_metadata",
        "source_state",
    }
)
REQUIRED_SCHEMA_DATASETS = frozenset(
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


class SnapshotUnavailable(RuntimeError):
    """Raised when the immutable read snapshot cannot be safely opened."""


def utc_now() -> datetime:
    return datetime.now(UTC)


def parse_timestamp(value: Any, field: str) -> datetime:
    if not isinstance(value, str) or not value.strip():
        raise SnapshotUnavailable(f"Snapshot pointer has no valid {field}")
    candidate = value.strip().replace("Z", "+00:00")
    try:
        parsed = datetime.fromisoformat(candidate)
    except ValueError as exc:
        raise SnapshotUnavailable(f"Snapshot pointer has no valid {field}") from exc
    if parsed.tzinfo is None:
        raise SnapshotUnavailable(f"Snapshot pointer {field} must include a timezone")
    return parsed.astimezone(UTC)


@dataclass(frozen=True, slots=True)
class SnapshotManifest:
    manifest_version: int
    schema_version: int
    snapshot_id: str
    created_at: datetime
    database_path: Path
    content_sha256: str | None
    row_counts: dict[str, int]
    schema_versions: dict[str, str]


class SnapshotManager:
    """Resolves CURRENT.json and opens only an in-root DuckDB file read-only."""

    def __init__(self, settings: Settings):
        self.settings = settings
        self._digest_cache: dict[tuple[str, int, int, int, int], str] = {}
        self._digest_lock = threading.Lock()

    def _read_pointer(self) -> dict[str, Any]:
        try:
            stat = self.settings.pointer_path.stat()
            if not self.settings.pointer_path.is_file():
                raise SnapshotUnavailable("Snapshot pointer is not a regular file")
            if stat.st_size <= 0 or stat.st_size > self.settings.max_pointer_bytes:
                raise SnapshotUnavailable("Snapshot pointer size is invalid")
            raw = self.settings.pointer_path.read_bytes()
        except SnapshotUnavailable:
            raise
        except OSError as exc:
            raise SnapshotUnavailable("No research snapshot is available") from exc

        if len(raw) > self.settings.max_pointer_bytes:
            raise SnapshotUnavailable("Snapshot pointer size is invalid")
        try:
            payload = json.loads(raw)
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise SnapshotUnavailable("Snapshot pointer is invalid") from exc
        if not isinstance(payload, dict):
            raise SnapshotUnavailable("Snapshot pointer must be a JSON object")
        return payload

    def load_manifest(self) -> SnapshotManifest:
        payload = self._read_pointer()
        if payload.get("manifest_version") != 1:
            raise SnapshotUnavailable("Unsupported snapshot manifest version")
        if payload.get("schema_version") != 1:
            raise SnapshotUnavailable("Unsupported snapshot schema version")

        snapshot_id = payload.get("snapshot_id")
        if not isinstance(snapshot_id, str) or not SNAPSHOT_ID_PATTERN.fullmatch(snapshot_id):
            raise SnapshotUnavailable("Snapshot pointer has no valid snapshot_id")

        database_value = payload.get("database_path")
        if not isinstance(database_value, str) or not database_value:
            raise SnapshotUnavailable("Snapshot pointer has no database_path")
        logical_path = PurePosixPath(database_value)
        if logical_path.is_absolute() or ".." in logical_path.parts:
            raise SnapshotUnavailable("Snapshot database_path must be relative")
        if logical_path.suffix.lower() not in {".duckdb", ".ddb"}:
            raise SnapshotUnavailable("Snapshot database must be a DuckDB file")

        try:
            root = self.settings.data_root.resolve(strict=True)
            database_path = (root / Path(*logical_path.parts)).resolve(strict=True)
            database_path.relative_to(root)
            if not database_path.is_file():
                raise SnapshotUnavailable("Snapshot database is not a regular file")
        except SnapshotUnavailable:
            raise
        except (OSError, ValueError) as exc:
            raise SnapshotUnavailable("Snapshot database is unavailable") from exc

        digest_value = payload.get("content_sha256")
        digest: str | None = None
        if digest_value is not None:
            if not isinstance(digest_value, str) or not SHA256_PATTERN.fullmatch(digest_value):
                raise SnapshotUnavailable("Snapshot pointer has an invalid content_sha256")
            digest = digest_value.lower()

        row_counts_raw = payload.get("row_counts", {})
        row_counts: dict[str, int] = {}
        if isinstance(row_counts_raw, dict):
            for key, value in list(row_counts_raw.items())[:64]:
                if key in SAFE_DATASET_NAMES and isinstance(value, int) and value >= 0:
                    row_counts[key] = value

        versions_raw = payload.get("schema_versions", {})
        schema_versions: dict[str, str] = {}
        if isinstance(versions_raw, dict):
            for key, value in list(versions_raw.items())[:64]:
                if key in SAFE_DATASET_NAMES and isinstance(value, (str, int)):
                    schema_versions[key] = str(value)[:32]
        if any(schema_versions.get(dataset) != "1" for dataset in REQUIRED_SCHEMA_DATASETS):
            raise SnapshotUnavailable("Snapshot dataset schema versions are incomplete or unsupported")

        manifest = SnapshotManifest(
            manifest_version=1,
            schema_version=1,
            snapshot_id=snapshot_id,
            created_at=parse_timestamp(payload.get("created_at"), "created_at"),
            database_path=database_path,
            content_sha256=digest,
            row_counts=row_counts,
            schema_versions=schema_versions,
        )
        if self.settings.verify_sha256:
            if manifest.content_sha256 is None:
                raise SnapshotUnavailable("Snapshot pointer has no content_sha256")
            self._verify_digest(manifest)
        return manifest

    def _verify_digest(self, manifest: SnapshotManifest) -> None:
        try:
            before = manifest.database_path.stat()
        except OSError as exc:
            raise SnapshotUnavailable("Snapshot database is unavailable") from exc
        key = (
            str(manifest.database_path),
            before.st_dev,
            before.st_ino,
            before.st_size,
            before.st_mtime_ns,
        )
        with self._digest_lock:
            actual = self._digest_cache.get(key)
            if actual is None:
                digest = hashlib.sha256()
                try:
                    with manifest.database_path.open("rb") as handle:
                        while chunk := handle.read(1024 * 1024):
                            digest.update(chunk)
                    after = manifest.database_path.stat()
                except OSError as exc:
                    raise SnapshotUnavailable("Snapshot database is unavailable") from exc
                if (
                    before.st_dev,
                    before.st_ino,
                    before.st_size,
                    before.st_mtime_ns,
                ) != (
                    after.st_dev,
                    after.st_ino,
                    after.st_size,
                    after.st_mtime_ns,
                ):
                    raise SnapshotUnavailable("Snapshot changed during verification")
                actual = digest.hexdigest()
                self._digest_cache = {key: actual}
        if actual != manifest.content_sha256:
            raise SnapshotUnavailable("Snapshot checksum verification failed")

    @contextmanager
    def connect(self) -> Iterator[tuple[SnapshotManifest, duckdb.DuckDBPyConnection]]:
        manifest = self.load_manifest()
        try:
            connection = duckdb.connect(
                database=str(manifest.database_path),
                read_only=True,
                config={
                    "enable_external_access": "false",
                    "autoload_known_extensions": "false",
                    "autoinstall_known_extensions": "false",
                    "allow_unsigned_extensions": "false",
                },
            )
            connection.execute("SELECT 1").fetchone()
        except duckdb.Error as exc:
            raise SnapshotUnavailable("Snapshot database cannot be opened read-only") from exc
        try:
            yield manifest, connection
        finally:
            connection.close()

    def probe(self) -> SnapshotManifest:
        with self.connect() as (manifest, _connection):
            return manifest
