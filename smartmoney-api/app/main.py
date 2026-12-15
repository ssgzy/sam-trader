from __future__ import annotations

import json
import os
import time
from datetime import UTC, datetime
from pathlib import Path
from types import MappingProxyType
from typing import Any

from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.middleware.trustedhost import TrustedHostMiddleware
from fastapi.responses import JSONResponse

from . import __version__


SCHEMA_VERSION = "smartmoney.v1"
SAFETY = MappingProxyType(
    {
        "dryRun": True,
        "liveTradingEnabled": False,
        "autoExecutionEnabled": False,
        "humanApprovalRequired": True,
        "orderEndpointsExposed": False,
    }
)


def iso_now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds").replace("+00:00", "Z")


def create_app(
    runtime_dir: Path | None = None,
    max_stale_seconds: int | None = None,
    myrisk_max_stale_seconds: int | None = None,
) -> FastAPI:
    resolved_dir = runtime_dir or Path(os.getenv("SAM_SMARTMONEY_RUNTIME_DIR", "/runtime"))
    resolved_max_stale = max_stale_seconds if max_stale_seconds is not None else int(os.getenv("SAM_SMARTMONEY_MAX_STALE_SECONDS", "300"))
    resolved_myrisk_stale = (
        myrisk_max_stale_seconds
        if myrisk_max_stale_seconds is not None
        else int(os.getenv("SAM_MYRISK_MAX_STALE_SECONDS", "90"))
    )
    allowed_hosts = [
        h.strip()
        for h in os.getenv(
            "SAM_SMARTMONEY_ALLOWED_HOSTS",
            "127.0.0.1,localhost,pi.local,sam-smartmoney-api,smartmoney-api",
        ).split(",")
        if h.strip()
    ]

    application = FastAPI(
        title="Sam Trader Read-Only Smart Money API",
        version=__version__,
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
    )
    application.state.runtime_dir = resolved_dir
    application.state.max_stale_seconds = resolved_max_stale
    application.state.myrisk_max_stale_seconds = resolved_myrisk_stale
    application.add_middleware(TrustedHostMiddleware, allowed_hosts=allowed_hosts)

    @application.middleware("http")
    async def read_only_and_headers(request: Request, call_next):
        if request.method != "GET":
            response = JSONResponse(
                status_code=405,
                content={
                    "schemaVersion": SCHEMA_VERSION,
                    "sourceState": "unavailable",
                    "actionable": False,
                    "safety": dict(SAFETY),
                    "error": {"code": "method_not_allowed", "message": "Read-only GET endpoints only"},
                },
                headers={"Allow": "GET"},
            )
        else:
            response = await call_next(request)
        response.headers["Cache-Control"] = "no-store"
        response.headers["Content-Security-Policy"] = "default-src 'none'; frame-ancestors 'none'"
        response.headers["Referrer-Policy"] = "no-referrer"
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["X-Robots-Tag"] = "noindex, nofollow"
        return response

    def load_snapshot(filename: str) -> dict[str, Any]:
        base = application.state.runtime_dir.resolve()
        candidate = (base / filename).resolve()
        if candidate.parent != base or candidate.suffix != ".json":
            raise HTTPException(status_code=400, detail="Invalid snapshot name")
        if not candidate.is_file() or candidate.is_symlink():
            raise HTTPException(status_code=503, detail=f"Smart Money snapshot unavailable: {filename}")
        try:
            raw = json.loads(candidate.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise HTTPException(status_code=503, detail="Smart Money snapshot unreadable") from exc
        if not isinstance(raw, dict) or "data" not in raw:
            raise HTTPException(status_code=503, detail="Malformed snapshot envelope")
        return raw

    def wrap(raw: dict[str, Any], data: Any, max_stale_override: int | None = None) -> dict[str, Any]:
        max_stale = max_stale_override if max_stale_override is not None else application.state.max_stale_seconds
        meta = raw.get("meta") if isinstance(raw.get("meta"), dict) else {}
        gen_ts = meta.get("generatedTs")
        age = max(0.0, time.time() - float(gen_ts)) if isinstance(gen_ts, (int, float)) else float(max_stale + 1)
        stale = age > max_stale
        avail = True
        if isinstance(data, dict) and data.get("available") is False:
            avail = False
        source_state = "unavailable" if not avail else ("stale" if stale else "live")
        return {
            "schemaVersion": SCHEMA_VERSION,
            "sourceState": source_state,
            "asOf": meta.get("asOf"),
            "generatedAt": meta.get("generatedAt") or iso_now(),
            "stale": stale,
            "freshness": {
                "ageSeconds": round(age, 1),
                "maxAgeSeconds": max_stale,
                "state": "stale" if stale else "fresh",
            },
            "actionable": False,
            "safety": dict(SAFETY),
            "data": data,
        }

    @application.get("/healthz")
    def healthz() -> dict[str, Any]:
        base: Path = application.state.runtime_dir
        ready = (base / "health.json").is_file() and (base / "overview.json").is_file()
        return {"status": "ok", "mode": "read-only", "version": __version__, "dataReady": ready}

    @application.get("/api/smart-money/health")
    def get_health() -> dict[str, Any]:
        raw = load_snapshot("health.json")
        return wrap(raw, raw["data"])

    @application.get("/api/smart-money/overview")
    def get_overview() -> dict[str, Any]:
        raw = load_snapshot("overview.json")
        return wrap(raw, raw["data"])

    @application.get("/api/smart-money/opportunities")
    def get_opportunities(coin: str | None = Query(default=None, max_length=16)) -> dict[str, Any]:
        raw = load_snapshot("opportunities.json")
        data = dict(raw["data"])
        if coin:
            sym = coin.strip().upper()
            data["coins"] = [c for c in data.get("coins", []) if str(c.get("symbol", "")).upper() == sym]
            data["recentScoreLog"] = [r for r in data.get("recentScoreLog", []) if str(r.get("coin", "")).upper() == sym]
            if isinstance(data.get("hourlySeries"), dict):
                data["hourlySeries"] = {k: v for k, v in data["hourlySeries"].items() if k.upper() == sym}
        return wrap(raw, data)

    @application.get("/api/smart-money/whales")
    def get_whales(alias: str | None = Query(default=None, max_length=32)) -> dict[str, Any]:
        raw = load_snapshot("whales.json")
        data = dict(raw["data"])
        if alias:
            target = alias.strip()
            data["whales"] = [w for w in data.get("whales", []) if w.get("alias") == target]
            data["recentFills"] = [f for f in data.get("recentFills", []) if f.get("alias") == target]
            data["recentLedger"] = [l for l in data.get("recentLedger", []) if l.get("alias") == target]
        return wrap(raw, data)

    @application.get("/api/smart-money/tape")
    def get_tape(
        coin: str | None = Query(default=None, max_length=16),
        limit: int = Query(default=60, ge=1, le=100),
    ) -> dict[str, Any]:
        raw = load_snapshot("tape_pool.json")
        data = dict(raw["data"])
        flow = data.get("whaleFlow", [])
        if coin:
            sym = coin.strip().upper()
            flow = [item for item in flow if str(item.get("coin", "")).upper() == sym]
        data["whaleFlow"] = flow[:limit]
        return wrap(raw, data)

    @application.get("/api/smart-money/traders")
    def get_traders() -> dict[str, Any]:
        raw = load_snapshot("traders.json")
        return wrap(raw, raw["data"])

    @application.get("/api/smart-money/intel")
    def get_intel(
        urgentOnly: bool = Query(default=False),
        source: str | None = Query(default=None, max_length=48),
        channel: str | None = Query(default=None, max_length=32),
        limit: int = Query(default=150, ge=1, le=300),
    ) -> dict[str, Any]:
        raw = load_snapshot("intel.json")
        data = dict(raw["data"])
        items = data.get("items", [])
        if urgentOnly:
            items = [i for i in items if i.get("urgent") is True]
        if channel:
            ch = channel.strip().lower()
            items = [i for i in items if str(i.get("channel", "")).lower() == ch]
        if source:
            needle = source.strip().lower()
            items = [i for i in items if needle in str(i.get("source", "")).lower() or needle == str(i.get("channel", "")).lower()]
        data["items"] = items[:limit]
        return wrap(raw, data)

    @application.get("/api/smart-money/calibration")
    def get_calibration() -> dict[str, Any]:
        base = application.state.runtime_dir.resolve()
        candidate = (base / "calibration.json").resolve()
        if not candidate.is_file():
            raw = load_snapshot("opportunities.json")
            cal = raw["data"].get("calibration") if isinstance(raw["data"], dict) else None
            payload = dict(cal) if isinstance(cal, dict) else {"available": False}
        else:
            raw = load_snapshot("calibration.json")
            payload = dict(raw["data"]) if isinstance(raw["data"], dict) else {"available": False}
        payload.setdefault("v2Calibration", {"available": False, "shadowOnly": True})
        payload.setdefault("inversionAlert", {"active": False, "severity": "none"})
        return wrap(raw, payload)

    @application.get("/api/smart-money/event-study")
    def get_event_study(
        category: str | None = Query(default=None, max_length=48),
        symbol: str | None = Query(default=None, max_length=16),
        swimlane: str | None = Query(default=None, max_length=24),
        limit: int = Query(default=100, ge=1, le=300),
    ) -> dict[str, Any]:
        base = application.state.runtime_dir.resolve()
        candidate = (base / "event_study.json").resolve()
        if not candidate.is_file():
            return wrap(
                {"meta": {"generatedAt": iso_now(), "generatedTs": time.time(), "asOf": None}},
                {
                    "available": False,
                    "asOf": None,
                    "summary": {
                        "eventsScanned": 0,
                        "outcomesComputed": 0,
                        "calibratedCategories": 0,
                        "totalCategories": 0,
                    },
                    "categories": [],
                    "recentOutcomes": [],
                },
            )
        raw = load_snapshot("event_study.json")
        data = dict(raw["data"])
        categories = data.get("categories", [])
        outcomes = data.get("recentOutcomes", [])
        if category:
            cat_u = category.strip().upper()
            categories = [c for c in categories if str(c.get("category", "")).upper() == cat_u]
            outcomes = [o for o in outcomes if str(o.get("category", "")).upper() == cat_u]
        if swimlane:
            lane_l = swimlane.strip().lower()
            categories = [c for c in categories if str(c.get("swimlane", "")).lower() == lane_l]
            outcomes = [o for o in outcomes if str(o.get("swimlane", "")).lower() == lane_l]
        if symbol:
            sym_u = symbol.strip().upper()
            outcomes = [o for o in outcomes if str(o.get("symbol", "")).upper() == sym_u]
        data["categories"] = categories
        data["recentOutcomes"] = outcomes[:limit]
        return wrap(raw, data)

    @application.get("/api/smart-money/dryrun-portfolio")
    def get_dryrun_portfolio() -> dict[str, Any]:
        raw = load_snapshot("dryrun_portfolio.json")
        return wrap(raw, raw["data"])

    @application.get("/api/smart-money/shadow-portfolio")
    def get_shadow_portfolio() -> dict[str, Any]:
        base = application.state.runtime_dir.resolve()
        candidate = (base / "shadow_portfolio.json").resolve()
        if not candidate.is_file():
            return wrap(
                {"meta": {"generatedAt": iso_now(), "generatedTs": time.time(), "asOf": None}},
                {
                    "available": False,
                    "assumptions": {},
                    "summary": {
                        "startingEquityUsd": 10000.0,
                        "realizedEquityUsd": 10000.0,
                        "currentEquityUsd": 10000.0,
                        "realizedPnlUsd": 0.0,
                        "unrealizedPnlUsd": 0.0,
                        "totalPnlUsd": 0.0,
                        "totalReturnPct": 0.0,
                        "rawSignalCount": 0,
                        "dedupedSignalCount": 0,
                        "totalTrades": 0,
                        "openTrades": 0,
                        "closedTrades": 0,
                        "winCount": 0,
                        "lossCount": 0,
                        "winRatePct": None,
                        "profitFactor": None,
                        "avgNetRetPct": None,
                        "expectancyUsd": None,
                        "maxDrawdownPct": 0.0,
                    },
                    "equityCurve": [],
                    "byCoin": [],
                    "trades": [],
                    "v2Shadow": {
                        "available": False,
                        "shadowOnly": True,
                        "summary": None,
                        "oosSummary": None,
                        "equityCurve": [],
                        "oosEquityCurve": [],
                        "byCoin": [],
                        "trades": [],
                        "comparison": None,
                    },
                },
            )
        raw = load_snapshot("shadow_portfolio.json")
        payload = dict(raw["data"]) if isinstance(raw["data"], dict) else {"available": False}
        payload.setdefault(
            "v2Shadow",
            {
                "available": False,
                "shadowOnly": True,
                "summary": None,
                "oosSummary": None,
                "equityCurve": [],
                "oosEquityCurve": [],
                "byCoin": [],
                "trades": [],
                "comparison": None,
            },
        )
        return wrap(raw, payload)

    @application.get("/api/smart-money/myrisk")
    def get_myrisk() -> dict[str, Any]:
        base = application.state.runtime_dir.resolve()
        candidate = (base / "myrisk.json").resolve()
        if not candidate.is_file():
            return wrap(
                {"meta": {"generatedAt": iso_now(), "generatedTs": time.time(), "asOf": None}},
                {"available": False, "configured": False, "error": "OKX 快照尚未生成", "account": None, "positions": [], "summary": None},
                max_stale_override=application.state.myrisk_max_stale_seconds,
            )
        raw = load_snapshot("myrisk.json")
        return wrap(raw, raw["data"], max_stale_override=application.state.myrisk_max_stale_seconds)

    @application.get("/api/smart-money/equities")
    def get_equities(
        group: str | None = Query(default=None, max_length=32),
        symbol: str | None = Query(default=None, max_length=16),
    ) -> dict[str, Any]:
        raw = load_snapshot("equities.json")
        data = dict(raw["data"])
        items = data.get("items", [])
        if group:
            g = group.strip().lower()
            items = [i for i in items if str(i.get("group", "")).lower() == g]
        if symbol:
            sym = symbol.strip().upper()
            items = [i for i in items if str(i.get("symbol", "")).upper() == sym]
            if isinstance(data.get("seriesBySymbol"), dict):
                data["seriesBySymbol"] = {k: v for k, v in data["seriesBySymbol"].items() if k.upper() == sym}
            if isinstance(data.get("hkexAnnouncements"), list):
                data["hkexAnnouncements"] = [
                    a for a in data["hkexAnnouncements"] if str(a.get("symbol", "")).upper() == sym
                ]
            if isinstance(data.get("secEdgar"), dict):
                sec_copy = dict(data["secEdgar"])
                if isinstance(sec_copy.get("recentFilings"), list):
                    sec_copy["recentFilings"] = [
                        f for f in sec_copy["recentFilings"] if str(f.get("symbol", "")).upper() == sym
                    ]
                data["secEdgar"] = sec_copy
        data["items"] = items
        data.setdefault("hkexAnnouncements", [])
        data.setdefault("secEdgar", {"available": False, "updatedAt": None, "summary": {}, "recentFilings": []})
        return wrap(raw, data)

    @application.get("/api/smart-money/sec-edgar")
    def get_sec_edgar(
        symbol: str | None = Query(default=None, max_length=16),
        form: str | None = Query(default=None, max_length=16),
        limit: int = Query(default=60, ge=1, le=100),
    ) -> dict[str, Any]:
        base = application.state.runtime_dir.resolve()
        candidate = (base / "sec_edgar.json").resolve()
        if not candidate.is_file():
            return wrap(
                {"meta": {"generatedAt": iso_now(), "generatedTs": time.time(), "asOf": None}},
                {
                    "available": False,
                    "updatedAt": None,
                    "summary": {
                        "totalFilings": 0,
                        "totalFundamentals": 0,
                        "syncedSymbols": 0,
                        "okSymbols": 0,
                        "formCounts": {},
                        "latestFilingAt": None,
                    },
                    "filings": [],
                    "fundamentalsBySymbol": {},
                    "syncState": [],
                },
            )
        raw = load_snapshot("sec_edgar.json")
        data = dict(raw["data"])
        filings = data.get("filings", [])
        if symbol:
            sym = symbol.strip().upper()
            filings = [f for f in filings if str(f.get("symbol", "")).upper() == sym]
            if isinstance(data.get("fundamentalsBySymbol"), dict):
                data["fundamentalsBySymbol"] = {
                    k: v for k, v in data["fundamentalsBySymbol"].items() if k.upper() == sym
                }
            if isinstance(data.get("syncState"), list):
                data["syncState"] = [s for s in data["syncState"] if str(s.get("symbol", "")).upper() == sym]
        if form:
            frm = form.strip().upper()
            filings = [f for f in filings if str(f.get("form", "")).upper() == frm]
        data["filings"] = filings[:limit]
        return wrap(raw, data)

    @application.get("/api/smart-money/timetable")
    def get_timetable(
        symbol: str | None = Query(default=None, max_length=16),
        swimlane: str | None = Query(default=None, max_length=24),
        startTs: int | None = Query(default=None, ge=0),
        endTs: int | None = Query(default=None, ge=0),
    ) -> dict[str, Any]:
        raw = load_snapshot("timetable.json")
        data = dict(raw["data"])
        events = data.get("events", [])
        if symbol:
            sym = symbol.strip().upper()
            events = [e for e in events if sym in [str(s).upper() for s in e.get("symbols", [])]]
        if swimlane:
            lane = swimlane.strip().lower()
            events = [e for e in events if str(e.get("swimlane", "")).lower() == lane]
        if startTs is not None:
            events = [e for e in events if (e.get("occurredTs") or 0) >= startTs]
        if endTs is not None:
            events = [e for e in events if (e.get("occurredTs") or 0) <= endTs]
        data["events"] = events
        return wrap(raw, data)

    @application.get("/api/smart-money/predictions")
    def get_predictions(
        coin: str | None = Query(default=None, max_length=16),
        status: str | None = Query(default=None, max_length=20),
    ) -> dict[str, Any]:
        base = application.state.runtime_dir.resolve()
        candidate = (base / "predictions.json").resolve()
        if not candidate.is_file():
            return wrap(
                {"meta": {"generatedAt": iso_now(), "generatedTs": time.time(), "asOf": None}},
                {
                    "available": False,
                    "dbAvailable": False,
                    "methodologyUpdatedAt": None,
                    "methodologyMarkdown": "",
                    "summary": {
                        "totalCount": 0,
                        "activeCount": 0,
                        "settledValidCount": 0,
                        "calibrationTarget": 30,
                        "hitCount": 0,
                        "missCount": 0,
                        "invalidatedCount": 0,
                        "needsDeepReviewCount": 0,
                        "hitRatePct": None,
                        "avgRealizedEvPct": None,
                        "failStepBreakdown": [],
                    },
                    "items": [],
                },
            )
        raw = load_snapshot("predictions.json")
        data = dict(raw["data"])
        items = data.get("items", [])
        if coin:
            sym = coin.strip().upper()
            items = [i for i in items if str(i.get("coin", "")).upper() == sym]
        if status:
            st = status.strip().lower()
            if st == "open":
                items = [i for i in items if i.get("status") in ("active", "pending_due")]
            else:
                items = [i for i in items if str(i.get("status", "")).lower() == st]
        data["items"] = items
        return wrap(raw, data)

    return application


app = create_app()
