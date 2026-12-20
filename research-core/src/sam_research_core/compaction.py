"""Atomic, deterministic Parquet compaction for the immutable fact store."""

from __future__ import annotations

import contextlib
import os
import re
import shutil
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import duckdb

from .errors import DataQualityError, IntegrityError, ManifestError, SchemaError
from .reader import ResearchStore
from .schema import SCHEMAS
from .storage import (
    FactFile,
    SnapshotMaterializer,
    StoragePolicy,
    _configure_connection,
    _sql_path,
)
from .taxonomy import DATASETS
from .util import (
    DataLayout,
    atomic_write_json,
    fsync_directory,
    fsync_file,
    read_json_object,
    sha256_file,
    utc_now,
    writer_lock,
)

COMPACTION_JOURNAL_NAME = ".compaction-journal.json"
TEMP_PARQUET_PREFIX = ".compact-"
TEMP_PARQUET_SUFFIX = ".parquet.tmp"
_TEMP_PARQUET_PATTERN = re.compile(r"^\.compact-[^/]+\.parquet\.tmp\Z")
_SNAPSHOT_PATTERN = re.compile(r"^s-[0-9a-f]{64}\Z")


@dataclass(frozen=True)
class CompactionPolicy:
    """Thresholds controlling automatic and manual Parquet compaction."""

    min_fact_files: int = 1200
    min_partition_files: int = 2

    def validate(self) -> None:
        if isinstance(self.min_fact_files, bool) or not isinstance(self.min_fact_files, int):
            raise ValueError("min_fact_files must be an integer")
        if self.min_fact_files < 0:
            raise ValueError("min_fact_files must be non-negative")
        if isinstance(self.min_partition_files, bool) or not isinstance(
            self.min_partition_files, int
        ):
            raise ValueError("min_partition_files must be an integer")
        if self.min_partition_files < 2:
            raise ValueError("min_partition_files must be at least 2")


@dataclass(frozen=True)
class CompactionSummary:
    status: str
    reason: str | None
    forced: bool
    dry_run: bool
    snapshot_id: str | None
    fact_set_sha256: str | None
    files_before: int
    files_after: int
    files_removed: int
    superseded_files_deleted: int
    partitions_total: int
    partitions_compacted: int
    bytes_before: int
    bytes_after: int
    duplicate_rows_collapsed: int
    row_counts_before: dict[str, int]
    row_counts_after: dict[str, int]
    quality_summary: dict[str, Any] | None

    def to_dict(self) -> dict[str, Any]:
        return {
            "status": self.status,
            "reason": self.reason,
            "forced": self.forced,
            "dry_run": self.dry_run,
            "snapshot_id": self.snapshot_id,
            "fact_set_sha256": self.fact_set_sha256,
            "files_before": self.files_before,
            "files_after": self.files_after,
            "files_removed": self.files_removed,
            "superseded_files_deleted": self.superseded_files_deleted,
            "partitions_total": self.partitions_total,
            "partitions_compacted": self.partitions_compacted,
            "bytes_before": self.bytes_before,
            "bytes_after": self.bytes_after,
            "duplicate_rows_collapsed": self.duplicate_rows_collapsed,
            "row_counts_before": dict(self.row_counts_before),
            "row_counts_after": dict(self.row_counts_after),
            "quality_summary": self.quality_summary,
        }


@dataclass(frozen=True)
class _PartitionGroup:
    dataset: str
    directory: Path
    paths: tuple[Path, ...]


@dataclass(frozen=True)
class _StagedPartition:
    dataset: str
    temp_path: Path
    final_path: Path
    final_rel: str
    old_paths: tuple[Path, ...]
    fact_file: FactFile


def _ensure_no_symlink_ancestors(root: Path, target: Path) -> None:
    current = target
    while True:
        if current.is_symlink():
            raise IntegrityError(f"symlink is forbidden inside research data root: {current}")
        if current == root:
            return
        parent = current.parent
        if parent == current:
            raise IntegrityError(f"path escapes data root: {target}")
        current = parent


def _safe_fact_path(layout: DataLayout, rel_path: str) -> Path:
    if not isinstance(rel_path, str) or not rel_path:
        raise IntegrityError("fact path must be a non-empty string")
    rel = Path(rel_path)
    if rel.is_absolute() or ".." in rel.parts or len(rel.parts) < 3 or rel.parts[0] != "facts":
        raise IntegrityError(f"unsafe relative fact path: {rel_path}")
    candidate = layout.root / rel
    if candidate.is_symlink():
        raise IntegrityError(f"fact artifact may not be a symlink: {candidate}")
    _ensure_no_symlink_ancestors(layout.root, candidate.parent)
    resolved_facts = layout.facts.resolve(strict=True)
    if resolved_facts not in candidate.resolve().parents:
        raise IntegrityError(f"fact path escapes facts root: {rel_path}")
    return candidate


def _cleanup_stale_compaction_temps(layout: DataLayout) -> int:
    """Remove leftover hidden .compact-*.parquet.tmp files from crashed runs."""

    removed = 0
    touched_dirs: set[Path] = set()
    if not layout.facts.exists():
        return 0
    for path in layout.facts.rglob(f"{TEMP_PARQUET_PREFIX}*{TEMP_PARQUET_SUFFIX}"):
        if not _TEMP_PARQUET_PATTERN.fullmatch(path.name):
            continue
        if path.is_symlink() or not path.is_file():
            raise IntegrityError(f"unexpected non-regular compaction temp entry: {path}")
        _ensure_no_symlink_ancestors(layout.root, path.parent)
        path.unlink()
        touched_dirs.add(path.parent)
        removed += 1
    for directory in sorted(touched_dirs):
        fsync_directory(directory)
    return removed


def recover_interrupted_compaction(layout: DataLayout) -> bool:
    """Recover cleanly from a crash during a prior compaction commit phase.

    Must be called while writer_lock(layout) is held.
    """

    _cleanup_stale_compaction_temps(layout)
    journal_path = layout.root / COMPACTION_JOURNAL_NAME
    if not journal_path.exists():
        return False
    if journal_path.is_symlink() or not journal_path.is_file():
        raise IntegrityError(f"compaction journal must be a regular file: {journal_path}")

    journal = read_json_object(journal_path)
    snapshot_id = journal.get("snapshot_id")
    created_files = journal.get("created_files")
    superseded_files = journal.get("superseded_files")
    if (
        not isinstance(snapshot_id, str)
        or not _SNAPSHOT_PATTERN.fullmatch(snapshot_id)
        or not isinstance(created_files, list)
        or not isinstance(superseded_files, list)
        or any(not isinstance(item, str) for item in created_files)
        or any(not isinstance(item, str) for item in superseded_files)
    ):
        raise ManifestError("invalid compaction recovery journal")

    current_manifest: dict[str, Any] | None = None
    if layout.current.exists():
        current_manifest = read_json_object(layout.current)

    protected = {
        str(item["path"])
        for item in (current_manifest.get("fact_files", []) if current_manifest else [])
        if isinstance(item, dict) and isinstance(item.get("path"), str)
    }

    touched_dirs: set[Path] = set()
    if current_manifest is not None and current_manifest.get("snapshot_id") == snapshot_id:
        # Commit succeeded (CURRENT.json points to the compacted snapshot): roll forward
        # by removing any remaining superseded Parquet files not referenced by CURRENT.json.
        for rel in superseded_files:
            if rel in protected:
                continue
            target = _safe_fact_path(layout, rel)
            if target.exists():
                if not target.is_file():
                    raise IntegrityError(f"superseded fact entry is not a regular file: {target}")
                target.unlink()
                touched_dirs.add(target.parent)
    else:
        # Commit did not switch CURRENT.json: verify all original superseded files still
        # exist before removing any newly promoted compacted files.
        for rel in superseded_files:
            target = _safe_fact_path(layout, rel)
            if not target.is_file():
                raise IntegrityError(
                    f"cannot roll back interrupted compaction; missing original fact file: {rel}"
                )
        superseded_set = set(superseded_files)
        for rel in created_files:
            if rel in protected or rel in superseded_set:
                continue
            target = _safe_fact_path(layout, rel)
            if target.exists():
                if not target.is_file():
                    raise IntegrityError(f"compacted fact entry is not a regular file: {target}")
                target.unlink()
                touched_dirs.add(target.parent)

    for directory in sorted(touched_dirs):
        fsync_directory(directory)
    journal_path.unlink()
    fsync_directory(layout.root)
    return True


def _staging_table_sql(dataset: str, table_name: str) -> str:
    schema = SCHEMAS[dataset]
    declarations = []
    for column in schema.columns:
        nullable = "" if column.nullable else " NOT NULL"
        declarations.append(f'"{column.name}" {column.sql_type}{nullable}')
    return f'CREATE TABLE "{table_name}" ({", ".join(declarations)})'


class FactCompactor:
    """Compact multi-file Parquet partitions atomically with zero data loss."""

    def __init__(
        self,
        data_root: str | os.PathLike[str],
        *,
        storage_policy: StoragePolicy | None = None,
        compaction_policy: CompactionPolicy | None = None,
    ):
        self.layout = DataLayout.from_path(data_root)
        self.storage_policy = storage_policy or StoragePolicy()
        self.compaction_policy = compaction_policy or CompactionPolicy()
        self.storage_policy.validate()
        self.compaction_policy.validate()
        self._materializer = SnapshotMaterializer(self.layout.root, self.storage_policy)

    def compact(self, *, force: bool = False, dry_run: bool = False) -> CompactionSummary:
        if dry_run:
            return self._compact_locked(force=force, dry_run=True)
        with writer_lock(self.layout):
            recover_interrupted_compaction(self.layout)
            return self._compact_locked(force=force, dry_run=False)

    def _scan_partitions(self) -> tuple[list[Path], list[_PartitionGroup]]:
        if not self.layout.facts.exists():
            return [], []
        parquet_files = sorted(self.layout.facts.rglob("*.parquet"))
        grouped: dict[tuple[str, Path], list[Path]] = {}
        for path in parquet_files:
            if path.is_symlink() or not path.is_file():
                raise IntegrityError(f"fact artifact must be a regular non-symlink file: {path}")
            _ensure_no_symlink_ancestors(self.layout.root, path.parent)
            relative = path.relative_to(self.layout.root)
            if len(relative.parts) < 3 or relative.parts[0] != "facts":
                raise IntegrityError(f"fact file is outside the expected layout: {path}")
            dataset = relative.parts[1]
            if dataset not in SCHEMAS:
                raise SchemaError(f"unknown dataset directory: {dataset}")
            grouped.setdefault((dataset, path.parent), []).append(path)
        groups = [
            _PartitionGroup(dataset=dataset, directory=directory, paths=tuple(paths))
            for (dataset, directory), paths in sorted(
                grouped.items(), key=lambda item: (item[0][0], item[0][1])
            )
        ]
        return parquet_files, groups

    def _compact_locked(self, *, force: bool, dry_run: bool) -> CompactionSummary:
        parquet_files, groups = self._scan_partitions()
        files_before = len(parquet_files)
        bytes_before = sum(path.stat().st_size for path in parquet_files)
        candidates = [
            group
            for group in groups
            if len(group.paths) >= self.compaction_policy.min_partition_files
        ]

        if not force and files_before < self.compaction_policy.min_fact_files:
            return CompactionSummary(
                status="skipped",
                reason="below_threshold",
                forced=force,
                dry_run=dry_run,
                snapshot_id=self._current_snapshot_id(),
                fact_set_sha256=self._current_fact_set_sha256(),
                files_before=files_before,
                files_after=files_before,
                files_removed=0,
                superseded_files_deleted=0,
                partitions_total=len(groups),
                partitions_compacted=0,
                bytes_before=bytes_before,
                bytes_after=bytes_before,
                duplicate_rows_collapsed=0,
                row_counts_before=self._current_row_counts(),
                row_counts_after=self._current_row_counts(),
                quality_summary=None,
            )

        if not candidates:
            return CompactionSummary(
                status="noop",
                reason="no_multi_file_partitions",
                forced=force,
                dry_run=dry_run,
                snapshot_id=self._current_snapshot_id(),
                fact_set_sha256=self._current_fact_set_sha256(),
                files_before=files_before,
                files_after=files_before,
                files_removed=0,
                superseded_files_deleted=0,
                partitions_total=len(groups),
                partitions_compacted=0,
                bytes_before=bytes_before,
                bytes_after=bytes_before,
                duplicate_rows_collapsed=0,
                row_counts_before=self._current_row_counts(),
                row_counts_after=self._current_row_counts(),
                quality_summary=None,
            )

        if dry_run:
            removable = sum(len(group.paths) - 1 for group in candidates)
            return CompactionSummary(
                status="dry_run",
                reason=None,
                forced=force,
                dry_run=True,
                snapshot_id=self._current_snapshot_id(),
                fact_set_sha256=self._current_fact_set_sha256(),
                files_before=files_before,
                files_after=files_before - removable,
                files_removed=removable,
                superseded_files_deleted=0,
                partitions_total=len(groups),
                partitions_compacted=len(candidates),
                bytes_before=bytes_before,
                bytes_after=bytes_before,
                duplicate_rows_collapsed=0,
                row_counts_before=self._current_row_counts(),
                row_counts_after=self._current_row_counts(),
                quality_summary=None,
            )

        self._check_compaction_capacity(bytes_before)

        created_temps: list[Path] = []
        temp_snapshot_dir: Path | None = None
        journal_path = self.layout.root / COMPACTION_JOURNAL_NAME
        journal_written = False

        try:
            (
                final_fact_files,
                source_path_map,
                staged_entries,
                pre_paths_by_dataset,
                pre_rows_by_dataset,
                dup_rows_by_dataset,
            ) = self._stage_partitions(groups, created_temps)

            final_fact_files.sort(key=lambda item: self.layout.root / item.path)
            bytes_after = sum(item.bytes for item in final_fact_files)
            if len(final_fact_files) > self.storage_policy.max_fact_files:
                raise DataQualityError(
                    "compacted fact file count still exceeds limit: "
                    f"{len(final_fact_files)} > {self.storage_policy.max_fact_files}"
                )
            if bytes_after > self.storage_policy.max_fact_bytes:
                raise DataQualityError(
                    "compacted fact byte size still exceeds limit: "
                    f"{bytes_after} > {self.storage_policy.max_fact_bytes}"
                )
            self._materializer._check_capacity(final_fact_files)

            fact_set_sha256, snapshot_id = self._materializer._snapshot_identity(final_fact_files)
            final_snapshot_dir = self.layout.snapshots / snapshot_id
            created_at = utc_now()
            temp_snapshot_dir = Path(
                tempfile.mkdtemp(prefix=".building-", dir=self.layout.snapshots)
            )
            database_path = temp_snapshot_dir / "readmodel.duckdb"
            row_counts, quality_summary = self._materializer._build_database(
                database_path,
                final_fact_files,
                snapshot_id,
                fact_set_sha256,
                created_at,
                source_paths=source_path_map,
            )
            self._verify_equivalence(
                database_path,
                pre_paths_by_dataset=pre_paths_by_dataset,
                pre_rows_by_dataset=pre_rows_by_dataset,
                dup_rows_by_dataset=dup_rows_by_dataset,
                post_rows_by_dataset=row_counts,
            )
            fsync_file(database_path)
            database_sha256 = sha256_file(database_path)
            manifest = self._materializer._build_manifest(
                snapshot_id=snapshot_id,
                created_at=created_at,
                database_sha256=database_sha256,
                fact_set_sha256=fact_set_sha256,
                fact_files=final_fact_files,
                row_counts=row_counts,
                quality_summary=quality_summary,
            )
            atomic_write_json(temp_snapshot_dir / "manifest.json", manifest)
            os.chmod(database_path, 0o444)
            os.chmod(temp_snapshot_dir / "manifest.json", 0o444)
            fsync_directory(temp_snapshot_dir)

            created_files = [
                entry.final_rel
                for entry in staged_entries
                if entry.final_path not in entry.old_paths
            ]
            superseded_files = [
                old_path.relative_to(self.layout.root).as_posix()
                for entry in staged_entries
                for old_path in entry.old_paths
                if old_path != entry.final_path
            ]

            atomic_write_json(
                journal_path,
                {
                    "snapshot_id": snapshot_id,
                    "created_files": created_files,
                    "superseded_files": superseded_files,
                },
            )
            journal_written = True

            if final_snapshot_dir.exists():
                manifest = self._materializer._verify_existing_snapshot(
                    final_snapshot_dir, snapshot_id
                )
                shutil.rmtree(temp_snapshot_dir)
                temp_snapshot_dir = None
            else:
                os.rename(temp_snapshot_dir, final_snapshot_dir)
                temp_snapshot_dir = None
                fsync_directory(self.layout.snapshots)

            promoted_dirs: set[Path] = set()
            for entry in staged_entries:
                if entry.final_path in entry.old_paths:
                    with contextlib.suppress(FileNotFoundError):
                        entry.temp_path.unlink()
                    continue
                os.replace(entry.temp_path, entry.final_path)
                promoted_dirs.add(entry.final_path.parent)
            for directory in sorted(promoted_dirs):
                fsync_directory(directory)

            atomic_write_json(self.layout.current, manifest)
            ResearchStore(self.layout.root).verify()

            live_manifest = read_json_object(self.layout.current)
            protected = {
                str(item["path"])
                for item in live_manifest.get("fact_files", [])
                if isinstance(item, dict) and isinstance(item.get("path"), str)
            }
            gc_dirs: set[Path] = set()
            removed_count = 0
            for rel in superseded_files:
                if rel in protected:
                    raise IntegrityError(
                        f"refusing to delete fact file still referenced by CURRENT.json: {rel}"
                    )
                target = _safe_fact_path(self.layout, rel)
                if target.exists():
                    target.unlink()
                    gc_dirs.add(target.parent)
                    removed_count += 1
            for directory in sorted(gc_dirs):
                fsync_directory(directory)

            self._materializer._apply_retention(snapshot_id)
            journal_path.unlink()
            fsync_directory(self.layout.root)

            return CompactionSummary(
                status="compacted",
                reason=None,
                forced=force,
                dry_run=False,
                snapshot_id=snapshot_id,
                fact_set_sha256=fact_set_sha256,
                files_before=files_before,
                files_after=len(final_fact_files),
                files_removed=files_before - len(final_fact_files),
                superseded_files_deleted=removed_count,
                partitions_total=len(groups),
                partitions_compacted=len(staged_entries),
                bytes_before=bytes_before,
                bytes_after=bytes_after,
                duplicate_rows_collapsed=sum(dup_rows_by_dataset.values()),
                row_counts_before=pre_rows_by_dataset,
                row_counts_after=row_counts,
                quality_summary=manifest.get("quality_summary", quality_summary),
            )
        except Exception:
            if temp_snapshot_dir is not None and temp_snapshot_dir.exists():
                shutil.rmtree(temp_snapshot_dir)
            for temp_path in created_temps:
                with contextlib.suppress(FileNotFoundError):
                    temp_path.unlink()
            if journal_written and journal_path.exists():
                with contextlib.suppress(Exception):
                    recover_interrupted_compaction(self.layout)
            raise

    def _stage_partitions(
        self,
        groups: list[_PartitionGroup],
        created_temps: list[Path],
    ) -> tuple[
        list[FactFile],
        dict[str, Path],
        list[_StagedPartition],
        dict[str, list[Path]],
        dict[str, int],
        dict[str, int],
    ]:
        final_fact_files: list[FactFile] = []
        source_path_map: dict[str, Path] = {}
        staged_entries: list[_StagedPartition] = []
        pre_paths_by_dataset: dict[str, list[Path]] = {dataset: [] for dataset in DATASETS}
        pre_rows_by_dataset: dict[str, int] = {dataset: 0 for dataset in DATASETS}
        dup_rows_by_dataset: dict[str, int] = {dataset: 0 for dataset in DATASETS}

        connection = duckdb.connect(":memory:")
        try:
            _configure_connection(
                connection, self.storage_policy, self.layout.root / ".duckdb-tmp"
            )
            for group in groups:
                pre_paths_by_dataset[group.dataset].extend(group.paths)
                if len(group.paths) < self.compaction_policy.min_partition_files:
                    for path in group.paths:
                        fact_file = self._materializer._inspect_fact_file(connection, path)
                        final_fact_files.append(fact_file)
                        pre_rows_by_dataset[group.dataset] += fact_file.rows
                    continue

                staged, raw_rows, dup_rows = self._compact_partition(
                    connection, group, created_temps
                )
                pre_rows_by_dataset[group.dataset] += raw_rows
                dup_rows_by_dataset[group.dataset] += dup_rows
                final_fact_files.append(staged.fact_file)
                source_path_map[staged.final_rel] = staged.temp_path
                staged_entries.append(staged)
        finally:
            connection.close()

        return (
            final_fact_files,
            source_path_map,
            staged_entries,
            pre_paths_by_dataset,
            pre_rows_by_dataset,
            dup_rows_by_dataset,
        )

    def _compact_partition(
        self,
        connection: duckdb.DuckDBPyConnection,
        group: _PartitionGroup,
        created_temps: list[Path],
    ) -> tuple[_StagedPartition, int, int]:
        dataset = group.dataset
        schema = SCHEMAS[dataset]
        input_infos = [
            self._materializer._inspect_fact_file(connection, path) for path in group.paths
        ]
        raw_rows = sum(info.rows for info in input_infos)

        columns = ", ".join(f'"{name}"' for name in schema.column_names)
        path_list = ", ".join(_sql_path(path) for path in group.paths)

        connection.execute('DROP TABLE IF EXISTS "_compact_stage"')
        connection.execute(f'DROP TABLE IF EXISTS "{dataset}"')
        connection.execute(_staging_table_sql(dataset, "_compact_stage"))
        connection.execute(
            f'INSERT INTO "_compact_stage" ({columns}) '
            f"SELECT {columns} FROM read_parquet([{path_list}], hive_partitioning = false)"
        )

        conflict = connection.execute(
            'SELECT fact_id FROM "_compact_stage" '
            "GROUP BY fact_id HAVING count(DISTINCT payload_sha256) > 1 LIMIT 1"
        ).fetchone()
        if conflict is not None:
            raise IntegrityError(
                f"conflicting duplicate fact_id {conflict[0]} in partition {group.directory}"
            )

        counts_row = connection.execute(
            'SELECT count(*), count(DISTINCT fact_id) FROM "_compact_stage"'
        ).fetchone()
        assert counts_row is not None
        stage_total, stage_distinct = int(counts_row[0]), int(counts_row[1])
        if stage_total != raw_rows or stage_distinct <= 0:
            raise IntegrityError(
                f"unexpected row count while staging partition {group.directory}: "
                f"stage_total={stage_total}, expected={raw_rows}, distinct={stage_distinct}"
            )
        duplicates = stage_total - stage_distinct

        connection.execute(schema.create_sql())
        connection.execute(
            f'INSERT INTO "{dataset}" ({columns}) '
            f"SELECT {columns} FROM ("
            f"SELECT {columns}, row_number() OVER ("
            'PARTITION BY "fact_id" ORDER BY "ingested_at" DESC'
            ') AS _dedup_rank FROM "_compact_stage"'
            ") WHERE _dedup_rank = 1"
        )

        descriptor, raw_temp = tempfile.mkstemp(
            prefix=TEMP_PARQUET_PREFIX,
            suffix=TEMP_PARQUET_SUFFIX,
            dir=group.directory,
        )
        os.close(descriptor)
        temp_path = Path(raw_temp)
        temp_path.unlink()
        created_temps.append(temp_path)

        connection.execute(
            f'COPY (SELECT {columns} FROM "{dataset}" '
            f'ORDER BY "{schema.event_column}" ASC, "fact_id" ASC) '
            f"TO {_sql_path(temp_path)} "
            "(FORMAT PARQUET, COMPRESSION ZSTD, ROW_GROUP_SIZE 100000)"
        )
        connection.execute(f'DROP TABLE IF EXISTS "{dataset}"')
        connection.execute('DROP TABLE IF EXISTS "_compact_stage"')

        fsync_file(temp_path)
        content_sha = sha256_file(temp_path)
        final_path = group.directory / f"part-{content_sha}.parquet"
        final_rel = final_path.relative_to(self.layout.root).as_posix()

        fact_file = self._materializer._inspect_fact_file(
            connection,
            temp_path,
            dataset_override=dataset,
            relative_override=final_rel,
        )
        if fact_file.rows != stage_distinct or fact_file.sha256 != content_sha:
            raise IntegrityError(
                f"compacted artifact verification mismatch for {group.directory}: "
                f"rows={fact_file.rows} (expected {stage_distinct})"
            )

        return (
            _StagedPartition(
                dataset=dataset,
                temp_path=temp_path,
                final_path=final_path,
                final_rel=final_rel,
                old_paths=group.paths,
                fact_file=fact_file,
            ),
            raw_rows,
            duplicates,
        )

    def _verify_equivalence(
        self,
        database_path: Path,
        *,
        pre_paths_by_dataset: dict[str, list[Path]],
        pre_rows_by_dataset: dict[str, int],
        dup_rows_by_dataset: dict[str, int],
        post_rows_by_dataset: dict[str, int],
    ) -> None:
        connection = duckdb.connect(":memory:")
        try:
            _configure_connection(
                connection, self.storage_policy, self.layout.root / ".duckdb-tmp"
            )
            connection.execute(f"ATTACH {_sql_path(database_path)} AS post (READ_ONLY)")
            for dataset in DATASETS:
                expected_rows = pre_rows_by_dataset[dataset] - dup_rows_by_dataset[dataset]
                actual_rows = post_rows_by_dataset[dataset]
                if actual_rows != expected_rows:
                    raise IntegrityError(
                        f"compaction row count mismatch for {dataset}: "
                        f"before={pre_rows_by_dataset[dataset]}, "
                        f"duplicates={dup_rows_by_dataset[dataset]}, after={actual_rows}"
                    )
                pre_paths = pre_paths_by_dataset[dataset]
                if not pre_paths:
                    continue
                path_list = ", ".join(_sql_path(path) for path in pre_paths)
                if dup_rows_by_dataset[dataset] == 0:
                    columns = ", ".join(f'"{name}"' for name in SCHEMAS[dataset].column_names)
                    missing = connection.execute(
                        f"SELECT count(*) FROM ("
                        f"SELECT {columns} FROM read_parquet([{path_list}], hive_partitioning = false) "
                        f'EXCEPT SELECT {columns} FROM post."{dataset}")'
                    ).fetchone()[0]
                    extra = connection.execute(
                        f"SELECT count(*) FROM ("
                        f'SELECT {columns} FROM post."{dataset}" '
                        f"EXCEPT SELECT {columns} FROM read_parquet([{path_list}], hive_partitioning = false))"
                    ).fetchone()[0]
                else:
                    missing = connection.execute(
                        f"SELECT count(*) FROM ("
                        f"SELECT DISTINCT fact_id, payload_sha256 "
                        f"FROM read_parquet([{path_list}], hive_partitioning = false) "
                        f'EXCEPT SELECT fact_id, payload_sha256 FROM post."{dataset}")'
                    ).fetchone()[0]
                    extra = connection.execute(
                        f"SELECT count(*) FROM ("
                        f'SELECT fact_id, payload_sha256 FROM post."{dataset}" '
                        f"EXCEPT SELECT DISTINCT fact_id, payload_sha256 "
                        f"FROM read_parquet([{path_list}], hive_partitioning = false))"
                    ).fetchone()[0]
                if missing != 0 or extra != 0:
                    raise IntegrityError(
                        f"compaction semantic equivalence failed for {dataset}: "
                        f"missing={missing}, extra={extra}"
                    )
        finally:
            connection.close()

    def _check_compaction_capacity(self, bytes_before: int) -> None:
        usage = shutil.disk_usage(self.layout.root)
        projected_overhead = max(64 * 1024**2, bytes_before * 3)
        required = self.storage_policy.min_free_bytes + projected_overhead
        if usage.free < required:
            raise DataQualityError(
                "insufficient disk for atomic compaction: "
                f"free={usage.free}, required={required} (includes retained free-space floor)"
            )

    def _current_manifest_or_none(self) -> dict[str, Any] | None:
        if not self.layout.current.exists():
            return None
        try:
            return read_json_object(self.layout.current)
        except ManifestError:
            return None

    def _current_snapshot_id(self) -> str | None:
        manifest = self._current_manifest_or_none()
        value = manifest.get("snapshot_id") if manifest else None
        return value if isinstance(value, str) else None

    def _current_fact_set_sha256(self) -> str | None:
        manifest = self._current_manifest_or_none()
        value = manifest.get("fact_set_sha256") if manifest else None
        return value if isinstance(value, str) else None

    def _current_row_counts(self) -> dict[str, int]:
        manifest = self._current_manifest_or_none()
        raw = manifest.get("row_counts") if manifest else None
        if not isinstance(raw, dict):
            return {}
        return {
            dataset: int(raw[dataset])
            for dataset in DATASETS
            if dataset in raw and isinstance(raw[dataset], int)
        }
