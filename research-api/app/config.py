from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path


def _bounded_int(name: str, default: int, minimum: int, maximum: int) -> int:
    raw = os.getenv(name)
    if raw is None:
        return default
    try:
        value = int(raw)
    except ValueError as exc:
        raise RuntimeError(f"{name} must be an integer") from exc
    if not minimum <= value <= maximum:
        raise RuntimeError(f"{name} must be between {minimum} and {maximum}")
    return value


def _env_flag(name: str, default: bool) -> bool:
    raw = os.getenv(name)
    if raw is None:
        return default
    value = raw.strip().lower()
    if value in {"1", "true", "yes", "on"}:
        return True
    if value in {"0", "false", "no", "off"}:
        return False
    raise RuntimeError(f"{name} must be a boolean")


def _csv(name: str, default: tuple[str, ...]) -> tuple[str, ...]:
    raw = os.getenv(name)
    if raw is None:
        return default
    return tuple(dict.fromkeys(item.strip() for item in raw.split(",") if item.strip()))


@dataclass(frozen=True, slots=True)
class Settings:
    data_root: Path = Path("/data")
    pointer_path: Path = Path("/data/CURRENT.json")
    max_stale_seconds: int = 86_400
    verify_sha256: bool = True
    max_pointer_bytes: int = 65_536
    expected_sources: tuple[str, ...] = ()
    allowed_hosts: tuple[str, ...] = (
        "127.0.0.1",
        "localhost",
        "testserver",
        "research-api",
        "sam-research-api",
        "dashboard.sammier.com",
        "*.sammier.com",
    )

    @classmethod
    def from_env(cls) -> "Settings":
        data_root = Path(os.getenv("SAM_RESEARCH_DATA_ROOT", "/data"))
        pointer_default = data_root / "CURRENT.json"
        return cls(
            data_root=data_root,
            pointer_path=Path(os.getenv("SAM_RESEARCH_POINTER", str(pointer_default))),
            max_stale_seconds=_bounded_int(
                "SAM_RESEARCH_MAX_STALE_SECONDS", 86_400, 60, 31_536_000
            ),
            verify_sha256=_env_flag("SAM_RESEARCH_VERIFY_SHA256", True),
            max_pointer_bytes=_bounded_int(
                "SAM_RESEARCH_MAX_POINTER_BYTES", 65_536, 1_024, 1_048_576
            ),
            expected_sources=_csv("SAM_RESEARCH_EXPECTED_SOURCES", ()),
            allowed_hosts=_csv(
                "SAM_RESEARCH_ALLOWED_HOSTS",
                (
                    "127.0.0.1",
                    "localhost",
                    "research-api",
                    "sam-research-api",
                    "dashboard.sammier.com",
                    "*.sammier.com",
                ),
            ),
        )
