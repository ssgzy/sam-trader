"""Sam Trader AI 开仓把关与防爆仓微服务入口 (main.py · 端口 :8005)

提供接口：
- `GET  /api/agent/status`              ：检查 DeepSeek Key 是否已就绪、支持的模型列表、历史记录总数
- `GET  /api/agent/history`             ：获取最近 25 条风控把关历史摘要
- `GET  /api/agent/history/{session_id}`：加载单次会话完整详情（含 `isStreaming` 后台生成状态标志）
- `POST /api/agent/analyze`             ：发起新开仓把关或持仓急救（先秒回 `quant` 硬风控卡片，再流式推送思考链与建议）
- `POST /api/agent/chat`                ：基于同一次因子快照继续多轮追问

架构亮点：
- 物理隔离真实交易权限（只暴露 GET/POST 查询分析，无任何交易所下单接口）。
- DeepSeek 流式推演放入独立后台任务 (`_producer`) + `asyncio.Queue`，每 1.2 秒增量落盘 SQLite，即使前端刷新网页也不会中断生成。
"""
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
from .deepseek import (
    ALLOWED_MODELS,
    build_followup_user_prompt,
    build_initial_user_prompt,
    load_deepseek_config,
    stream_deepseek_completion,
)
from .hermes_proxy import create_hermes_router
from .journal import create_journal_router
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
    contractLeverage: float = Field(default=100.0, ge=1.0, le=125.0)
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
    resolved_hermes_sock = Path(os.getenv("SAM_HERMES_SOCKET_PATH", "/hermes-sock/api.sock"))
    resolved_hermes_secret = Path(os.getenv("SAM_HERMES_SECRET_FILE", "/secrets/hermes.env"))
    allowed_hosts = [
        h.strip()
        for h in os.getenv(
            "SAM_AGENT_ALLOWED_HOSTS",
            "127.0.0.1,localhost,pi.local,sam-agent-api,agent-api",
        ).split(",")
        if h.strip()
    ]
    allowed_origins = {
        o.strip().lower()
        for o in os.getenv(
            "SAM_AGENT_ALLOWED_ORIGINS",
            "127.0.0.1,localhost,pi.local,sam-pi.tail6000d9.ts.net",
        ).split(",")
        if o.strip()
    }

    application = FastAPI(
        title="Sam Trader AI Risk Gatekeeper API",
        version=__version__,
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
    )
    application.state.runtime_dir = resolved_runtime
    application.state.data_dir = resolved_data
    application.state.secret_file = resolved_secret
    application.state.store = AgentHistoryStore(resolved_data / "agent_history.db")
    application.state.active_streams = set()
    application.add_middleware(TrustedHostMiddleware, allowed_hosts=allowed_hosts)

    @application.middleware("http")
    async def method_and_origin_guard(request: Request, call_next):
        allow_full_crud = (
            request.url.path.startswith("/api/hermes/sessions/")
            or request.url.path.startswith("/api/journal/")
        )
        allowed_methods = ("GET", "POST", "PATCH", "DELETE") if allow_full_crud else ("GET", "POST")
        if request.method not in allowed_methods:
            return JSONResponse(
                status_code=405,
                content={
                    "schemaVersion": SCHEMA_VERSION,
                    "actionable": False,
                    "safety": dict(SAFETY),
                    "error": {"code": "method_not_allowed", "message": f"Only {', '.join(allowed_methods)} allowed"},
                },
                headers={"Allow": ", ".join(allowed_methods)},
            )

        if request.method in ("POST", "PATCH", "DELETE"):
            origin = request.headers.get("origin")
            if origin:
                parsed = urlparse(origin)
                req_host = (request.headers.get("host") or "").split(":")[0].lower()
                origin_host = (parsed.hostname or "").lower()
                if origin_host not in allowed_origins and origin_host != req_host:
                    return JSONResponse(
                        status_code=403,
                        content={"error": {"code": "forbidden_origin", "message": "Cross-origin mutation rejected"}},
                    )

        response = await call_next(request)
        response.headers["Cache-Control"] = "no-store"
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["Referrer-Policy"] = "no-referrer"
        return response

    application.include_router(
        create_hermes_router(resolved_runtime, resolved_hermes_sock, resolved_hermes_secret)
    )
    application.include_router(
        create_journal_router(resolved_runtime, resolved_data)
    )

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
        if isinstance(rec.get("quant"), dict):
            rec["quant"] = {k: v for k, v in rec["quant"].items() if not k.startswith("_")}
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
                req.contractLeverage,
                data_dir=application.state.data_dir,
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

        # 将 DeepSeek 流式拉取放入独立后台协程 (_producer)：
        # 即使浏览器中途切走或按 F5 断开 SSE 连接，后台仍会完整生成并每 1.2 秒向 SQLite 增量存档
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
            # 第 1 帧：秒级返回 Python 算好的定量风控卡片 (quant)，让前端左侧面板立刻渲染点位与滑块上限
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

        prev_quant: dict[str, Any] = rec["quant"]
        initial_quant: dict[str, Any] = prev_quant.get("_initialQuant") or {
            k: v for k, v in prev_quant.items() if not k.startswith("_")
        }
        msg_text = req.message.strip()

        # Re-collect live multi-timeframe klines, Smart Money, whales & OKX positions on every follow-up!
        sym = str(prev_quant.get("symbol") or "BTC")
        if "做多" in msg_text and "做空" not in msg_text:
            target_side: Literal["long", "short", "auto"] = "long"
        elif "做空" in msg_text and "做多" not in msg_text:
            target_side = "short"
        else:
            raw_side = str(prev_quant.get("requestedSide") or prev_quant.get("evaluatedSide") or "auto")
            target_side = raw_side if raw_side in ("long", "short", "auto") else "auto"  # type: ignore[assignment]

        mode_raw = str(prev_quant.get("mode") or "new_trade")
        mode_val: Literal["new_trade", "position_rescue"] = (
            "position_rescue" if mode_raw == "position_rescue" else "new_trade"
        )
        sz_cfg = prev_quant.get("sizing100xCross") or {}
        cap_usd = float(sz_cfg.get("capitalUsd") or 1000.0)
        contract_lev = float(sz_cfg.get("contractLeverage") or 100.0)
        max_risk = float(sz_cfg.get("maxRiskBudgetPct") or 2.0)
        habit_sl = float(sz_cfg.get("habitSliderPct") or 5.0)
        rescue_cfg = prev_quant.get("positionRescue") or {}
        pos_entry = float(rescue_cfg["entryPrice"]) if rescue_cfg.get("entryPrice") else None
        pos_side_raw = str(rescue_cfg.get("side") or prev_quant.get("evaluatedSide") or "long")
        pos_side_val: Literal["long", "short"] = "short" if pos_side_raw == "short" else "long"
        pos_slider = float(rescue_cfg.get("slider100xPct") or 5.0)

        fresh_quant: dict[str, Any] | None = None
        try:
            fresh_quant = await asyncio.to_thread(
                build_quant_context_and_gate,
                application.state.runtime_dir,
                sym,
                target_side,
                mode_val,
                cap_usd,
                max_risk,
                habit_sl,
                pos_entry,
                pos_side_val,
                pos_slider,
                contract_lev,
                data_dir=application.state.data_dir,
            )
        except Exception:
            fresh_quant = None

        stored_quant = {**fresh_quant, "_initialQuant": initial_quant} if fresh_quant else None

        prior_ui: list[dict[str, str]] = rec["messages"]
        llm_messages: list[dict[str, str]] = [
            {"role": "user", "content": build_initial_user_prompt(initial_quant, prior_ui[0]["content"] if prior_ui else "")}
        ]
        for msg in prior_ui[1:]:
            if msg.get("role") in ("user", "assistant") and msg.get("content"):
                llm_messages.append({"role": msg["role"], "content": msg["content"]})
        llm_messages.append({"role": "user", "content": build_followup_user_prompt(msg_text, prev_quant, fresh_quant)})

        updated_ui = [*prior_ui, {"role": "user", "content": msg_text}]
        store.update_session_turn(req.sessionId, updated_ui, quant=stored_quant)

        prior_reasoning: str = rec.get("reasoningText") or ""
        api_key, base_url = load_deepseek_config(application.state.secret_file)
        queue: asyncio.Queue[dict[str, Any] | None] = asyncio.Queue()
        application.state.active_streams.add(req.sessionId)

        async def _producer_chat() -> None:
            reasoning_acc: list[str] = []
            content_acc: list[str] = []
            last_ckpt = time.monotonic()
            try:
                async for chunk in stream_deepseek_completion(api_key, base_url, req.model, llm_messages, fresh_quant):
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
            if fresh_quant is not None:
                yield sse_pack(
                    {
                        "type": "quant_update",
                        "sessionId": req.sessionId,
                        "quant": fresh_quant,
                    }
                )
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
