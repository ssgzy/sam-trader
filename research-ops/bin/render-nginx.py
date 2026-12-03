#!/usr/bin/env python3
"""Insert the narrowly scoped Phase 4 route into the existing Nginx config.

The renderer rejects unknown topology or weakened hostname guards. It writes to
a caller-supplied candidate path; the deployer validates that candidate with
Nginx before replacing the live source file.
"""

from __future__ import annotations

import argparse
import os
import re
import tempfile
from pathlib import Path


UPSTREAM_BEGIN = "# BEGIN SAM RESEARCH PHASE 4 UPSTREAM (managed)"
UPSTREAM_END = "# END SAM RESEARCH PHASE 4 UPSTREAM (managed)"
LOCATION_BEGIN = "# BEGIN SAM RESEARCH PHASE 4 LOCATION (managed)"
LOCATION_END = "# END SAM RESEARCH PHASE 4 LOCATION (managed)"


def fail(message: str) -> "NoReturn":  # type: ignore[name-defined]
    raise SystemExit(f"STOP: {message}")


def remove_managed_block(text: str, begin: str, end: str) -> str:
    if text.count(begin) != text.count(end):
        fail(f"unbalanced managed markers: {begin}")
    if text.count(begin) > 1:
        fail(f"duplicate managed block: {begin}")
    if begin not in text:
        return text
    pattern = re.compile(
        rf"^[ \t]*{re.escape(begin)}.*?^[ \t]*{re.escape(end)}[ \t]*\n?",
        flags=re.MULTILINE | re.DOTALL,
    )
    updated, count = pattern.subn("", text)
    if count != 1:
        fail(f"could not remove managed block: {begin}")
    return updated


def matching_brace(text: str, opening: int) -> int:
    depth = 0
    in_comment = False
    quote: str | None = None
    escaped = False
    for index in range(opening, len(text)):
        character = text[index]
        if in_comment:
            if character == "\n":
                in_comment = False
            continue
        if quote:
            if escaped:
                escaped = False
            elif character == "\\":
                escaped = True
            elif character == quote:
                quote = None
            continue
        if character == "#":
            in_comment = True
        elif character in {'"', "'"}:
            quote = character
        elif character == "{":
            depth += 1
        elif character == "}":
            depth -= 1
            if depth == 0:
                return index
    fail("could not find the end of the expected Nginx block")


def server_blocks(text: str) -> list[str]:
    blocks: list[str] = []
    for match in re.finditer(r"(?m)^\s*server\s*\{", text):
        opening = text.find("{", match.start())
        blocks.append(text[match.start() : matching_brace(text, opening) + 1])
    return blocks


def validate_guardrails(text: str) -> None:
    if len(server_blocks(text)) < 2:
        fail("expected the default-deny and loopback Nginx server blocks")

    default_guards = [
        block
        for block in server_blocks(text)
        if re.search(r"\blisten\s+8088\s+default_server\s*;", block)
    ]
    if len(default_guards) != 1:
        fail("expected exactly one port 8088 default_server")
    default = default_guards[0]
    if not re.search(r"\bserver_name\s+_\s*;", default):
        fail("the default server must keep server_name _")
    if not re.search(r"\breturn\s+403\s*;", default):
        fail("the default server must keep its unconditional 403 response")

    allowed = [
        block
        for block in server_blocks(text)
        if re.search(r"\bserver_name\b[^;]*\blocalhost\b[^;]*;", block)
    ]
    if len(allowed) != 1:
        fail("expected exactly one localhost origin server")
    if "dashboard.sammier.com" in re.findall(r"\bserver_name\s+([^;]+);", text):
        fail("the public hostname must not be added to the origin allowlist")
    for names in re.findall(r"\bserver_name\s+([^;]+);", text):
        if "dashboard.sammier.com" in names.split():
            fail("the public hostname must continue to hit the default 403 guard")

    if not re.search(r"(?m)^\s*upstream\s+sam_dashboard_api\s*\{", text):
        fail("sam_dashboard_api upstream anchor is missing")
    if len(re.findall(r"(?m)^\s*location\s+/api/\s*\{", text)) != 1:
        fail("expected exactly one existing generic /api/ location")


def insert_blocks(base: str, upstream: str, location: str) -> str:
    text = remove_managed_block(base, UPSTREAM_BEGIN, UPSTREAM_END)
    text = remove_managed_block(text, LOCATION_BEGIN, LOCATION_END)
    validate_guardrails(text)

    upstream_match = re.search(r"(?m)^\s*upstream\s+sam_dashboard_api\s*\{", text)
    assert upstream_match is not None
    opening = text.find("{", upstream_match.start())
    upstream_end = matching_brace(text, opening) + 1
    text = (
        text[:upstream_end].rstrip()
        + "\n\n"
        + upstream.strip()
        + "\n\n"
        + text[upstream_end:].lstrip("\n")
    )

    generic = re.search(r"(?m)^\s*location\s+/api/\s*\{", text)
    assert generic is not None
    line_start = text.rfind("\n", 0, generic.start()) + 1
    text = (
        text[:line_start].rstrip()
        + "\n\n"
        + location.rstrip()
        + "\n\n"
        + text[line_start:].lstrip("\n")
    )

    if text.count(UPSTREAM_BEGIN) != 1 or text.count(LOCATION_BEGIN) != 1:
        fail("managed blocks were not inserted exactly once")
    validate_guardrails(text)
    return text


def atomic_write(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary_name = tempfile.mkstemp(
        prefix=f".{path.name}.", dir=path.parent
    )
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(temporary_name, 0o600)
        os.replace(temporary_name, path)
    finally:
        try:
            os.unlink(temporary_name)
        except FileNotFoundError:
            pass


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--input", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--upstream", required=True, type=Path)
    parser.add_argument("--location", required=True, type=Path)
    args = parser.parse_args()

    if args.input.resolve() == args.output.resolve():
        fail("input and output must differ; validate a candidate before install")
    base = args.input.read_text(encoding="utf-8")
    upstream = args.upstream.read_text(encoding="utf-8")
    location = args.location.read_text(encoding="utf-8")
    atomic_write(args.output, insert_blocks(base, upstream, location))


if __name__ == "__main__":
    main()
