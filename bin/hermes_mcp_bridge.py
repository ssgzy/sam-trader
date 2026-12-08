#!/usr/bin/env python3
"""Antigravity <-> Hermes 轻便按需 stdio MCP Bridge (0 MB 闲置占用)。

通过 `agy mcp add hermes-bridge -- /srv/sam-trader/bin/hermes-mcp-wrapper.sh` 注册。
提供 5 个极简工具：
1. `honcho_search`          ：检索 Honcho 语义长期记忆（Josh 工程/Discord Peer + Hermes AI 自画像，严禁混入 Olivia）
2. `honcho_sync_fact`       ：把脱敏后的纯技术/架构结论写入 Honcho（同步给 Hermes 下次对话自动预取）
3. `hermes_search_sessions` ：只读 FTS5 检索 `~/.hermes/state.db` 历史（严格排除 `source == 'telegram'`）
4. `hermes_workstreams`     ：秒读 `/run/user/1000/sam-smartmoney/hermes_workstreams.json` 全景工作线
5. `hermes_run_task`        ：经本机 UDS 代理 (`api.sock`) 发起一次异步 Web Run 调用 Hermes 专长能力
"""
from __future__ import annotations

import http.client
import json
import os
import re
import socket
import sqlite3
from pathlib import Path
from typing import Any

from mcp.server.mcpserver import MCPServer

HERMES_DIR = Path("/home/sammier/.hermes")
HONCHO_JSON = HERMES_DIR / "honcho.json"
STATE_DB = HERMES_DIR / "state.db"
WORKSTREAMS_JSON = Path(f"/run/user/{os.getuid()}/sam-smartmoney/hermes_workstreams.json")
UDS_SOCK = Path(f"/run/user/{os.getuid()}/sam-hermes/api.sock")
HERMES_KEY_FILE = Path("/srv/sam-trader/secrets/agent/hermes.env")

JOSH_ENGINEERING_PEER = "1347378676425293856"
AI_PEER = "hermes-pi"

SECRET_PATTERNS = (
    re.compile(r"sk-[A-Za-z0-9_-]{12,}"),
    re.compile(r"(?i)(api[_-]?key|secret|passphrase|password|bearer\s+[A-Za-z0-9._-]{16,})"),
)

mcp = MCPServer("hermes-bridge")


def _load_honcho_client():
    from honcho import Honcho

    doc = json.loads(HONCHO_JSON.read_text(encoding="utf-8"))
    host_cfg = (doc.get("hosts") or {}).get("hermes") or {}
    base_url = str(doc.get("baseUrl") or "http://127.0.0.1:8010")
    workspace = str(host_cfg.get("workspace") or "hermes-pi")
    api_key = str(host_cfg.get("apiKey") or "")
    return Honcho(base_url=base_url, workspace_id=workspace, api_key=api_key or None)


def _load_api_key() -> str | None:
    if not HERMES_KEY_FILE.is_file():
        return None
    for ln in HERMES_KEY_FILE.read_text(encoding="utf-8").splitlines():
        s = ln.strip()
        if s.startswith("HERMES_API_SERVER_KEY="):
            return s.split("=", 1)[1].strip().strip('"').strip("'")
    return None


@mcp.tool()
def honcho_search(query: str, limit: int = 8) -> dict[str, Any]:
    """按语义检索你在 Hermes 中沉淀的长期偏好、项目决策与系统架构结论（不含 Olivia 与私密 TG）。"""
    q = query.strip()
    if not q:
        return {"error": "query must not be empty"}
    limit = max(1, min(20, int(limit)))
    client = _load_honcho_client()
    ai_peer = client.peer(AI_PEER)

    user_hits: list[str] = []
    try:
        res = ai_peer.conclusions_of(JOSH_ENGINEERING_PEER).query(q)
        for item in list(res)[:limit]:
            content = getattr(item, "content", None) or (item.get("content") if isinstance(item, dict) else str(item))
            if content:
                user_hits.append(str(content))
    except Exception as exc:
        user_hits.append(f"[user_query_err: {exc}]")

    ai_hits: list[str] = []
    try:
        res_ai = ai_peer.conclusions_of(AI_PEER).query(q)
        for item in list(res_ai)[: max(3, limit // 2)]:
            content = getattr(item, "content", None) or (item.get("content") if isinstance(item, dict) else str(item))
            if content:
                ai_hits.append(str(content))
    except Exception:
        pass

    return {
        "query": q,
        "joshPeerConclusions": user_hits,
        "hermesGlobalArchitecture": ai_hits,
    }


@mcp.tool()
def honcho_sync_fact(fact: str, scope: str = "engineering_and_global") -> dict[str, Any]:
    """将脱敏后的系统架构变更或约定同步写入 Honcho，使 Hermes 下次对话自动预取。

    参数 scope:
    - `engineering_and_global` (默认): 同时写入 Josh 工程/Discord Peer 与 Hermes AI 全局自画像；
    - `engineering_only`: 仅写入 Josh 工程/Discord Peer。
    """
    text = fact.strip()
    if not text or len(text) > 2000:
        return {"ok": False, "error": "fact length must be 1..2000 chars"}
    for pat in SECRET_PATTERNS:
        if pat.search(text):
            return {"ok": False, "error": "Refused: fact appears to contain a secret or credential"}

    client = _load_honcho_client()
    ai_peer = client.peer(AI_PEER)
    written: list[str] = []

    ai_peer.conclusions_of(JOSH_ENGINEERING_PEER).create([{"content": text}])
    written.append(f"{AI_PEER}->{JOSH_ENGINEERING_PEER}")

    if scope == "engineering_and_global":
        ai_peer.conclusions_of(AI_PEER).create([{"content": text}])
        written.append(f"{AI_PEER}->{AI_PEER}")

    return {"ok": True, "writtenTargets": written, "length": len(text)}


@mcp.tool()
def hermes_search_sessions(query: str, source: str = "all", limit: int = 10) -> dict[str, Any]:
    """只读检索 Hermes 历史会话（Discord / Web / Cron；严格隔离并排除 Telegram 私聊）。"""
    q = query.strip()
    if not q:
        return {"items": []}
    norm_src = source.strip().lower()
    if norm_src == "telegram":
        return {"error": "Telegram sessions are strictly isolated and excluded."}
    allowed = (norm_src,) if norm_src in ("discord", "api_server", "cron") else ("discord", "api_server", "cron")
    limit = max(1, min(25, int(limit)))

    if not STATE_DB.is_file():
        return {"items": []}

    con = sqlite3.connect(f"file:{STATE_DB}?mode=ro", uri=True, timeout=3.0)
    con.row_factory = sqlite3.Row
    try:
        placeholders = ",".join("?" for _ in allowed)
        like_q = f"%{q}%"
        rows = con.execute(
            f"""
            SELECT s.id, s.source, s.user_id, s.title, m.role, SUBSTR(m.content, 1, 280) AS snippet, m.timestamp
            FROM messages m
            JOIN sessions s ON m.session_id = s.id
            WHERE s.source IN ({placeholders})
              AND m.role IN ('user', 'assistant')
              AND (m.content LIKE ? OR s.title LIKE ?)
            ORDER BY m.timestamp DESC
            LIMIT ?
            """,
            (*allowed, like_q, like_q, limit),
        ).fetchall()
        return {
            "query": q,
            "telegramExcluded": True,
            "items": [dict(r) for r in rows],
        }
    finally:
        con.close()


@mcp.tool()
def hermes_workstreams() -> dict[str, Any]:
    """秒读 Hermes 4 层 36+ 定时任务与 6 条工作线最新状态快照（内存盘零开销）。"""
    if not WORKSTREAMS_JSON.is_file():
        return {"available": False}
    doc = json.loads(WORKSTREAMS_JSON.read_text(encoding="utf-8"))
    d = doc.get("data") or {}
    return {
        "generatedAt": (doc.get("meta") or {}).get("generatedAt"),
        "summary": d.get("summary"),
        "workstreams": d.get("workstreams"),
        "upcomingReports": (d.get("todaySchedule") or [])[:10],
    }


@mcp.tool()
def hermes_run_task(prompt: str, session_id: str | None = None) -> dict[str, Any]:
    """经本机 UDS 代理向 Hermes 发起一条异步 Web Run（返回 run_id，不阻塞）。"""
    text = prompt.strip()
    if not text:
        return {"ok": False, "error": "prompt must not be empty"}
    key = _load_api_key()
    if not key or not UDS_SOCK.exists():
        return {"ok": False, "error": "Hermes UDS bridge not ready"}

    class _UnixHTTP(http.client.HTTPConnection):
        def connect(self):
            self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            self.sock.connect(str(UDS_SOCK))

    body: dict[str, Any] = {"input": text}
    if session_id:
        body["session_id"] = session_id

    conn = _UnixHTTP("hermes-uds", timeout=15)
    try:
        conn.request(
            "POST",
            "/v1/runs",
            body=json.dumps(body, ensure_ascii=False).encode("utf-8"),
            headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"},
        )
        resp = conn.getresponse()
        raw = resp.read().decode("utf-8", "replace")
        return {"ok": resp.status in (200, 201, 202), "status": resp.status, "response": json.loads(raw)}
    finally:
        conn.close()


if __name__ == "__main__":
    mcp.run(transport="stdio")
