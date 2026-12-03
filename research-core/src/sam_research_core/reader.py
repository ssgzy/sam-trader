"""Integrity-checked, point-in-time access to a published read model."""

from __future__ import annotations

import os
from datetime import datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

import duckdb

from .errors import IntegrityError, ManifestError
from .schema import MANIFEST_VERSION, SCHEMA_VERSION, SCHEMAS
from .util import DataLayout, parse_timestamp, read_json_object, sha256_file


class ResearchStore:
    def __init__(self, data_root: str | os.PathLike[str], verify_digest: bool = True):
        self.layout = DataLayout.from_path(data_root)
        self.manifest = self._load_manifest(verify_digest=verify_digest)
        self.database_path = self.layout.root / self.manifest["database_path"]

    def _load_manifest(self, verify_digest: bool) -> dict[str, Any]:
        manifest = read_json_object(self.layout.current)
        required = {
            "manifest_version",
            "schema_version",
            "snapshot_id",
            "created_at",
            "database_path",
            "content_sha256",
            "fact_set_sha256",
            "row_counts",
        }
        missing = required - set(manifest)
        if missing:
            raise ManifestError(f"CURRENT.json missing fields: {sorted(missing)}")
        if manifest["manifest_version"] != MANIFEST_VERSION:
            raise ManifestError("unsupported manifest version")
        if manifest["schema_version"] != SCHEMA_VERSION:
            raise ManifestError("unsupported schema version")
        parse_timestamp(manifest["created_at"], "created_at")

        relative = Path(str(manifest["database_path"]))
        if relative.is_absolute() or ".." in relative.parts:
            raise ManifestError("database_path must be a safe relative path")
        database = (self.layout.root / relative).resolve()
        snapshot_directory = (self.layout.snapshots / manifest["snapshot_id"]).resolve()
        if database.parent != snapshot_directory or database.name != "readmodel.duckdb":
            raise ManifestError("database_path does not match snapshot_id")
        if database.is_symlink() or not database.is_file():
            raise IntegrityError("published database is not a regular file")
        if verify_digest and sha256_file(database) != manifest["content_sha256"]:
            raise IntegrityError("published database digest mismatch")
        return manifest

    def connect(self) -> duckdb.DuckDBPyConnection:
        return duckdb.connect(str(self.database_path), read_only=True)

    def query_as_of(
        self,
        dataset: str,
        as_of: str | datetime,
        *,
        symbol: str | None = None,
        limit: int = 1000,
    ) -> list[dict[str, Any]]:
        if dataset not in SCHEMAS:
            raise ValueError(f"unknown dataset: {dataset}")
        if not 1 <= limit <= 10_000:
            raise ValueError("limit must be between 1 and 10000")
        cutoff = parse_timestamp(as_of, "as_of")
        sql = f'SELECT * FROM "{dataset}_as_of"(?)'
        parameters: list[Any] = [cutoff]
        if symbol is not None:
            if "symbol" not in SCHEMAS[dataset].column_names:
                raise ValueError(f"{dataset} has no symbol field")
            sql += " WHERE symbol = ?"
            parameters.append(symbol)
        sql += " ORDER BY event_time, fact_id LIMIT ?"
        parameters.append(limit)
        connection = self.connect()
        try:
            cursor = connection.execute(sql, parameters)
            names = [item[0] for item in cursor.description]
            return [dict(zip(names, row, strict=True)) for row in cursor.fetchall()]
        finally:
            connection.close()

    def verify(self) -> dict[str, Any]:
        connection = self.connect()
        try:
            integrity = connection.execute("PRAGMA database_size").fetchone()
            counts = {
                dataset: connection.execute(f'SELECT count(*) FROM "{dataset}"').fetchone()[0]
                for dataset in SCHEMAS
            }
        finally:
            connection.close()
        if counts != self.manifest["row_counts"]:
            raise IntegrityError("manifest row_counts do not match the database")
        return {
            "status": "ok",
            "snapshot_id": self.manifest["snapshot_id"],
            "row_counts": counts,
            "database_size": str(integrity[1]) if integrity else None,
        }


def json_compatible(value: Any) -> Any:
    if isinstance(value, datetime):
        return value.isoformat().replace("+00:00", "Z")
    if isinstance(value, Decimal):
        return format(value, "f")
    return str(value)

