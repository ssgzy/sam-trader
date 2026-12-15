from __future__ import annotations

import asyncio
from contextlib import contextmanager
from datetime import UTC, datetime
from types import MappingProxyType
from typing import Annotated, Any, Iterator

import duckdb
from fastapi import FastAPI, Path as ApiPath, Query, Request
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.trustedhost import TrustedHostMiddleware
from fastapi.responses import JSONResponse

from . import __version__
from .config import Settings
from .read_model import DatasetUnavailable, ResearchMetadata, ResearchReadModel
from .snapshot import SnapshotManager, SnapshotUnavailable, utc_now


SCHEMA_VERSION = "research.v1"
SAFETY = MappingProxyType(
    {
        "dryRun": True,
        "liveTrading": False,
        "autoExecution": False,
        "humanApprovalRequired": True,
        "orderEndpointsExposed": False,
    }
)
IDENTIFIER_PATTERN = r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$"
FILTER_PATTERN = r"^[A-Za-z0-9][A-Za-z0-9 _./:-]{0,79}$"
INTERVAL_PATTERN = r"^(?:[1-9][0-9]{0,2})(?:m|h|d|w)$"

class ApiError(RuntimeError):
    def __init__(
        self,
        status_code: int,
        code: str,
        message: str,
        *,
        metadata: ResearchMetadata | None = None,
        details: list[dict[str, str]] | None = None,
    ):
        super().__init__(message)
        self.status_code = status_code
        self.code = code
        self.message = message
        self.metadata = metadata
        self.details = details


def _iso(value: datetime | None) -> str | None:
    if value is None:
        return None
    if value.tzinfo is None:
        value = value.replace(tzinfo=UTC)
    return value.astimezone(UTC).isoformat().replace("+00:00", "Z")


def unavailable_metadata(settings: Settings) -> ResearchMetadata:
    now = utc_now()
    return ResearchMetadata(
        snapshot_id="unavailable",
        manifest_version=1,
        snapshot_created_at=now,
        as_of=now,
        generated_at=now,
        stale=True,
        freshness_state="unavailable",
        freshness_age_seconds=0,
        max_stale_seconds=settings.max_stale_seconds,
        source_state="unavailable",
        provenance=(),
        missing_sources=("snapshot",),
        row_counts={},
        schema_versions={},
    )


def envelope(
    metadata: ResearchMetadata,
    *,
    data: Any = None,
    error: dict[str, Any] | None = None,
) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "schemaVersion": SCHEMA_VERSION,
        "sourceState": metadata.source_state,
        "asOf": None if metadata.source_state == "unavailable" else _iso(metadata.as_of),
        "generatedAt": _iso(metadata.generated_at),
        "stale": metadata.stale,
        "freshness": {
            "state": metadata.freshness_state,
            "ageSeconds": metadata.freshness_age_seconds,
            "maxAgeSeconds": metadata.max_stale_seconds,
        },
        "provenance": list(metadata.provenance),
        "missingSources": list(metadata.missing_sources),
        "actionable": False,
        "safety": dict(SAFETY),
        "data": data,
    }
    if error is not None:
        payload["error"] = error
    return payload


def _normalize_bound(value: datetime | None, name: str) -> datetime | None:
    if value is None:
        return None
    if value.tzinfo is None:
        raise ApiError(422, "invalid_request", f"{name} must include a timezone")
    return value.astimezone(UTC)


def _validate_range(
    start: datetime | None, end: datetime | None
) -> tuple[datetime | None, datetime | None]:
    normalized_start = _normalize_bound(start, "start")
    normalized_end = _normalize_bound(end, "end")
    if normalized_start is not None and normalized_end is not None and normalized_start > normalized_end:
        raise ApiError(422, "invalid_request", "start must be earlier than or equal to end")
    return normalized_start, normalized_end


@contextmanager
def open_model(request: Request) -> Iterator[ResearchReadModel]:
    manager: SnapshotManager = request.app.state.snapshot_manager
    settings: Settings = request.app.state.settings
    try:
        with manager.connect() as (manifest, connection):
            yield ResearchReadModel(connection, manifest, settings)
    except SnapshotUnavailable as exc:
        raise ApiError(
            503,
            "snapshot_unavailable",
            "Research snapshot is unavailable",
            metadata=unavailable_metadata(settings),
        ) from exc
    except duckdb.Error as exc:
        raise ApiError(
            503,
            "snapshot_unavailable",
            "Research snapshot cannot be read",
            metadata=unavailable_metadata(settings),
        ) from exc


def require_dataset(metadata: ResearchMetadata, exc: DatasetUnavailable) -> ApiError:
    adjusted = metadata.with_missing(f"dataset:{exc.dataset}")
    return ApiError(
        503,
        "dataset_unavailable",
        "Required research dataset is unavailable",
        metadata=adjusted,
    )


def _best_effort_metadata(app: FastAPI) -> ResearchMetadata:
    settings: Settings = app.state.settings
    manager: SnapshotManager = app.state.snapshot_manager
    try:
        with manager.connect() as (manifest, connection):
            return ResearchReadModel(connection, manifest, settings).metadata()
    except (SnapshotUnavailable, DatasetUnavailable, duckdb.Error):
        return unavailable_metadata(settings)


def create_app(settings: Settings | None = None) -> FastAPI:
    resolved_settings = settings or Settings.from_env()
    application = FastAPI(
        title="Sam Trader Read-only Research API",
        version=__version__,
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
    )
    application.state.settings = resolved_settings
    application.state.snapshot_manager = SnapshotManager(resolved_settings)
    application.add_middleware(
        TrustedHostMiddleware,
        allowed_hosts=list(resolved_settings.allowed_hosts),
    )

    @application.middleware("http")
    async def read_only_and_security_headers(request: Request, call_next):
        if request.method not in {"GET", "HEAD"}:
            metadata = await asyncio.to_thread(_best_effort_metadata, request.app)
            response = JSONResponse(
                status_code=405,
                content=jsonable_encoder(
                    envelope(
                        metadata,
                        error={
                            "code": "method_not_allowed",
                            "message": "This service exposes read-only GET endpoints",
                        },
                    )
                ),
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

    @application.exception_handler(ApiError)
    async def api_error_handler(request: Request, exc: ApiError):
        metadata = exc.metadata or await asyncio.to_thread(_best_effort_metadata, request.app)
        error: dict[str, Any] = {"code": exc.code, "message": exc.message}
        if exc.details:
            error["details"] = exc.details
        return JSONResponse(
            status_code=exc.status_code,
            content=jsonable_encoder(envelope(metadata, error=error)),
        )

    @application.exception_handler(RequestValidationError)
    async def validation_error_handler(request: Request, exc: RequestValidationError):
        metadata = await asyncio.to_thread(_best_effort_metadata, request.app)
        details = []
        for item in exc.errors()[:12]:
            location = ".".join(str(part) for part in item.get("loc", ()) if part != "query")
            details.append(
                {
                    "field": location[:160],
                    "message": str(item.get("msg", "Invalid value"))[:240],
                    "type": str(item.get("type", "validation_error"))[:80],
                }
            )
        return JSONResponse(
            status_code=422,
            content=jsonable_encoder(
                envelope(
                    metadata,
                    error={
                        "code": "invalid_request",
                        "message": "Request validation failed",
                        "details": details,
                    },
                )
            ),
        )

    @application.get("/healthz", include_in_schema=False)
    def healthz(request: Request):
        manager: SnapshotManager = request.app.state.snapshot_manager
        try:
            manifest = manager.probe()
            ready = True
            snapshot_id: str | None = manifest.snapshot_id
        except SnapshotUnavailable:
            ready = False
            snapshot_id = None
        return {
            "status": "ok",
            "dataReady": ready,
            "snapshotId": snapshot_id,
            "schemaVersion": SCHEMA_VERSION,
            "actionable": False,
            "safety": dict(SAFETY),
        }

    @application.get("/api/research/status")
    def research_status(request: Request):
        with open_model(request) as model:
            metadata = model.metadata()
            try:
                metric_coverage = model.market_metric_coverage()
            except DatasetUnavailable:
                metric_coverage = {
                    "state": "unavailable",
                    "observedMetrics": [],
                    "missingMetrics": [
                        "last_price",
                        "price_change_pct_24h",
                        "quote_volume_24h",
                        "volatility_20d",
                        "funding_rate",
                        "open_interest",
                        "market_cap",
                    ],
                }
            observed_sources = {str(item.get("source") or "") for item in metadata.provenance}
            has_outcomes = int(metadata.row_counts.get("historical_outcomes", 0) or 0) > 0
            has_hkex = "hkex_public" in observed_sources
            has_sec = "sec_edgar_public" in observed_sources or int(metadata.row_counts.get("fundamentals", 0) or 0) > 0
            has_news_public = "news_public" in observed_sources
            implemented_now = [
                "BTC/USDT daily OHLCV",
                "ETH/USDT daily OHLCV",
                "US equities daily OHLCV & metrics (26 tickers)",
                "last price",
                "24h price change",
                "24h quote volume",
                "20d volatility / SMA20 / RSI14",
            ]
            if has_hkex:
                implemented_now.append("HKEX 8 tech equities daily OHLCV & announcements (HKD)")
            if has_sec:
                implemented_now.append("SEC EDGAR filings (8-K / Form 4 / 10-Q / 10-K) & XBRL fundamentals")
            if has_news_public:
                implemented_now.append("Zero-key public news archive (Yahoo / Fed / SEC / Crypto RSS)")
            if has_outcomes:
                implemented_now.append("Event Study historical outcomes (local audited)")
            not_yet: list[str] = []
            if not has_hkex:
                not_yet.append("Hong Kong equities")
            if not has_sec:
                not_yet.append("SEC EDGAR filings")
            if not has_news_public:
                not_yet.append("public news archive")
            if not has_outcomes:
                not_yet.append("historical event outcomes")
            not_yet.append("commercial real-time news feed (optional, awaiting API key)")
            return envelope(
                metadata,
                data={
                    "service": "ready",
                    "snapshotId": metadata.snapshot_id,
                    "manifestVersion": metadata.manifest_version,
                    "snapshotCreatedAt": _iso(metadata.snapshot_created_at),
                    "availableDatasets": list(model.available_tables),
                    "rowCounts": metadata.row_counts,
                    "schemaVersions": metadata.schema_versions,
                    "coverage": {
                        "state": "partial"
                        if metadata.source_state != "live" or metric_coverage["state"] != "complete"
                        else "complete",
                        "marketMetrics": metric_coverage,
                        "implementedNow": implemented_now,
                        "notYetImplemented": not_yet,
                    },
                },
            )

    @application.get("/api/research/instruments")
    def instruments(
        request: Request,
        asset_class: Annotated[
            str | None,
            Query(alias="assetClass", min_length=1, max_length=80, pattern=FILTER_PATTERN),
        ] = None,
        exchange: Annotated[
            str | None, Query(min_length=1, max_length=80, pattern=FILTER_PATTERN)
        ] = None,
        active: bool | None = None,
        search: Annotated[str | None, Query(min_length=1, max_length=80)] = None,
        limit: Annotated[int, Query(ge=1, le=200)] = 100,
        offset: Annotated[int, Query(ge=0, le=100_000)] = 0,
    ):
        with open_model(request) as model:
            metadata = model.metadata()
            try:
                data = model.instruments(
                    asset_class=asset_class,
                    exchange=exchange,
                    active=active,
                    search=search,
                    limit=limit,
                    offset=offset,
                )
            except DatasetUnavailable as exc:
                raise require_dataset(metadata, exc) from exc
            return envelope(metadata, data=data)

    @application.get("/api/research/instruments/{instrument_id}")
    def instrument_detail(
        request: Request,
        instrument_id: Annotated[
            str, ApiPath(min_length=1, max_length=128, pattern=IDENTIFIER_PATTERN)
        ],
    ):
        with open_model(request) as model:
            metadata = model.metadata()
            try:
                item = model.resolve_instrument(instrument_id)
            except DatasetUnavailable as exc:
                raise require_dataset(metadata, exc) from exc
            if item is None:
                raise ApiError(
                    404,
                    "instrument_not_found",
                    "Instrument was not found",
                    metadata=metadata,
                )
            return envelope(metadata, data=item)

    @application.get("/api/research/instruments/{instrument_id}/bars")
    def instrument_bars(
        request: Request,
        instrument_id: Annotated[
            str, ApiPath(min_length=1, max_length=128, pattern=IDENTIFIER_PATTERN)
        ],
        interval: Annotated[str, Query(pattern=INTERVAL_PATTERN)] = "1d",
        start: datetime | None = None,
        end: datetime | None = None,
        limit: Annotated[int, Query(ge=1, le=1_000)] = 200,
    ):
        start, end = _validate_range(start, end)
        with open_model(request) as model:
            metadata = model.metadata()
            try:
                instrument = model.resolve_instrument(instrument_id)
                if instrument is None:
                    raise ApiError(
                        404,
                        "instrument_not_found",
                        "Instrument was not found",
                        metadata=metadata,
                    )
                data = model.bars(
                    symbol=str(instrument["symbol"]),
                    interval=interval,
                    start=start,
                    end=end,
                    limit=limit,
                )
                data["instrumentId"] = instrument["instrumentId"]
            except DatasetUnavailable as exc:
                raise require_dataset(metadata, exc) from exc
            return envelope(metadata, data=data)

    @application.get("/api/research/instruments/{instrument_id}/metrics")
    def instrument_metrics(
        request: Request,
        instrument_id: Annotated[
            str, ApiPath(min_length=1, max_length=128, pattern=IDENTIFIER_PATTERN)
        ],
        metric_name: Annotated[
            str | None,
            Query(alias="metricName", min_length=1, max_length=80, pattern=FILTER_PATTERN),
        ] = None,
        start: datetime | None = None,
        end: datetime | None = None,
        limit: Annotated[int, Query(ge=1, le=500)] = 200,
    ):
        start, end = _validate_range(start, end)
        with open_model(request) as model:
            metadata = model.metadata()
            try:
                instrument = model.resolve_instrument(instrument_id)
                if instrument is None:
                    raise ApiError(
                        404,
                        "instrument_not_found",
                        "Instrument was not found",
                        metadata=metadata,
                    )
                data = model.metrics(
                    symbol=str(instrument["symbol"]),
                    metric_name=metric_name,
                    start=start,
                    end=end,
                    limit=limit,
                )
                data["instrumentId"] = instrument["instrumentId"]
            except DatasetUnavailable as exc:
                raise require_dataset(metadata, exc) from exc
            return envelope(metadata, data=data)

    @application.get("/api/research/instruments/{instrument_id}/fundamentals")
    def instrument_fundamentals(
        request: Request,
        instrument_id: Annotated[
            str, ApiPath(min_length=1, max_length=128, pattern=IDENTIFIER_PATTERN)
        ],
        metric_name: Annotated[
            str | None,
            Query(alias="metricName", min_length=1, max_length=80, pattern=FILTER_PATTERN),
        ] = None,
        fiscal_year: Annotated[int | None, Query(alias="fiscalYear", ge=1900, le=2200)] = None,
        limit: Annotated[int, Query(ge=1, le=500)] = 200,
    ):
        with open_model(request) as model:
            metadata = model.metadata()
            try:
                instrument = model.resolve_instrument(instrument_id)
                if instrument is None:
                    raise ApiError(
                        404,
                        "instrument_not_found",
                        "Instrument was not found",
                        metadata=metadata,
                    )
                data = model.fundamentals(
                    symbol=str(instrument["symbol"]),
                    metric_name=metric_name,
                    fiscal_year=fiscal_year,
                    limit=limit,
                )
                data["instrumentId"] = instrument["instrumentId"]
            except DatasetUnavailable as exc:
                raise require_dataset(metadata, exc) from exc
            return envelope(metadata, data=data)

    @application.get("/api/research/fundamentals")
    def fundamentals_list(
        request: Request,
        symbol: Annotated[
            str | None, Query(min_length=1, max_length=128, pattern=IDENTIFIER_PATTERN)
        ] = None,
        metric: Annotated[
            str | None, Query(min_length=1, max_length=80, pattern=FILTER_PATTERN)
        ] = None,
        metric_name: Annotated[
            str | None,
            Query(alias="metricName", min_length=1, max_length=80, pattern=FILTER_PATTERN),
        ] = None,
        fiscal_year: Annotated[int | None, Query(alias="fiscalYear", ge=1900, le=2200)] = None,
        limit: Annotated[int, Query(ge=1, le=500)] = 100,
        offset: Annotated[int, Query(ge=0, le=100_000)] = 0,
    ):
        with open_model(request) as model:
            metadata = model.metadata()
            try:
                resolved_symbol: str | None = None
                if symbol is not None:
                    inst = model.resolve_instrument(symbol)
                    resolved_symbol = str(inst["symbol"]) if inst is not None else symbol
                effective_metric = metric if metric is not None else metric_name
                data = model.fundamentals_list(
                    symbol=resolved_symbol,
                    metric_name=effective_metric,
                    fiscal_year=fiscal_year,
                    limit=limit,
                    offset=offset,
                )
            except DatasetUnavailable as exc:
                raise require_dataset(metadata, exc) from exc
            return envelope(metadata, data=data)

    @application.get("/api/research/news-events")
    def news_events(
        request: Request,
        instrument: Annotated[
            str | None, Query(min_length=1, max_length=128, pattern=IDENTIFIER_PATTERN)
        ] = None,
        event_type: Annotated[
            str | None,
            Query(alias="eventType", min_length=1, max_length=80, pattern=FILTER_PATTERN),
        ] = None,
        sentiment: Annotated[
            str | None, Query(min_length=1, max_length=40, pattern=FILTER_PATTERN)
        ] = None,
        published_after: Annotated[
            datetime | None, Query(alias="publishedAfter")
        ] = None,
        published_before: Annotated[
            datetime | None, Query(alias="publishedBefore")
        ] = None,
        limit: Annotated[int, Query(ge=1, le=200)] = 50,
        offset: Annotated[int, Query(ge=0, le=100_000)] = 0,
    ):
        published_after, published_before = _validate_range(published_after, published_before)
        with open_model(request) as model:
            metadata = model.metadata()
            try:
                symbol: str | None = None
                if instrument is not None:
                    resolved = model.resolve_instrument(instrument)
                    if resolved is None:
                        raise ApiError(
                            404,
                            "instrument_not_found",
                            "Instrument was not found",
                            metadata=metadata,
                        )
                    symbol = str(resolved["symbol"])
                data = model.news_events(
                    symbol=symbol,
                    event_type=event_type,
                    sentiment=sentiment,
                    published_after=published_after,
                    published_before=published_before,
                    limit=limit,
                    offset=offset,
                )
            except DatasetUnavailable as exc:
                raise require_dataset(metadata, exc) from exc
            return envelope(metadata, data=data)

    @application.get("/api/research/news-events/{event_id}")
    def news_event_detail(
        request: Request,
        event_id: Annotated[
            str, ApiPath(min_length=1, max_length=128, pattern=IDENTIFIER_PATTERN)
        ],
    ):
        with open_model(request) as model:
            metadata = model.metadata()
            try:
                item = model.news_event(event_id)
            except DatasetUnavailable as exc:
                raise require_dataset(metadata, exc) from exc
            if item is None:
                raise ApiError(
                    404,
                    "event_not_found",
                    "News event was not found",
                    metadata=metadata,
                )
            return envelope(metadata, data=item)

    @application.get("/api/research/historical-cases")
    def historical_cases(
        request: Request,
        instrument: Annotated[
            str | None, Query(min_length=1, max_length=128, pattern=IDENTIFIER_PATTERN)
        ] = None,
        event_type: Annotated[
            str | None,
            Query(alias="eventType", min_length=1, max_length=80, pattern=FILTER_PATTERN),
        ] = None,
        horizon_days: Annotated[
            int | None, Query(alias="horizonDays", ge=1, le=3_650)
        ] = None,
        limit: Annotated[int, Query(ge=1, le=200)] = 50,
        offset: Annotated[int, Query(ge=0, le=100_000)] = 0,
    ):
        with open_model(request) as model:
            metadata = model.metadata()
            try:
                symbol: str | None = None
                if instrument is not None:
                    resolved = model.resolve_instrument(instrument)
                    if resolved is None:
                        raise ApiError(
                            404,
                            "instrument_not_found",
                            "Instrument was not found",
                            metadata=metadata,
                        )
                    symbol = str(resolved["symbol"])
                data = model.historical_cases(
                    symbol=symbol,
                    event_type=event_type,
                    horizon_days=horizon_days,
                    limit=limit,
                    offset=offset,
                )
            except DatasetUnavailable as exc:
                raise require_dataset(metadata, exc) from exc
            return envelope(metadata, data=data)

    @application.get("/api/research/provenance")
    def provenance(
        request: Request,
        source: Annotated[
            str | None, Query(min_length=1, max_length=80, pattern=FILTER_PATTERN)
        ] = None,
        dataset: Annotated[
            str | None, Query(min_length=1, max_length=80, pattern=FILTER_PATTERN)
        ] = None,
        limit: Annotated[int, Query(ge=1, le=200)] = 100,
        offset: Annotated[int, Query(ge=0, le=100_000)] = 0,
    ):
        with open_model(request) as model:
            metadata = model.metadata()
            items = [
                item
                for item in metadata.provenance
                if (source is None or str(item.get("source", "")).lower() == source.lower())
                and (dataset is None or str(item.get("dataset", "")).lower() == dataset.lower())
            ]
            total = len(items)
            items = items[offset : offset + limit]
            return envelope(
                metadata,
                data={
                    "snapshot": {
                        "snapshotId": metadata.snapshot_id,
                        "manifestVersion": metadata.manifest_version,
                        "createdAt": _iso(metadata.snapshot_created_at),
                        "rowCounts": metadata.row_counts,
                        "schemaVersions": metadata.schema_versions,
                    },
                    "items": items,
                    "page": {
                        "limit": limit,
                        "offset": offset,
                        "returned": len(items),
                        "total": total,
                    },
                },
            )

    return application


app = create_app()
