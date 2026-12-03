from __future__ import annotations

import base64
import binascii
import os
import re
import secrets
from contextlib import asynccontextmanager
from typing import Any

import httpx
from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.middleware.trustedhost import TrustedHostMiddleware
from fastapi.responses import JSONResponse, Response


APP_VERSION = "1.0.0"
CANDLE_LIMIT_MAX = 500
PAIR_PATTERN = re.compile(r"^[A-Z0-9][A-Z0-9._-]{0,19}/[A-Z0-9][A-Z0-9._-]{0,19}$")
TIMEFRAME_PATTERN = re.compile(r"^[1-9][0-9]{0,2}[smhdwM]$")


@asynccontextmanager
async def lifespan(app: FastAPI):
    def decode_secret(name: str) -> str:
        try:
            value = base64.b64decode(os.getenv(name, ""), validate=True).decode("utf-8")
        except (binascii.Error, UnicodeDecodeError) as exc:
            raise RuntimeError(f"Invalid encoded proxy credential: {name}") from exc
        return value

    username = decode_secret("SAM_FT_USERNAME_B64")
    password = decode_secret("SAM_FT_PASSWORD_B64")
    proxy_token = os.getenv("SAM_READ_PROXY_TOKEN", "")
    if not username or not password or not re.fullmatch(r"[0-9a-f]{64}", proxy_token):
        raise RuntimeError("Freqtrade proxy credentials are not configured")
    app.state.proxy_token = proxy_token

    app.state.upstream = httpx.AsyncClient(
        base_url=os.getenv("FREQTRADE_UPSTREAM_URL", "http://sam-freqtrade:8080"),
        auth=httpx.BasicAuth(username, password),
        headers={"Accept": "application/json", "User-Agent": f"sam-freqtrade-read-proxy/{APP_VERSION}"},
        timeout=httpx.Timeout(3.0, connect=1.0),
        limits=httpx.Limits(max_connections=8, max_keepalive_connections=4),
        trust_env=False,
    )
    try:
        yield
    finally:
        await app.state.upstream.aclose()


app = FastAPI(
    title="Sam Trader Freqtrade Read Proxy",
    version=APP_VERSION,
    docs_url=None,
    redoc_url=None,
    openapi_url=None,
    lifespan=lifespan,
)
app.add_middleware(
    TrustedHostMiddleware,
    allowed_hosts=["127.0.0.1", "localhost", "freqtrade-read-proxy", "sam-freqtrade-read-proxy"],
)


@app.middleware("http")
async def read_only_boundary(request: Request, call_next):
    if request.method != "GET":
        return JSONResponse(status_code=405, content={"detail": "Read-only proxy"})
    if request.url.path != "/healthz" and not secrets.compare_digest(
        request.headers.get("X-Sam-Read-Token", ""), request.app.state.proxy_token
    ):
        return JSONResponse(status_code=401, content={"detail": "Read token required"})
    response = await call_next(request)
    response.headers["Cache-Control"] = "no-store"
    response.headers["X-Content-Type-Options"] = "nosniff"
    return response


async def upstream_get(request: Request, path: str, params: dict[str, Any] | None = None) -> Response:
    try:
        response = await request.app.state.upstream.get(path, params=params)
        response.raise_for_status()
        if len(response.content) > 2_000_000:
            raise HTTPException(status_code=502, detail="Freqtrade response exceeds read-only proxy limit")
        return Response(content=response.content, media_type="application/json")
    except httpx.HTTPError as exc:
        raise HTTPException(status_code=503, detail="Freqtrade read source unavailable") from exc


@app.get("/healthz")
async def healthz() -> dict[str, str]:
    return {"status": "ok", "mode": "exact-get-allowlist", "version": APP_VERSION}


@app.get("/api/v1/show_config")
async def show_config(request: Request) -> Any:
    return await upstream_get(request, "/api/v1/show_config")


@app.get("/api/v1/status")
async def status(request: Request) -> Any:
    return await upstream_get(request, "/api/v1/status")


@app.get("/api/v1/profit")
async def profit(request: Request) -> Any:
    return await upstream_get(request, "/api/v1/profit")


@app.get("/api/v1/whitelist")
async def whitelist(request: Request) -> Any:
    return await upstream_get(request, "/api/v1/whitelist")


@app.get("/api/v1/health")
async def freqtrade_health(request: Request) -> Any:
    return await upstream_get(request, "/api/v1/health")


@app.get("/api/v1/version")
async def version(request: Request) -> Any:
    return await upstream_get(request, "/api/v1/version")


@app.get("/api/v1/pair_candles")
async def pair_candles(
    request: Request,
    pair: str = Query(min_length=3, max_length=41),
    timeframe: str = Query(min_length=2, max_length=4),
    limit: int = Query(default=30, ge=2, le=CANDLE_LIMIT_MAX),
) -> Any:
    if not PAIR_PATTERN.fullmatch(pair) or not TIMEFRAME_PATTERN.fullmatch(timeframe):
        raise HTTPException(status_code=422, detail="Invalid market query")
    return await upstream_get(
        request,
        "/api/v1/pair_candles",
        {"pair": pair, "timeframe": timeframe, "limit": limit},
    )
