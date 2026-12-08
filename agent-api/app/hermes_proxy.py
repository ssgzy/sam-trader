"""Hermes Gateway UDS 代理路由与服务端 TG 硬隔离层 (hermes_proxy.py)

职责与安全红线：
1. 经由宿主 systemd-socket-proxyd 挂载的 Unix Socket (`/hermes-sock/api.sock`) 转发至
   本机回环 `hermes-gateway.service` 进程内 `APIServerAdapter (127.0.0.1:8642)`。
2. 服务端强制隔离 Telegram (`source == "telegram"`)：
   - 任何列表、详情、消息、续聊或运行接口均在服务端直接拒绝或过滤 `telegram` 会话（403），
     绝不仅靠前端隐藏，确保「TG 只在 TG 沟通」。
3. 严禁对 Discord / Cron 会话调用会终结原频道上下文的 `/fork`；改用只读提取上下文并创建全新
   `api_server` 独立网页会话的 `POST /api/hermes/sessions/{id}/continue-in-web`。
4. Web 聊天主链路采用 `POST /v1/runs` + `GET /v1/runs/{id}/events`（支持 `Last-Event-ID` 断线续传、
   `/steer` 引导、`/approval` 高危审批、`/stop` 中止），切页或刷新绝不中断后台任务。
"""
from __future__ import annotations

import json
import os
import re
import time
from pathlib import Path
from typing import Any

import httpx
from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import JSONResponse, StreamingResponse
from pydantic import BaseModel, Field

ALLOWED_WEB_SOURCES = frozenset({"api_server", "discord", "cron"})
ALLOWED_JOB_ACTIONS = frozenset({"pause", "resume", "run"})
SAFE_ID_RE = re.compile(r"^[A-Za-z0-9_.:-]{1,128}$")

# 已知频道成员显示名映射（仅用于只读前端徽章区分，避免把 Olivia 的 Discord 仓位管理混淆为 Josh）
KNOWN_USER_LABELS: dict[str, str] = {
    "1347378676425293856": "Josh",
    "1577567410297249918": "Olivia",
    "api": "Web",
    "cron-owner": "Cron",
}


class CreateSessionReq(BaseModel):
    title: str = Field(default="", max_length=120)
    model: str | None = Field(default=None, max_length=120)


class PatchSessionReq(BaseModel):
    title: str = Field(..., min_length=1, max_length=120)


class ContinueInWebReq(BaseModel):
    maxMessages: int = Field(default=12, ge=2, le=30)
    title: str | None = Field(default=None, max_length=120)


class StartRunReq(BaseModel):
    session_id: str | None = Field(default=None, max_length=128)
    input: str = Field(..., min_length=1, max_length=32000)
    instructions: str | None = Field(default=None, max_length=24000)
    model: str | None = Field(default=None, max_length=120)


class SteerRunReq(BaseModel):
    input: str = Field(..., min_length=1, max_length=8000)


class ApprovalRunReq(BaseModel):
    choice: str = Field(..., pattern="^(once|session|always|deny)$")
    request_id: str | None = Field(default=None, max_length=256)
    resolve_all: bool = False


def load_hermes_api_key(secret_file: Path) -> str | None:
    """动态读取 `/secrets/hermes.env` 中的 `HERMES_API_SERVER_KEY`（绝不向前端或日志泄露）。"""
    env_val = os.getenv("HERMES_API_SERVER_KEY", "").strip()
    if env_val:
        return env_val
    if secret_file.is_file():
        try:
            for raw in secret_file.read_text(encoding="utf-8").splitlines():
                line = raw.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                k, v = line.split("=", 1)
                if k.strip() in ("HERMES_API_SERVER_KEY", "API_SERVER_KEY"):
                    val = v.strip().strip('"').strip("'")
                    if val:
                        return val
        except OSError:
            pass
    return None


def _validate_id(raw: str, label: str) -> str:
    if not SAFE_ID_RE.match(raw):
        raise HTTPException(status_code=400, detail=f"Invalid {label}")
    return raw


def _read_workstreams_file(runtime_dir: Path) -> dict[str, Any]:
    path = runtime_dir / "hermes_workstreams.json"
    if not path.is_file() or path.is_symlink():
        return {}
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
        return doc if isinstance(doc, dict) else {}
    except (OSError, ValueError):
        return {}


def _load_channel_map(runtime_dir: Path) -> dict[str, dict[str, Any]]:
    doc = _read_workstreams_file(runtime_dir)
    data = doc.get("data") if isinstance(doc.get("data"), dict) else {}
    ch_map = data.get("sessionChannels")
    return ch_map if isinstance(ch_map, dict) else {}


def _enrich_session_row(row: dict[str, Any], channel_map: dict[str, dict[str, Any]]) -> dict[str, Any]:
    """补充人类可读的成员名与最新频道名（例如自动映射重命名后的 `#聪明钱追踪`）。"""
    out = dict(row)
    sid = str(out.get("id") or "")
    uid = str(out.get("user_id") or "")
    out["user_label"] = KNOWN_USER_LABELS.get(uid, uid or "Unknown")
    meta = channel_map.get(sid)
    if isinstance(meta, dict):
        if meta.get("channelName"):
            out["channel_name"] = meta["channelName"]
        if meta.get("chatId"):
            out["chat_id"] = meta["chatId"]
        if meta.get("isActiveTurn"):
            out["is_active_turn"] = True
    return out


def create_hermes_router(
    runtime_dir: Path,
    socket_path: Path,
    secret_file: Path,
) -> APIRouter:
    router = APIRouter(prefix="/api/hermes", tags=["hermes"])

    def _make_client(*, sse: bool = False) -> tuple[httpx.AsyncClient, dict[str, str]]:
        key = load_hermes_api_key(secret_file)
        if not key:
            raise HTTPException(status_code=503, detail="Hermes API bridge secret not configured")
        if not socket_path.exists():
            raise HTTPException(status_code=503, detail="Hermes UDS proxy socket unavailable")
        transport = httpx.AsyncHTTPTransport(uds=str(socket_path))
        timeout = (
            httpx.Timeout(connect=5.0, read=None, write=15.0, pool=5.0)
            if sse
            else httpx.Timeout(connect=5.0, read=25.0, write=15.0, pool=5.0)
        )
        client = httpx.AsyncClient(base_url="http://hermes-uds", transport=transport, timeout=timeout)
        headers = {"Authorization": f"Bearer {key}", "Accept": "text/event-stream" if sse else "application/json"}
        return client, headers

    async def _fetch_session_or_forbid(client: httpx.AsyncClient, headers: dict[str, str], session_id: str) -> dict[str, Any]:
        resp = await client.get(f"/api/sessions/{session_id}", headers=headers)
        if resp.status_code == 404:
            raise HTTPException(status_code=404, detail="Session not found")
        if resp.status_code != 200:
            raise HTTPException(status_code=502, detail=f"Hermes upstream HTTP {resp.status_code}")
        doc = resp.json()
        sess = doc.get("session") if isinstance(doc, dict) and isinstance(doc.get("session"), dict) else doc
        src = str((sess or {}).get("source") or "").lower()
        if src not in ALLOWED_WEB_SOURCES:
            raise HTTPException(
                status_code=403,
                detail="该来源会话（如 Telegram 私密通道）已按安全策略禁止在网页端访问。",
            )
        return sess

    @router.get("/health")
    async def hermes_health() -> dict[str, Any]:
        ws_doc = _read_workstreams_file(runtime_dir)
        ws_meta = ws_doc.get("meta") if isinstance(ws_doc.get("meta"), dict) else {}
        gen_ts = ws_meta.get("generatedTs")
        ws_age = round(max(0.0, time.time() - float(gen_ts)), 1) if isinstance(gen_ts, (int, float)) else None
        gateway_ok = False
        gateway_ver = None
        err = None
        try:
            client, headers = _make_client()
            async with client:
                r = await client.get("/v1/health", headers=headers)
                if r.status_code == 200:
                    payload = r.json()
                    gateway_ok = payload.get("status") == "ok"
                    gateway_ver = payload.get("version")
                else:
                    err = f"HTTP {r.status_code}"
        except Exception as exc:
            err = str(exc)[:180]
        return {
            "ok": gateway_ok,
            "gatewayVersion": gateway_ver,
            "error": err,
            "telegramIsolated": True,
            "workstreamsAgeSec": ws_age,
            "workstreamsAvailable": bool(ws_doc.get("data")),
        }

    @router.get("/workstreams")
    async def get_workstreams() -> dict[str, Any]:
        doc = _read_workstreams_file(runtime_dir)
        if not doc or not isinstance(doc.get("data"), dict):
            return {
                "available": False,
                "stale": True,
                "ageSec": None,
                "data": None,
            }
        meta = doc.get("meta") if isinstance(doc.get("meta"), dict) else {}
        gen_ts = meta.get("generatedTs")
        age_sec = round(max(0.0, time.time() - float(gen_ts)), 1) if isinstance(gen_ts, (int, float)) else None
        return {
            "available": True,
            "stale": age_sec is None or age_sec > 90.0,
            "ageSec": age_sec,
            "generatedAt": meta.get("generatedAt"),
            "data": doc["data"],
        }

    @router.get("/sessions")
    async def list_sessions(
        source: str | None = Query(default=None),
        limit: int = Query(default=30, ge=1, le=80),
        offset: int = Query(default=0, ge=0, le=500),
    ) -> dict[str, Any]:
        if source is not None:
            norm_src = source.strip().lower()
            if norm_src not in ALLOWED_WEB_SOURCES:
                raise HTTPException(
                    status_code=403,
                    detail="Telegram 会话已隔离，网站仅允许查看 Web / Discord / Cron 会话。",
                )
        else:
            norm_src = None

        channel_map = _load_channel_map(runtime_dir)
        client, headers = _make_client()
        async with client:
            params: dict[str, Any] = {"limit": limit if norm_src else min(100, limit * 2), "offset": offset}
            if norm_src:
                params["source"] = norm_src
            r = await client.get("/api/sessions", params=params, headers=headers)
            if r.status_code != 200:
                raise HTTPException(status_code=r.status_code, detail=r.text[:240])
            raw = r.json()

        items = [
            _enrich_session_row(row, channel_map)
            for row in (raw.get("data") or [])
            if str(row.get("source") or "").lower() in ALLOWED_WEB_SOURCES
        ][:limit]
        return {
            "object": "list",
            "data": items,
            "has_more": bool(raw.get("has_more")),
            "telegramIsolated": True,
        }

    @router.post("/sessions")
    async def create_session(req: CreateSessionReq) -> JSONResponse:
        client, headers = _make_client()
        payload: dict[str, Any] = {}
        if req.title.strip():
            payload["title"] = req.title.strip()
        if req.model and req.model.strip():
            payload["model"] = req.model.strip()
        async with client:
            r = await client.post("/api/sessions", json=payload, headers=headers)
            return JSONResponse(status_code=r.status_code, content=r.json())

    @router.get("/sessions/{session_id}")
    async def get_session(session_id: str) -> dict[str, Any]:
        sid = _validate_id(session_id, "session_id")
        channel_map = _load_channel_map(runtime_dir)
        client, headers = _make_client()
        async with client:
            sess = await _fetch_session_or_forbid(client, headers, sid)
        return {"object": "hermes.session", "session": _enrich_session_row(sess, channel_map)}

    @router.patch("/sessions/{session_id}")
    async def rename_session(session_id: str, req: PatchSessionReq) -> JSONResponse:
        sid = _validate_id(session_id, "session_id")
        client, headers = _make_client()
        async with client:
            sess = await _fetch_session_or_forbid(client, headers, sid)
            if str(sess.get("source") or "").lower() != "api_server":
                raise HTTPException(status_code=403, detail="Discord / Cron 历史会话为只读，仅可重命名网页端会话。")
            r = await client.patch(f"/api/sessions/{sid}", json={"title": req.title.strip()}, headers=headers)
            return JSONResponse(status_code=r.status_code, content=r.json())

    @router.delete("/sessions/{session_id}")
    async def delete_session(session_id: str) -> JSONResponse:
        sid = _validate_id(session_id, "session_id")
        client, headers = _make_client()
        async with client:
            sess = await _fetch_session_or_forbid(client, headers, sid)
            if str(sess.get("source") or "").lower() != "api_server":
                raise HTTPException(status_code=403, detail="Discord / Cron 历史会话为只读，不可在网页端删除。")
            r = await client.delete(f"/api/sessions/{sid}", headers=headers)
            return JSONResponse(status_code=r.status_code, content=r.json())

    @router.get("/sessions/{session_id}/messages")
    async def get_session_messages(
        session_id: str,
        limit: int = Query(default=60, ge=1, le=200),
        order: str = Query(default="latest", pattern="^(latest|oldest)$"),
    ) -> dict[str, Any]:
        sid = _validate_id(session_id, "session_id")
        client, headers = _make_client()
        async with client:
            sess = await _fetch_session_or_forbid(client, headers, sid)
            r = await client.get(
                f"/api/sessions/{sid}/messages",
                params={"limit": limit, "order": order},
                headers=headers,
            )
            if r.status_code != 200:
                raise HTTPException(status_code=r.status_code, detail=r.text[:240])
            doc = r.json()
        doc["source"] = sess.get("source")
        doc["readOnly"] = str(sess.get("source") or "").lower() != "api_server"
        return doc

    @router.post("/sessions/{session_id}/continue-in-web")
    async def continue_session_in_web(session_id: str, req: ContinueInWebReq) -> dict[str, Any]:
        """安全跨端续聊：绝不调用会终结原会话的 `/fork`，而是只读读取最近消息并创建全新 Web 独立会话。"""
        sid = _validate_id(session_id, "session_id")
        channel_map = _load_channel_map(runtime_dir)
        client, headers = _make_client()
        async with client:
            src_sess = await _fetch_session_or_forbid(client, headers, sid)
            msg_r = await client.get(
                f"/api/sessions/{sid}/messages",
                params={"limit": min(40, req.maxMessages * 2), "order": "latest"},
                headers=headers,
            )
            if msg_r.status_code != 200:
                raise HTTPException(status_code=msg_r.status_code, detail="Failed to load source messages")
            raw_msgs = msg_r.json().get("data") or []

            # 仅提取最近的 user / assistant 文本摘要（过滤巨型 tool 原始输出）
            picked: list[dict[str, str]] = []
            for m in raw_msgs:
                role = str(m.get("role") or "")
                content = str(m.get("content") or "").strip()
                if role in ("user", "assistant") and content:
                    picked.append({"role": role, "content": content[:1400]})
            picked = picked[-req.maxMessages :]

            src_title = str(src_sess.get("title") or sid)[:56]
            src_type = str(src_sess.get("source") or "discord")
            ch_info = channel_map.get(sid) or {}
            ch_label = ch_info.get("channelName") or src_type.upper()
            new_title = (req.title or f"续聊 · {src_title}").strip()[:96]

            create_r = await client.post("/api/sessions", json={"title": new_title}, headers=headers)
            if create_r.status_code not in (200, 201):
                raise HTTPException(status_code=create_r.status_code, detail=create_r.text[:240])
            created = create_r.json()
            new_sess = created.get("session") if isinstance(created, dict) else created

        lines = [
            f"以下是用户从 {ch_label}（只读来源会话 `{sid}`，标题「{src_title}」）带入本 Web 独立会话的最近对话上下文。",
            "请基于这段上下文继续回答用户的新问题；注意当前是网站独立对话，不要往原 Discord 频道发送消息。",
            "",
        ]
        for item in picked:
            speaker = "用户" if item["role"] == "user" else "Hermes"
            lines.append(f"[{speaker}]: {item['content']}")
        context_block = "\n".join(lines)[:16000]

        return {
            "session": _enrich_session_row(new_sess, channel_map),
            "sourceSessionId": sid,
            "sourceType": src_type,
            "sourceLabel": ch_label,
            "excerptCount": len(picked),
            "carryoverInstructions": context_block,
        }

    @router.post("/runs")
    async def start_run(req: StartRunReq) -> JSONResponse:
        client, headers = _make_client()
        async with client:
            if req.session_id:
                sid = _validate_id(req.session_id, "session_id")
                sess = await _fetch_session_or_forbid(client, headers, sid)
                if str(sess.get("source") or "").lower() != "api_server":
                    raise HTTPException(
                        status_code=403,
                        detail="禁止直接向 Discord / Cron 原会话发消息，请先点击「带上下文去 Web 续聊」。",
                    )
            body: dict[str, Any] = {"input": req.input}
            if req.session_id:
                body["session_id"] = req.session_id
            if req.instructions and req.instructions.strip():
                body["instructions"] = req.instructions.strip()
            if req.model and req.model.strip():
                body["model"] = req.model.strip()
            r = await client.post("/v1/runs", json=body, headers=headers)
            return JSONResponse(status_code=r.status_code, content=r.json())

    @router.get("/runs/{run_id}")
    async def get_run_status(run_id: str) -> JSONResponse:
        rid = _validate_id(run_id, "run_id")
        client, headers = _make_client()
        async with client:
            r = await client.get(f"/v1/runs/{rid}", headers=headers)
            return JSONResponse(status_code=r.status_code, content=r.json())

    @router.get("/runs/{run_id}/events")
    async def stream_run_events(run_id: str, request: Request) -> StreamingResponse:
        rid = _validate_id(run_id, "run_id")
        client, headers = _make_client(sse=True)
        last_ev = request.headers.get("last-event-id") or request.query_params.get("last_seq")
        if last_ev is not None:
            headers["Last-Event-ID"] = str(last_ev)

        async def _relay():
            try:
                async with client:
                    async with client.stream("GET", f"/v1/runs/{rid}/events", headers=headers) as upstream:
                        if upstream.status_code != 200:
                            err_txt = (await upstream.aread()).decode("utf-8", "replace")[:260]
                            yield f"data: {json.dumps({'event': 'run.failed', 'error': f'HTTP {upstream.status_code}: {err_txt}'}, ensure_ascii=False)}\n\n"
                            return
                        async for chunk in upstream.aiter_bytes():
                            if chunk:
                                yield chunk
            except httpx.HTTPError as exc:
                yield f"data: {json.dumps({'event': 'stream.disconnected', 'error': str(exc)[:180]}, ensure_ascii=False)}\n\n"

        return StreamingResponse(
            _relay(),
            media_type="text/event-stream",
            headers={"X-Accel-Buffering": "no", "Cache-Control": "no-cache, no-store"},
        )

    @router.post("/runs/{run_id}/steer")
    async def steer_run(run_id: str, req: SteerRunReq) -> JSONResponse:
        rid = _validate_id(run_id, "run_id")
        client, headers = _make_client()
        async with client:
            r = await client.post(f"/v1/runs/{rid}/steer", json={"input": req.input}, headers=headers)
            return JSONResponse(status_code=r.status_code, content=r.json())

    @router.post("/runs/{run_id}/approval")
    async def resolve_approval(run_id: str, req: ApprovalRunReq) -> JSONResponse:
        rid = _validate_id(run_id, "run_id")
        client, headers = _make_client()
        payload: dict[str, Any] = {"choice": req.choice, "resolve_all": req.resolve_all}
        if req.request_id:
            payload["request_id"] = req.request_id
        async with client:
            r = await client.post(f"/v1/runs/{rid}/approval", json=payload, headers=headers)
            return JSONResponse(status_code=r.status_code, content=r.json())

    @router.post("/runs/{run_id}/stop")
    async def stop_run(run_id: str) -> JSONResponse:
        rid = _validate_id(run_id, "run_id")
        client, headers = _make_client()
        async with client:
            r = await client.post(f"/v1/runs/{rid}/stop", json={}, headers=headers)
            return JSONResponse(status_code=r.status_code, content=r.json())

    @router.post("/jobs/{job_id}/{action}")
    async def control_job(job_id: str, action: str) -> JSONResponse:
        jid = _validate_id(job_id, "job_id")
        act = action.strip().lower()
        if act not in ALLOWED_JOB_ACTIONS:
            raise HTTPException(status_code=400, detail="Unsupported job action")
        client, headers = _make_client()
        async with client:
            r = await client.post(f"/api/jobs/{jid}/{act}", json={}, headers=headers)
            return JSONResponse(status_code=r.status_code, content=r.json())

    return router
