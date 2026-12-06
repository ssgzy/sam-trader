#!/usr/bin/env python3
from __future__ import annotations

import json
import os
import subprocess
import tempfile
from datetime import UTC, datetime
from pathlib import Path


CONTAINERS = (
    "sam-freqtrade",
    "sam-dashboard",
    "sam-dashboard-api",
    "sam-freqtrade-read-proxy",
    "sam-research-api",
    "sam-smartmoney-api",
    "sam-agent-api",
)
OUTPUT = Path("/srv/sam-trader/dashboard-api/runtime/docker-status.json")
INSPECT_FORMAT = "{{json .State}}\t{{json .Config.Image}}"
DOCKER = ("/usr/bin/docker", "--host", "unix:///var/run/docker.sock")


def run(*args: str) -> str:
    completed = subprocess.run(
        args,
        check=True,
        capture_output=True,
        text=True,
        timeout=8,
    )
    return completed.stdout.strip()


def inspect_container(name: str) -> dict[str, str]:
    try:
        raw_state, raw_image = run(*DOCKER, "inspect", "--format", INSPECT_FORMAT, name).split("\t", 1)
        state = json.loads(raw_state)
        image = json.loads(raw_image)
    except (OSError, subprocess.SubprocessError, ValueError, json.JSONDecodeError):
        return {"state": "missing", "status": "missing", "image": "unknown"}

    runtime_state = str(state.get("Status", "unknown")).lower()
    health = state.get("Health")
    status = str(health.get("Status", runtime_state)).lower() if isinstance(health, dict) else runtime_state
    return {
        "state": runtime_state[:32],
        "status": status[:32],
        "image": str(image)[:160],
    }


def main() -> None:
    docker_version = run(*DOCKER, "version", "--format", "{{.Server.Version}}")[:64]
    if not docker_version:
        raise RuntimeError("Docker Engine version is unavailable")

    payload = {
        "generatedAt": datetime.now(UTC).isoformat(timespec="seconds"),
        "dockerVersion": docker_version,
        "containers": {name: inspect_container(name) for name in CONTAINERS},
    }
    OUTPUT.parent.mkdir(mode=0o755, parents=True, exist_ok=True)
    descriptor, temporary = tempfile.mkstemp(prefix=".docker-status-", suffix=".json", dir=OUTPUT.parent)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
            json.dump(payload, handle, ensure_ascii=True, separators=(",", ":"))
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(temporary, 0o644)
        os.replace(temporary, OUTPUT)
    finally:
        try:
            os.unlink(temporary)
        except FileNotFoundError:
            pass


if __name__ == "__main__":
    main()
