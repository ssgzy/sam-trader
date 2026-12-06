"""Sam Trader Isolated AI Trade Gate & Risk Agent Service (:8005)."""
from __future__ import annotations

import asyncio
import json
import os
import time
import uuid
from pathlib import Path
from types import MappingProxyType
from typing import Any, Literal
from urllib.parse import urlparse

from fastapi import FastAPI, HTTPException, Request
from fastapi.middleware.trustedhost import TrustedHostMiddleware
from fastapi.responses import JSONResponse, StreamingResponse
from pydantic import BaseModel, Field

from . import __version__
from .deepseek import ALLOWED_MODELS, build_initial_user_prompt, load_deepseek_config, stream_deepseek_completion
from .quant import build_quant_context_and_gate, iso_now
from .store import AgentHistoryStore


SCHEMA_VERSION = "agent.v1"
SAFETY = MappingProxyType(
    {
        "dryRun": True,
        "liveTradingEnabled": False,
        "autoExecutionEnabled": False,
        "humanApprovalRequired": True,
        "orderEndpointsExposed": False,
    }
)


class AnalyzeRequest(BaseModel):
    symbol: str = Field(default="BTC", min_length=1, max_length=20)
    side: Literal["long", "short", "auto"] = "auto"
    mode: Literal["new_trade", "position_rescue"] = "new_trade"
    capitalUsd: float = Field(default=1000.0, ge=50.0, le=100_000_000.0)
    maxRiskPct: float = Field(default=2.0, ge=0.5, le=3.5)
    habitSliderPct: float = Field(default=5.0, ge=0.5, le=50.0)
    positionEntryPrice: float | None = Field(default=None, ge=0.0)
    positionSide: Literal["long", "short"] = "long"
    positionSliderPct: float = Field(default=5.0, ge=0.2, le=100.0)
    question: str = Field(default="", max_length=1200)
    model: Literal["deepseek-v4-pro", "deepseek-flash"] = "deepseek-v4-pro"


class ChatFollowupRequest(BaseModel):
    sessionId: str = Field(..., min_length=8, max_length=64)
    message: str = Field(..., min_length=1, max_length=1500)
    model: Literal["deepseek-v4-pro", "deepseek-flash"] = "deepseek-v4-pro"


def sse_pack(payload: dict[str, Any]) -> str:
    return f"data: {json.dumps(payload, ensure_ascii=False)}\n\n"


def create_app(
    runtime_dir: Path | None = None,
    data_dir: Path | None = None,
    secret_file: Path | None = None,
) -> FastAPI:
    resolved_runtime = runtime_dir or Path(os.getenv("SAM_AGENT_RUNTIME_DIR", "/runtime"))
    resolved_data = data_dir or Path(os.getenv("SAM_AGENT_DATA_DIR", "/data"))
    resolved_secret = secret_file or Path(os.getenv("SAM_AGENT_SECRET_FILE", "/secrets/deepseek.env"))
    allowed_hosts = [
        h.strip()
        for h in os.getenv(
            "SAM_AGENT_ALLOWED_HOSTS",
            "127.0.0.1,localhost,pi.local,sam-agent-api,agent-api",
        ).split(",")
        if h.strip()
    ]

    application = FastAPI(
        title="Sam Trader AI Risk Gatekeeper API",
        version=__version__,
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
    )
    application.state.runtime_dir = resolved_runtime
    application.state.secret_file = resolved_secret
    application.state.store = AgentHistoryStore(resolved_data / "agent_history.db")
    application.state.active_streams = set()
    application.add_middleware(TrustedHostMiddleware, allowed_hosts=allowed_hosts)

    @application.middleware("http")
    async def method_and_origin_guard(request: Request, call_next):
        if request.method not in ("GET", "POST"):
            return JSONResponse(
                status_code=405,
                content={
                    "schemaVersion": SCHEMA_VERSION,
                    "actionable": False,
                    "safety": dict(SAFETY),
                    "error": {"code": "method_not_allowed", "message": "Only GET and POST allowed"},
                },
                headers={"Allow": "GET, POST"},
            )

        if request.method == "POST":
            origin = request.headers.get("origin")
            if origin:
                parsed = urlparse(origin)
                req_host = (request.headers.get("host") or "").split(":")[0]
                if parsed.hostname not in ("127.0.0.1", "localhost", "pi.local", req_host):
                    return JSONResponse(
                        status_code=403,
                        content={"error": {"code": "forbidden_origin", "message": "Cross-origin POST rejected"}},
                    )

        response = await call_next(request)
        response.headers["Cache-Control"] = "no-store"
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["Referrer-Policy"] = "no-referrer"
        return response

    @application.get("/healthz")
    def healthz() -> dict[str, Any]:
        key, _ = load_deepseek_config(application.state.secret_file)
        return {
            "status": "ok",
            "service": "sam-agent-api",
            "version": __version__,
            "deepseekConfigured": bool(key),
        }

    @application.get("/api/agent/status")
    def get_status() -> dict[str, Any]:
        key, base_url = load_deepseek_config(application.state.secret_file)
        store: AgentHistoryStore = application.state.store
        return {
            "schemaVersion": SCHEMA_VERSION,
            "generatedAt": iso_now(),
            "actionable": False,
            "safety": dict(SAFETY),
            "data": {
                "deepseekConfigured": bool(key),
                "deepseekBaseUrl": base_url,
                "supportedModels": list(ALLOWED_MODELS),
                "defaultModel": "deepseek-v4-pro",
                "historyCount": store.count(),
            },
        }

    @application.get("/api/agent/history")
    def list_history() -> dict[str, Any]:
        store: AgentHistoryStore = application.state.store
        return {
            "schemaVersion": SCHEMA_VERSION,
            "generatedAt": iso_now(),
            "actionable": False,
            "safety": dict(SAFETY),
            "data": {"items": store.list_sessions(limit=25)},
        }

    @application.get("/api/agent/history/{session_id}")
    def get_history_detail(session_id: str) -> dict[str, Any]:
        store: AgentHistoryStore = application.state.store
        rec = store.get_session(session_id)
        if not rec:
            raise HTTPException(status_code=404, detail="Session not found")
        rec["isStreaming"] = session_id in application.state.active_streams
        return {
            "schemaVersion": SCHEMA_VERSION,
            "generatedAt": iso_now(),
            "actionable": False,
            "safety": dict(SAFETY),
            "data": rec,
        }

    @application.post("/api/agent/analyze")
    async def analyze_trade(req: AnalyzeRequest) -> StreamingResponse:
        try:
            quant = await asyncio.to_thread(
                build_quant_context_and_gate,
                application.state.runtime_dir,
                req.symbol,
                req.side,
                req.mode,
                req.capitalUsd,
                req.maxRiskPct,
                req.habitSliderPct,
                req.positionEntryPrice,
                req.positionSide,
                req.positionSliderPct,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

        session_id = uuid.uuid4().hex[:16]
        user_prompt = build_initial_user_prompt(quant, req.question)
        display_user_msg = (
            req.question.strip()
            if req.question.strip()
            else (
                f"请诊断我当前 {quant['symbol']} 的 {quant['evaluatedSide'].upper()} 持仓（开仓价 {req.positionEntryPrice}，100x全仓 {req.positionSliderPct}% 滑块）该砍还是留？"
                if req.mode == "position_rescue"
                else f"我现在想分析 {quant['symbol']} 能否做{'多' if quant['evaluatedSide'] == 'long' else '空'}？请结合全量因子审查买卖点与 100x 全仓风控。"
            )
        )
        llm_messages = [{"role": "user", "content": user_prompt}]
        ui_messages = [{"role": "user", "content": display_user_msg}]

        store: AgentHistoryStore = application.state.store
        store.create_session(session_id, quant, req.model, ui_messages)

        api_key, base_url = load_deepseek_config(application.state.secret_file)
        queue: asyncio.Queue[dict[str, Any] | None] = asyncio.Queue()
        application.state.active_streams.add(session_id)

        async def _producer() -> None:
            reasoning_acc: list[str] = []
            content_acc: list[str] = []
            last_ckpt = time.monotonic()
            try:
                async for chunk in stream_deepseek_completion(api_key, base_url, req.model, llm_messages, quant):
                    await queue.put(chunk)
                    if chunk["type"] == "reasoning":
                        reasoning_acc.append(chunk["delta"])
                    elif chunk["type"] == "content":
                        content_acc.append(chunk["delta"])
                    elif chunk["type"] == "error":
                        content_acc.append(f"\n\n> ⚠️ {chunk['delta']}")
                    now_m = time.monotonic()
                    if now_m - last_ckpt >= 1.2:
                        last_ckpt = now_m
                        partial_ui = [*ui_messages, {"role": "assistant", "content": "".join(content_acc).strip()}]
                        store.update_session_turn(session_id, partial_ui, "".join(reasoning_acc).strip())
            finally:
                full_reply = "".join(content_acc).strip()
                full_reasoning = "".join(reasoning_acc).strip()
                updated_ui = [*ui_messages, {"role": "assistant", "content": full_reply}]
                store.update_session_turn(session_id, updated_ui, full_reasoning)
                application.state.active_streams.discard(session_id)
                await queue.put(None)

        asyncio.create_task(_producer())

        async def event_stream():
            yield sse_pack(
                {
                    "type": "quant",
                    "sessionId": session_id,
                    "model": req.model,
                    "deepseekConfigured": bool(api_key),
                    "quant": quant,
                    "userMessage": display_user_msg,
                }
            )
            while True:
                item = await queue.get()
                if item is None:
                    break
                yield sse_pack(item)
            yield sse_pack({"type": "done", "sessionId": session_id})

        return StreamingResponse(
            event_stream(),
            media_type="text/event-stream",
            headers={"X-Accel-Buffering": "no", "Cache-Control": "no-cache, no-store"},
        )

    @application.post("/api/agent/chat")
    async def chat_followup(req: ChatFollowupRequest) -> StreamingResponse:
        store: AgentHistoryStore = application.state.store
        rec = store.get_session(req.sessionId)
        if not rec:
            raise HTTPException(status_code=404, detail="未找到该审查会话，请先点击「开始风控把关」发起新一轮分析。")

        quant = rec["quant"]
        prior_ui: list[dict[str, str]] = rec["messages"]
        llm_messages: list[dict[str, str]] = [
            {"role": "user", "content": build_initial_user_prompt(quant, prior_ui[0]["content"] if prior_ui else "")}
        ]
        for msg in prior_ui[1:]:
            if msg.get("role") in ("user", "assistant") and msg.get("content"):
                llm_messages.append({"role": msg["role"], "content": msg["content"]})
        llm_messages.append({"role": "user", "content": req.message.strip()})

        updated_ui = [*prior_ui, {"role": "user", "content": req.message.strip()}]
        store.update_session_turn(req.sessionId, updated_ui)

        prior_reasoning: str = rec.get("reasoningText") or ""
        api_key, base_url = load_deepseek_config(application.state.secret_file)
        queue: asyncio.Queue[dict[str, Any] | None] = asyncio.Queue()
        application.state.active_streams.add(req.sessionId)

        async def _producer_chat() -> None:
            reasoning_acc: list[str] = []
            content_acc: list[str] = []
            last_ckpt = time.monotonic()
            try:
                async for chunk in stream_deepseek_completion(api_key, base_url, req.model, llm_messages, None):
                    await queue.put(chunk)
                    if chunk["type"] == "reasoning":
                        reasoning_acc.append(chunk["delta"])
                    elif chunk["type"] == "content":
                        content_acc.append(chunk["delta"])
                    elif chunk["type"] == "error":
                        content_acc.append(f"\n\n> ⚠️ {chunk['delta']}")
                    now_m = time.monotonic()
                    if now_m - last_ckpt >= 1.2:
                        last_ckpt = now_m
                        merged_r = (
                            f"{prior_reasoning}\n\n--- [追问深度思考] ---\n{''.join(reasoning_acc).strip()}"
                            if reasoning_acc and prior_reasoning
                            else ("".join(reasoning_acc).strip() or prior_reasoning)
                        )
                        store.update_session_turn(
                            req.sessionId,
                            [*updated_ui, {"role": "assistant", "content": "".join(content_acc).strip()}],
                            merged_r,
                        )
            finally:
                full_reply = "".join(content_acc).strip()
                merged_r = (
                    f"{prior_reasoning}\n\n--- [追问深度思考] ---\n{''.join(reasoning_acc).strip()}"
                    if reasoning_acc and prior_reasoning
                    else ("".join(reasoning_acc).strip() or prior_reasoning)
                )
                store.update_session_turn(
                    req.sessionId,
                    [*updated_ui, {"role": "assistant", "content": full_reply}],
                    merged_r,
                )
                application.state.active_streams.discard(req.sessionId)
                await queue.put(None)

        asyncio.create_task(_producer_chat())

        async def event_stream():
            while True:
                item = await queue.get()
                if item is None:
                    break
                yield sse_pack(item)
            yield sse_pack({"type": "done", "sessionId": req.sessionId})

        return StreamingResponse(
            event_stream(),
            media_type="text/event-stream",
            headers={"X-Accel-Buffering": "no", "Cache-Control": "no-cache, no-store"},
        )

    return application


app = create_app()
