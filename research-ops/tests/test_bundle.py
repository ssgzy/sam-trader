from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
import tempfile
import types
import unittest
from datetime import UTC, datetime, timedelta
from pathlib import Path


BUNDLE = Path(__file__).resolve().parents[1]
PROJECT = BUNDLE.parent


class BundleTests(unittest.TestCase):
    def run_script(self, name: str, *arguments: str, env: dict[str, str] | None = None):
        merged = os.environ.copy()
        merged["SAM_RESEARCH_ALLOW_TEST_ROOT"] = "1"
        if env:
            merged.update(env)
        return subprocess.run(
            [str(BUNDLE / "bin" / name), *arguments],
            check=True,
            capture_output=True,
            text=True,
            env=merged,
        )

    @staticmethod
    def create_snapshot(root: Path, ordinal: int) -> dict[str, object]:
        database_bytes = f"bounded-test-{ordinal}".encode()
        content_sha256 = hashlib.sha256(database_bytes).hexdigest()
        snapshot_id = f"s-{hashlib.sha256(f'snapshot-{ordinal}'.encode()).hexdigest()}"
        relative = f"snapshots/{snapshot_id}/readmodel.duckdb"
        directory = root / "snapshots" / snapshot_id
        directory.mkdir(parents=True)
        database = root / relative
        database.write_bytes(database_bytes)
        created = datetime(2026, 1, 1, tzinfo=UTC) + timedelta(hours=ordinal)
        manifest = {
            "manifest_version": 1,
            "schema_version": 1,
            "snapshot_id": snapshot_id,
            "created_at": created.isoformat().replace("+00:00", "Z"),
            "database_path": relative,
            "content_sha256": content_sha256,
            "fact_set_sha256": "0" * 64,
            "fact_files": [],
            "fact_watermark": {},
            "row_counts": {},
            "schema_versions": {},
            "quality_summary": {},
        }
        manifest_path = directory / "manifest.json"
        manifest_path.write_text(json.dumps(manifest) + "\n", encoding="utf-8")
        database.chmod(0o444)
        manifest_path.chmod(0o444)
        return manifest

    def test_pointer_hash_and_retention(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            for name in ("facts", "snapshots", "staging", "receipts"):
                (root / name).mkdir()
            (root / "staging" / "incoming").mkdir()
            (root / "receipts" / "incoming").mkdir()
            (root / "receipts" / "processed").mkdir()
            manifests = [self.create_snapshot(root, value) for value in range(3)]
            pointer = root / "CURRENT.json"
            pointer.write_text(json.dumps(manifests[-1]) + "\n", encoding="utf-8")
            pointer.chmod(0o640)

            verified = self.run_script(
                "verify-current.py", "--data-root", str(root)
            )
            self.assertEqual(json.loads(verified.stdout)["snapshot_id"], manifests[-1]["snapshot_id"])

            guarded = self.run_script(
                "storage-guard.py",
                "--data-root",
                str(root),
                "--prune",
                env={
                    "SAM_RESEARCH_KEEP_SNAPSHOTS": "2",
                    "SAM_RESEARCH_MIN_FREE_BYTES": "1",
                    "SAM_RESEARCH_MAX_DATA_BYTES": str(1024 * 1024),
                    "SAM_RESEARCH_MAX_FACT_BYTES": str(1024 * 1024),
                    "SAM_RESEARCH_MAX_SNAPSHOT_BYTES": str(1024 * 1024),
                    "SAM_RESEARCH_MAX_STAGING_BYTES": str(1024 * 1024),
                    "SAM_RESEARCH_MAX_RECEIPT_BYTES": str(1024 * 1024),
                },
            )
            result = json.loads(guarded.stdout)
            self.assertEqual(result["removedSnapshots"], [manifests[0]["snapshot_id"]])
            self.assertTrue((root / manifests[-1]["database_path"]).is_file())

    def test_nginx_render_is_idempotent_and_keeps_guards(self):
        with tempfile.TemporaryDirectory() as temporary:
            first = Path(temporary) / "first.conf"
            second = Path(temporary) / "second.conf"
            arguments = (
                "--input",
                str(PROJECT / "dashboard" / "nginx.conf"),
                "--output",
                str(first),
                "--upstream",
                str(BUNDLE / "nginx" / "research-upstream.conf.inc"),
                "--location",
                str(BUNDLE / "nginx" / "research-location.conf.inc"),
            )
            self.run_script("render-nginx.py", *arguments)
            second_arguments = list(arguments)
            second_arguments[1] = str(first)
            second_arguments[3] = str(second)
            self.run_script("render-nginx.py", *second_arguments)
            self.assertEqual(first.read_bytes(), second.read_bytes())
            rendered = first.read_text(encoding="utf-8")
            self.assertIn("listen 8088 default_server;", rendered)
            self.assertIn("location ^~ /api/research/", rendered)
            self.assertNotIn("server_name dashboard.sammier.com", rendered)

    def test_compose_pipeline_isolation(self):
        environment = os.environ.copy()
        environment.update(
            {
                "SAM_RESEARCH_UID": "1000",
                "SAM_RESEARCH_GID": "1000",
                "SAM_RESEARCH_API_CONTEXT": "/tmp/research-api",
                "SAM_RESEARCH_CORE_CONTEXT": "/tmp/research-core",
                "SAM_RESEARCH_WORKER_CONTEXT": "/tmp/research-worker",
                "SAM_RESEARCH_DATA_ROOT": "/tmp/sam-trader-data",
            }
        )
        completed = subprocess.run(
            [
                "docker",
                "compose",
                "--profile",
                "research-worker",
                "--profile",
                "research-ingest",
                "--profile",
                "research-refresh",
                "--profile",
                "research-compact",
                "--profile",
                "research-bootstrap",
                "-f",
                str(BUNDLE / "compose.phase4.yaml"),
                "config",
                "--format",
                "json",
            ],
            check=True,
            capture_output=True,
            text=True,
            env=environment,
        )
        services = json.loads(completed.stdout)["services"]
        self.assertEqual(
            set(services["sam-research-api"]["networks"]), {"dashboard_internal"}
        )
        self.assertFalse(services["sam-research-api"].get("ports"))
        worker = services["sam-research-worker"]
        self.assertEqual(set(worker["networks"]), {"research_egress"})
        self.assertEqual(worker["image"], "sam-research-worker:1.0.0")
        mounts = {mount["target"]: mount["source"] for mount in worker["volumes"]}
        self.assertEqual(set(mounts), {"/staging", "/receipts"})
        self.assertTrue(mounts["/staging"].endswith("/staging/incoming"))
        self.assertTrue(mounts["/receipts"].endswith("/receipts/incoming"))
        self.assertNotIn("/receipts/processed", json.dumps(worker))
        for name in (
            "sam-research-ingest",
            "sam-research-materializer",
            "sam-research-compactor",
            "sam-research-bootstrap",
        ):
            self.assertEqual(services[name]["network_mode"], "none")
            self.assertFalse(services[name].get("ports"))
            self.assertTrue(services[name].get("read_only"))
        compactor_command = services["sam-research-compactor"]["command"]
        self.assertEqual(compactor_command[0:3], ["compact", "--data-root", "/data"])
        for flag in (
            "--min-free-bytes",
            "--max-fact-bytes",
            "--max-fact-files",
            "--retain-snapshots",
            "--min-fact-files",
            "--min-partition-files",
        ):
            self.assertIn(flag, compactor_command)
        refresh_script = (BUNDLE / "bin" / "run-research-refresh.sh").read_text(encoding="utf-8")
        self.assertIn("sam-research-compactor", refresh_script)
        self.assertIn("--force-compact", refresh_script)
        ingest_command = services["sam-research-ingest"]["command"]
        self.assertEqual(ingest_command[0:3], ["ingest-staging", "--data-root", "/data"])
        for flag in (
            "--max-batch-bytes",
            "--max-receipt-bytes",
            "--max-records",
            "--max-line-bytes",
            "--max-receipts",
            "--max-future-seconds",
        ):
            self.assertIn(flag, ingest_command)
        serialized = json.dumps(services, sort_keys=True).lower()
        self.assertNotIn("/var/run/docker.sock", serialized)
        self.assertNotIn("sam-trader_default", serialized)
        self.assertNotIn("freqtrade", serialized)

    def test_deploy_rollback_and_nginx_validation_are_identity_safe(self):
        deploy = (BUNDLE / "deploy-pi.sh").read_text(encoding="utf-8")
        self.assertGreaterEqual(
            deploy.count("env -u DOCKER_HOST -u DOCKER_CONTEXT"), 3
        )
        self.assertIn('chmod 0644 "${candidate}"', deploy)
        self.assertIn(
            "--entrypoint nginx sam-dashboard-web:1.0.0 -t",
            deploy,
        )
        self.assertIn(
            'env -u DOCKER_HOST -u DOCKER_CONTEXT "${OPS_TARGET}/verify-pi.sh"',
            deploy,
        )
        verify = (BUNDLE / "verify-pi.sh").read_text(encoding="utf-8")
        self.assertIn("for method in POST PUT PATCH DELETE; do", verify)
        self.assertIn("curl -sS --head --max-time 5", verify)
        self.assertNotIn("POST PUT PATCH DELETE HEAD", verify)

    def test_reviewed_worker_receipt_matches_offline_core_contract(self):
        worker_source = PROJECT / "research-worker" / "src"
        worker_tests = PROJECT / "research-worker" / "tests"
        core_source = PROJECT / "research-core" / "src"
        self.assertTrue(worker_source.is_dir())
        self.assertTrue(core_source.is_dir())
        sys.path[:0] = [str(worker_source), str(worker_tests), str(core_source)]
        sys.modules.setdefault("duckdb", types.ModuleType("duckdb"))
        try:
            import test_collector
            from sam_research_core.errors import ManifestError
            from sam_research_core.staging import StagingConsumer
            from sam_research_worker.collector import collect

            contract_now = datetime.now(UTC).replace(microsecond=0)
            test_collector.NOW = contract_now

            with tempfile.TemporaryDirectory() as temporary:
                root = Path(temporary)
                staging = root / "staging" / "incoming"
                receipts = root / "receipts" / "incoming"
                processed = root / "receipts" / "processed"
                staging.mkdir(parents=True)
                receipts.mkdir(parents=True)
                processed.mkdir(parents=True)
                result = collect(
                    staging_root=staging,
                    receipt_root=receipts,
                    lookback_days=2,
                    fetcher=test_collector.FixtureFetcher(),
                    collected_at=contract_now,
                )
                digest = result["batchSha256"]
                receipt_name = f"receipt-{digest}.json"
                verified = StagingConsumer(root)._verify_one(
                    staging, receipts, receipt_name, digest
                )
                self.assertEqual(verified.receipt["source"], "binance_public_data_api")
                self.assertEqual(
                    {name: len(records) for name, records in verified.records_by_dataset.items()},
                    result["datasets"],
                )
                self.assertFalse(any(processed.iterdir()))

                receipt_path = receipts / receipt_name
                tampered = json.loads(receipt_path.read_text(encoding="utf-8"))
                tampered["responses"][0]["request_path"] += "&signature=forbidden"
                receipt_path.write_text(
                    json.dumps(tampered, sort_keys=True, separators=(",", ":")) + "\n",
                    encoding="utf-8",
                )
                with self.assertRaises(ManifestError):
                    StagingConsumer(root)._verify_one(
                        staging, receipts, receipt_name, digest
                    )
        finally:
            for value in (str(worker_source), str(worker_tests), str(core_source)):
                if value in sys.path:
                    sys.path.remove(value)


if __name__ == "__main__":
    unittest.main()
