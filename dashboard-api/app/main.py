from __future__ import annotations

import asyncio
import json
import math
import os
import re
import statistics
import time
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx
from fastapi import FastAPI, HTTPException, Request
from fastapi.middleware.trustedhost import TrustedHostMiddleware


APP_VERSION = "1.0.0"
CANDLE_LIMIT_MAX = 500
FREQTRADE_READ_ENDPOINTS = frozenset(
    {
        "/api/v1/health",
        "/api/v1/pair_candles",
        "/api/v1/profit",
        "/api/v1/show_config",
        "/api/v1/status",
        "/api/v1/version",
        "/api/v1/whitelist",
    }
)
EXPECTED_CONTAINERS = frozenset(
    {
        "sam-freqtrade",
        "sam-dashboard",
        "sam-dashboard-api",
        "sam-freqtrade-read-proxy",
        "sam-research-api",
        "sam-smartmoney-api",
        "sam-agent-api",
    }
)
DOCKER_STATUS_PATH = Path("/runtime/docker-status.json")
SAFETY = {
    "dryRun": True,
    "liveTradingEnabled": False,
    "autoExecutionEnabled": False,
    "humanApprovalRequired": True,
    "orderEndpointsExposed": False,
}


class UpstreamUnavailable(RuntimeError):
    pass


class SafetyBoundaryViolation(RuntimeError):
    pass


def iso_now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def safe_float(value: Any, default: float = 0.0) -> float:
    try:
        number = float(value)
        return number if math.isfinite(number) else default
    except (TypeError, ValueError):
        return default


def clamp(value: float, low: float = 0.0, high: float = 100.0) -> float:
    return max(low, min(high, value))


def format_duration(seconds: float) -> str:
    seconds = max(0, int(seconds))
    days, seconds = divmod(seconds, 86400)
    hours, seconds = divmod(seconds, 3600)
    minutes, _ = divmod(seconds, 60)
    if days:
        return f"{days}d {hours}h"
    if hours:
        return f"{hours}h {minutes}m"
    return f"{minutes}m"


def relative_age(timestamp: Any) -> tuple[float | None, str]:
    if timestamp is None:
        return None, "unknown"
    numeric = safe_float(timestamp, -1)
    if numeric < 0:
        return None, "unknown"
    if numeric > 10_000_000_000:
        numeric /= 1000
    age = max(0.0, time.time() - numeric)
    if age < 60:
        return age, f"{int(age)}s ago"
    if age < 3600:
        return age, f"{int(age // 60)}m ago"
    return age, f"{int(age // 3600)}h ago"


def strategy_time(value: Any) -> str:
    text = str(value or "")
    match = re.search(r"T(\d{2}:\d{2})", text)
    return match.group(1) if match else text[:16]


@asynccontextmanager
async def lifespan(app: FastAPI):
    proxy_token = os.getenv("SAM_READ_PROXY_TOKEN", "")
    if not re.fullmatch(r"[0-9a-f]{64}", proxy_token):
        raise RuntimeError("Read proxy token is not configured")
    timeout = httpx.Timeout(3.0, connect=1.0)
    limits = httpx.Limits(max_connections=8, max_keepalive_connections=4)
    app.state.freqtrade = httpx.AsyncClient(
        base_url=os.getenv("FREQTRADE_BASE_URL", "http://freqtrade-read-proxy:8001"),
        headers={
            "Accept": "application/json",
            "User-Agent": f"sam-dashboard-adapter/{APP_VERSION}",
            "X-Sam-Read-Token": proxy_token,
        },
        timeout=timeout,
        limits=limits,
        trust_env=False,
    )
    try:
        yield
    finally:
        await app.state.freqtrade.aclose()


app = FastAPI(
    title="Sam Trader Dashboard Adapter",
    version=APP_VERSION,
    docs_url=None,
    redoc_url=None,
    openapi_url=None,
    lifespan=lifespan,
)
app.add_middleware(
    TrustedHostMiddleware,
    allowed_hosts=["127.0.0.1", "localhost", "pi.local", "dashboard-api"],
)


@app.middleware("http")
async def security_headers(request: Request, call_next):
    response = await call_next(request)
    response.headers["Cache-Control"] = "no-store"
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["Referrer-Policy"] = "no-referrer"
    return response


async def freqtrade_json(request: Request, path: str, params: dict[str, Any] | None = None) -> Any:
    if path not in FREQTRADE_READ_ENDPOINTS:
        raise SafetyBoundaryViolation("Non-whitelisted Freqtrade endpoint")
    try:
        response = await request.app.state.freqtrade.get(path, params=params)
        response.raise_for_status()
        return response.json()
    except (httpx.HTTPError, ValueError) as exc:
        raise UpstreamUnavailable("Freqtrade read API unavailable") from exc


def require_dry_run(config: dict[str, Any]) -> None:
    safe = (
        config.get("dry_run") is True
        and str(config.get("trading_mode", "")).lower() == "spot"
        and config.get("force_entry_enable") is False
    )
    if not safe:
        raise SafetyBoundaryViolation("Dry-run safety assertion failed")


def read_cpu_totals() -> tuple[int, int]:
    fields = Path("/host/proc/stat").read_text(encoding="utf-8").splitlines()[0].split()[1:]
    values = [int(item) for item in fields]
    idle = values[3] + (values[4] if len(values) > 4 else 0)
    return sum(values), idle


async def cpu_percent() -> float:
    total_a, idle_a = read_cpu_totals()
    await asyncio.sleep(0.12)
    total_b, idle_b = read_cpu_totals()
    delta_total = max(1, total_b - total_a)
    return round(clamp((1 - (idle_b - idle_a) / delta_total) * 100), 1)


def host_metrics_sync() -> dict[str, Any]:
    mem = {}
    for line in Path("/host/proc/meminfo").read_text(encoding="utf-8").splitlines():
        key, value = line.split(":", 1)
        mem[key] = int(value.strip().split()[0])
    total_kib = mem.get("MemTotal", 0)
    available_kib = mem.get("MemAvailable", 0)
    used_kib = max(0, total_kib - available_kib)
    memory_percent = round((used_kib / total_kib * 100) if total_kib else 0, 1)

    uptime_seconds = safe_float(Path("/host/proc/uptime").read_text(encoding="utf-8").split()[0])
    load_parts = Path("/host/proc/loadavg").read_text(encoding="utf-8").split()
    load_1m = safe_float(load_parts[0] if load_parts else 0)
    cpu_lines = Path("/host/proc/stat").read_text(encoding="utf-8").splitlines()
    cores = len([line for line in cpu_lines if re.match(r"^cpu\d+\s", line)])

    temperatures = []
    for path in Path("/host/sys/thermal").glob("thermal_zone*/temp"):
        try:
            value = safe_float(path.read_text(encoding="utf-8").strip())
            if value > 1000:
                value /= 1000
            if 0 < value < 150:
                temperatures.append(value)
        except OSError:
            continue
    temperature = round(temperatures[0], 1) if temperatures else None

    stat = os.statvfs("/host/storage")
    disk_total = stat.f_blocks * stat.f_frsize
    disk_free = stat.f_bavail * stat.f_frsize
    disk_used = max(0, disk_total - disk_free)
    disk_percent = round((disk_used / disk_total * 100) if disk_total else 0, 1)

    return {
        "memoryPercent": memory_percent,
        "memoryUsedGiB": round(used_kib / 1024 / 1024, 1),
        "memoryTotalGiB": round(total_kib / 1024 / 1024, 1),
        "uptimeSeconds": uptime_seconds,
        "load1m": load_1m,
        "cores": cores,
        "temperature": temperature,
        "diskPercent": disk_percent,
        "diskFreeGiB": round(disk_free / 1024 / 1024 / 1024, 1),
    }


async def host_metrics() -> dict[str, Any]:
    cpu, other = await asyncio.gather(cpu_percent(), asyncio.to_thread(host_metrics_sync))
    other["cpuPercent"] = cpu
    return other


def docker_status() -> tuple[str, dict[str, dict[str, str]]]:
    try:
        stat = DOCKER_STATUS_PATH.stat()
        if time.time() - stat.st_mtime > 60:
            raise UpstreamUnavailable("Docker status snapshot is stale")
        payload = json.loads(DOCKER_STATUS_PATH.read_text(encoding="utf-8"))
    except (OSError, ValueError, TypeError) as exc:
        raise UpstreamUnavailable("Docker status snapshot is unavailable") from exc

    raw_containers = payload.get("containers")
    if not isinstance(raw_containers, dict):
        raise UpstreamUnavailable("Docker status snapshot is invalid")
    containers: dict[str, dict[str, str]] = {}
    for name in EXPECTED_CONTAINERS:
        item = raw_containers.get(name)
        if not isinstance(item, dict):
            continue
        containers[name] = {
            "status": str(item.get("status", "unknown"))[:32],
            "state": str(item.get("state", "unknown"))[:32],
            "image": str(item.get("image", "unknown"))[:160],
        }
    docker_version = str(payload.get("dockerVersion", "unknown"))[:64]
    freqtrade = containers.get("sam-freqtrade", {})
    if docker_version in {"", "unknown", "unavailable"} or freqtrade.get("state") != "running":
        raise UpstreamUnavailable("Docker status snapshot does not confirm Freqtrade runtime")
    return docker_version, containers


def host_name() -> str:
    try:
        value = Path("/host/etc/hostname").read_text(encoding="utf-8").strip()
    except OSError:
        value = "pi"
    return value[:64] if re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}", value) else "pi"


def timeframe_seconds(timeframe: str) -> int:
    match = re.fullmatch(r"(\d+)([smhdwM])", timeframe.strip())
    if not match:
        return 14400
    value, unit = int(match.group(1)), match.group(2)
    return value * {"s": 1, "m": 60, "h": 3600, "d": 86400, "w": 604800, "M": 2592000}[unit]


def candle_records(payload: dict[str, Any]) -> list[dict[str, Any]]:
    columns = [str(item) for item in payload.get("columns", [])]
    records = []
    for row in payload.get("data", []):
        if isinstance(row, dict):
            record = row
        elif isinstance(row, list) and columns:
            record = dict(zip(columns, row, strict=False))
        else:
            continue
        close = safe_float(record.get("close"), -1)
        if close > 0:
            records.append({"date": record.get("date") or record.get("timestamp"), "close": close})
    return records


def market_asset(pair: str, timeframe: str, payload: dict[str, Any]) -> dict[str, Any] | None:
    records = candle_records(payload)
    seconds_per_bar = timeframe_seconds(timeframe)
    if seconds_per_bar > 86400:
        return None
    bars_per_day = max(1, math.ceil(86400 / seconds_per_bar))
    if len(records) < bars_per_day + 1:
        return None
    closes = [item["close"] for item in records]
    anchor = closes[max(0, len(closes) - 1 - bars_per_day)]
    change = ((closes[-1] / anchor) - 1) * 100 if anchor else 0.0
    returns = [math.log(closes[index] / closes[index - 1]) for index in range(1, len(closes)) if closes[index - 1] > 0]
    volatility = statistics.pstdev(returns[-20:]) * math.sqrt(bars_per_day) * 100 if len(returns) > 1 else 0.0
    mean = statistics.fmean(closes[-min(20, len(closes)):])
    trend = "bullish" if closes[-1] >= mean else "bearish"
    score = round(clamp(50 + clamp(change * 2.5, -25, 25) + (6 if trend == "bullish" else -6)))
    return {
        "symbol": pair.split("/", 1)[0],
        "pair": pair,
        "price": round(closes[-1], 8),
        "change24h": round(change, 2),
        "volatility": round(volatility, 2),
        "trend": trend,
        "spark": [round(value, 8) for value in closes[-30:]],
        "score": score,
        "asOf": records[-1].get("date"),
    }


def upstream_http_error(detail: str) -> HTTPException:
    return HTTPException(status_code=503, detail=detail)


@app.get("/healthz")
async def healthz() -> dict[str, str]:
    return {"status": "ok", "mode": "read-only", "version": APP_VERSION}


@app.get("/api/system/status")
async def system_status(request: Request) -> dict[str, Any]:
    try:
        config, health, ft_version, metrics = await asyncio.gather(
            freqtrade_json(request, "/api/v1/show_config"),
            freqtrade_json(request, "/api/v1/health"),
            freqtrade_json(request, "/api/v1/version"),
            host_metrics(),
        )
        if not all(isinstance(item, dict) for item in (config, health, ft_version, metrics)):
            raise UpstreamUnavailable("Unexpected Freqtrade system response")
        require_dry_run(config)
    except SafetyBoundaryViolation as exc:
        raise upstream_http_error("Dry-run safety verification failed") from exc
    except (UpstreamUnavailable, OSError) as exc:
        raise upstream_http_error("Required read-only system source is unavailable") from exc

    try:
        docker_version, containers = await asyncio.to_thread(docker_status)
        docker_online = True
    except UpstreamUnavailable:
        docker_version, containers, docker_online = "unavailable", {}, False

    age_seconds, age_text = relative_age(health.get("last_process_ts"))
    freqtrade_fresh = age_seconds is not None and age_seconds < 120
    temperature = metrics["temperature"]
    health_score = 100
    if not docker_online:
        health_score -= 35
    if not freqtrade_fresh:
        health_score -= 30
    if temperature is None:
        health_score -= 5
    elif temperature >= 75:
        health_score -= 25
    elif temperature >= 65:
        health_score -= 10
    if metrics["diskPercent"] >= 90:
        health_score -= 20

    def container_state(name: str, fallback: str = "unknown") -> str:
        return containers.get(name, {}).get("status", fallback)

    services = [
        {"name": "Docker Engine", "status": "running" if docker_online else "unavailable", "version": docker_version},
        {"name": "Freqtrade", "status": "healthy" if freqtrade_fresh else "stale", "version": str(ft_version.get("version", "unknown"))},
        {"name": "Dashboard API", "status": container_state("sam-dashboard-api", "running"), "version": APP_VERSION},
        {"name": "Dashboard Web", "status": container_state("sam-dashboard", "starting"), "version": containers.get("sam-dashboard", {}).get("image", "nginx")},
    ]
    return {
        "updatedAt": iso_now(),
        "source": "raspberry-pi-live",
        "node": {
            "name": host_name(),
            "status": "online" if health_score >= 70 else "degraded",
            "uptime": format_duration(metrics["uptimeSeconds"]),
            "health": max(0, health_score),
        },
        "hardware": [
            {"label": "CPU", "value": f"{metrics['cpuPercent']:.1f}%", "detail": f"{metrics['cores']} cores · load {metrics['load1m']:.2f}", "level": metrics["cpuPercent"]},
            {"label": "MEMORY", "value": f"{metrics['memoryPercent']:.1f}%", "detail": f"{metrics['memoryUsedGiB']:.1f} / {metrics['memoryTotalGiB']:.1f} GiB", "level": metrics["memoryPercent"]},
            {"label": "TEMPERATURE", "value": f"{temperature:.1f}°C" if temperature is not None else "N/A", "detail": "Pi thermal sensor", "level": temperature or 0},
            {"label": "DISK", "value": f"{metrics['diskPercent']:.1f}%", "detail": f"{metrics['diskFreeGiB']:.1f} GiB free", "level": metrics["diskPercent"]},
        ],
        "services": services,
        "data": [
            {"name": "System Metrics", "updated": "just now", "integrity": 100},
            {"name": "Docker Runtime", "updated": "just now" if docker_online else "unavailable", "integrity": 100 if docker_online else 0},
            {"name": "Freqtrade REST", "updated": age_text, "integrity": 100 if freqtrade_fresh else 65},
        ],
        "docker": {"version": docker_version, "status": "running" if docker_online else "unavailable", "containers": containers},
        "safety": SAFETY,
    }


@app.get("/api/strategy/status")
async def strategy_status(request: Request) -> dict[str, Any]:
    try:
        config, whitelist, profit, open_trades = await asyncio.gather(
            freqtrade_json(request, "/api/v1/show_config"),
            freqtrade_json(request, "/api/v1/whitelist"),
            freqtrade_json(request, "/api/v1/profit"),
            freqtrade_json(request, "/api/v1/status"),
        )
        if not all(isinstance(item, dict) for item in (config, whitelist, profit)) or not isinstance(open_trades, list):
            raise UpstreamUnavailable("Unexpected Freqtrade strategy response")
        require_dry_run(config)
    except SafetyBoundaryViolation as exc:
        raise upstream_http_error("Dry-run safety verification failed") from exc
    except UpstreamUnavailable as exc:
        raise upstream_http_error("Freqtrade strategy read API unavailable") from exc

    winrate = safe_float(profit.get("winrate"))
    if abs(winrate) <= 1:
        winrate *= 100
    drawdown = safe_float(profit.get("max_drawdown"))
    if abs(drawdown) <= 1:
        drawdown *= 100
    signals = []
    trades = [trade for trade in (open_trades if isinstance(open_trades, list) else []) if isinstance(trade, dict)][:20]
    for trade in trades:
        signals.append(
            {
                "time": strategy_time(trade.get("open_date")),
                "pair": str(trade.get("pair", "unknown")),
                "signal": "OPEN POSITION",
                "confidence": None,
                "reason": str(trade.get("enter_tag") or "Active dry-run position; no confidence score"),
            }
        )
    return {
        "updatedAt": iso_now(),
        "source": "freqtrade-rest",
        "name": str(config.get("strategy") or "Unknown strategy"),
        "version": str(config.get("strategy_version") or "runtime"),
        "mode": "DRY-RUN",
        "state": str(config.get("state") or "unknown").upper(),
        "timeframe": str(config.get("timeframe") or "unknown"),
        "universe": [str(item) for item in whitelist.get("whitelist", [])],
        "metrics": {
            "return": round(safe_float(profit.get("profit_all_percent")), 2),
            "sharpe": round(safe_float(profit.get("sharpe")), 2),
            "maxDrawdown": round(abs(drawdown), 2),
            "winRate": round(winrate, 2),
            "trades": int(safe_float(profit.get("trade_count"))),
            "profitFactor": round(safe_float(profit.get("profit_factor")), 2),
        },
        "signals": signals,
        "openTrades": [
            {
                "id": int(safe_float(trade.get("trade_id"))),
                "pair": str(trade.get("pair") or "unknown"),
                "isOpen": trade.get("is_open") is True,
                "profitPercent": round(safe_float(trade.get("profit_pct")), 6),
                "openedAt": str(trade.get("open_date") or ""),
            }
            for trade in trades
        ],
        "safety": SAFETY,
    }


@app.get("/api/market/overview")
async def market_overview(request: Request) -> dict[str, Any]:
    try:
        config, whitelist = await asyncio.gather(
            freqtrade_json(request, "/api/v1/show_config"),
            freqtrade_json(request, "/api/v1/whitelist"),
        )
        if not isinstance(config, dict) or not isinstance(whitelist, dict):
            raise UpstreamUnavailable("Unexpected Freqtrade market response")
        require_dry_run(config)
    except SafetyBoundaryViolation as exc:
        raise upstream_http_error("Dry-run safety verification failed") from exc
    except UpstreamUnavailable as exc:
        raise upstream_http_error("Freqtrade market read API unavailable") from exc

    timeframe = str(config.get("timeframe") or "4h")
    pairs = [str(item) for item in whitelist.get("whitelist", [])][:12]
    seconds_per_bar = timeframe_seconds(timeframe)
    required_bars = math.ceil(86400 / seconds_per_bar) + 1 if seconds_per_bar <= 86400 else CANDLE_LIMIT_MAX + 1
    candle_limit = min(CANDLE_LIMIT_MAX, max(30, required_bars))

    async def load_pair(pair: str) -> tuple[str, dict[str, Any] | None]:
        try:
            payload = await freqtrade_json(
                request,
                "/api/v1/pair_candles",
                {"pair": pair, "timeframe": timeframe, "limit": candle_limit},
            )
            if not isinstance(payload, dict):
                return pair, None
            return pair, market_asset(pair, timeframe, payload)
        except UpstreamUnavailable:
            return pair, None

    results = await asyncio.gather(*(load_pair(pair) for pair in pairs))
    assets = [asset for _, asset in results if asset]
    missing_pairs = [pair for pair, asset in results if not asset]
    if not assets:
        raise upstream_http_error("No live market candles are available")

    average_score = round(statistics.fmean(asset["score"] for asset in assets))
    average_change = statistics.fmean(asset["change24h"] for asset in assets)
    regime = "RISK-ON" if average_score >= 58 else "RISK-OFF" if average_score <= 42 else "NEUTRAL"
    label = "BULLISH" if average_score >= 58 else "BEARISH" if average_score <= 42 else "NEUTRAL"
    return {
        "updatedAt": iso_now(),
        "source": "freqtrade-rest-public-market",
        "timeframe": timeframe,
        "regime": regime,
        "assets": [
            {key: value for key, value in asset.items() if key not in {"score", "asOf"}}
            for asset in assets
        ],
        "sentiment": [
            {"market": "CRYPTO", "score": average_score, "label": label, "change": f"{average_change:+.1f}"}
        ],
        "scan": [
            {
                "symbol": asset["symbol"],
                "signal": "TREND UP" if asset["trend"] == "bullish" else "TREND DOWN",
                "score": asset["score"],
                "timeframe": timeframe.upper(),
                "state": "watch" if asset["score"] >= 60 else "monitor",
            }
            for asset in assets
        ],
        "_meta": {"partial": bool(missing_pairs), "missingPairs": missing_pairs},
        "safety": SAFETY,
    }
