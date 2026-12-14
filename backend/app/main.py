import hmac
import time
from collections import defaultdict, deque
from contextlib import asynccontextmanager
from datetime import datetime, timezone

from fastapi import Depends, FastAPI, Header, HTTPException, Query, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from app.core.config import settings
from app.core.quota import QuotaExhaustedError
from app.core.universe import CRYPTO, DISPLAY, STOCKS
from app.models import (
    AnalysisResponse,
    AssetAnalysisResponse,
    CandleResponse,
    ConfigResponse,
    HealthResponse,
    HistoryPatternsResponse,
    NewsResponse,
    OpportunitiesResponse,
    OverviewResponse,
    PerformanceResponse,
    QuotaSnapshot,
    QuoteResponse,
    SeedResponse,
    WatchlistItem,
)
from app.providers.twelve_data import MarketProviderError, ProviderNotConfigured
from app.services import market as market_module


@asynccontextmanager
async def lifespan(_app: FastAPI):
    yield
    await market_module.service.aclose()


app = FastAPI(
    title="ATLAS Trading Intelligence API",
    version="0.5.0",
    description="Market research API. No order execution. No fabricated market data.",
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origins,
    allow_credentials=False,
    allow_methods=["GET"],
    allow_headers=["*"],
)

TIMEFRAMES = ["1m", "5m", "15m", "30m", "1h", "4h", "1D"]
# Visible chart timeframes (Phase 2); 1m/5m/30m remain internal engine
# timeframes but are still accepted by the analysis endpoint.
VISIBLE_TIMEFRAMES = ["15m", "1h", "4h", "1D"]


def get_service():
    """Indirection so tests can swap in a fake-provider service."""
    return market_module.service


# ---------------------------------------------------------------------------
# Per-IP rate limiting (sliding window, in-process)
# ---------------------------------------------------------------------------

class RateLimiter:
    def __init__(self, clock=time.time):
        self._clock = clock
        self._hits: dict[str, deque] = defaultdict(deque)

    def check(self, key: str, limit: int) -> float | None:
        """Record a hit; return retry-after seconds if over limit."""
        now = self._clock()
        window = self._hits[key]
        while window and now - window[0] >= 60.0:
            window.popleft()
        if len(window) >= limit:
            return max(1.0, 60.0 - (now - window[0]))
        window.append(now)
        return None

    def reset(self) -> None:
        self._hits.clear()


rate_limiter = RateLimiter()


@app.middleware("http")
async def rate_limit_middleware(request: Request, call_next):
    if request.method == "OPTIONS":
        return await call_next(request)
    client_ip = request.client.host if request.client else "unknown"
    is_health = request.url.path == "/api/v1/health"
    limit = settings.rate_limit_health_per_minute if is_health else settings.rate_limit_per_minute
    retry_after = rate_limiter.check(f"{client_ip}:{'health' if is_health else 'api'}", limit)
    if retry_after is not None:
        return JSONResponse(
            status_code=429,
            content={"error": "RATE_LIMITED",
                     "message": "Too many requests; slow down and retry shortly."},
            headers={"Retry-After": str(int(retry_after) + 1)},
        )
    return await call_next(request)


# ---------------------------------------------------------------------------
# Optional shared-secret guard for data endpoints
# ---------------------------------------------------------------------------

async def require_shared_secret(x_atlas_key: str | None = Header(default=None)):
    secret = settings.atlas_api_shared_secret
    if secret and not (x_atlas_key and hmac.compare_digest(x_atlas_key, secret)):
        raise HTTPException(401, "Missing or invalid X-ATLAS-Key header.")


# ---------------------------------------------------------------------------
# Error handlers: typed provider/quota errors, never bare 500s
# ---------------------------------------------------------------------------

@app.exception_handler(ProviderNotConfigured)
async def provider_not_configured_handler(request: Request, exc: ProviderNotConfigured):
    return JSONResponse(
        status_code=503,
        content={"error": "DATA_PROVIDER_NOT_CONFIGURED", "message": str(exc)},
    )


@app.exception_handler(QuotaExhaustedError)
async def quota_exhausted_handler(request: Request, exc: QuotaExhaustedError):
    return JSONResponse(
        status_code=429,
        content={
            "error": exc.code,
            "message": str(exc),
            "scope": exc.scope,
            "reset_at": exc.reset_at.isoformat(),
            "quota": _quota_json(),
        },
        headers={"Retry-After": str(int(exc.retry_after) + 1)},
    )


@app.exception_handler(MarketProviderError)
async def provider_error_handler(request: Request, exc: MarketProviderError):
    headers = {}
    if exc.retry_after is not None:
        headers["Retry-After"] = str(int(exc.retry_after) + 1)
    return JSONResponse(
        status_code=exc.http_status,
        content={"error": exc.code, "message": str(exc)},
        headers=headers,
    )


def _quota_json() -> dict:
    snap = get_service().quota.snapshot()
    return {
        **snap,
        "reset_at": snap["reset_at"].isoformat() if snap["reset_at"] else None,
        "last_successful_update": (
            snap["last_successful_update"].isoformat()
            if snap["last_successful_update"] else None
        ),
    }


# ---------------------------------------------------------------------------
# Routes
# ---------------------------------------------------------------------------

@app.get("/api/v1/health", response_model=HealthResponse)
async def health():
    return {
        "status": "ok",
        "provider_configured": bool(settings.twelve_data_api_key),
        "environment": settings.app_env,
    }


@app.get("/api/v1/config", response_model=ConfigResponse)
async def config():
    return {
        "provider_configured": bool(settings.twelve_data_api_key),
        "symbols": {"crypto": CRYPTO, "stocks": STOCKS},
        "timeframes": TIMEFRAMES,
        "note": "Market data requires a configured provider key. No placeholder data is returned.",
    }


@app.get("/api/v1/watchlist", response_model=list[WatchlistItem])
async def watchlist():
    service = get_service()
    items = []
    for symbols, asset_class in ((CRYPTO, "crypto"), (STOCKS, "stock")):
        for symbol in symbols:
            cached = service.cached_price(symbol, asset_class)
            items.append({
                "symbol": symbol,
                "asset_class": asset_class,
                "display_name": DISPLAY[symbol],
                "cached_price": cached["price"] if cached else None,
                "cached_price_at": (
                    datetime.fromtimestamp(cached["stored_at"], tz=timezone.utc)
                    if cached else None
                ),
                "cached_price_age_seconds": cached["age_seconds"] if cached else None,
                "cached_price_source": cached["source"] if cached else None,
            })
    return items


@app.get("/api/v1/quota", response_model=QuotaSnapshot,
         dependencies=[Depends(require_shared_secret)])
async def quota():
    return get_service().quota.snapshot()


def validate_asset(symbol: str, asset_class: str):
    if asset_class not in ("stock", "crypto"):
        raise HTTPException(422, "asset_class must be stock or crypto")
    allowed = CRYPTO if asset_class == "crypto" else STOCKS
    if symbol.upper() not in allowed:
        raise HTTPException(422, "Symbol is not in the configured initial universe.")


def validate_interval(interval: str):
    if interval not in TIMEFRAMES:
        raise HTTPException(422, f"Unsupported interval. Choose from: {', '.join(TIMEFRAMES)}")


@app.get("/api/v1/quote", response_model=QuoteResponse,
         dependencies=[Depends(require_shared_secret)])
async def quote(symbol: str, asset_class: str = Query(...)):
    validate_asset(symbol, asset_class)
    return await get_service().get_quote(symbol, asset_class)


@app.get("/api/v1/candles", response_model=CandleResponse,
         dependencies=[Depends(require_shared_secret)])
async def candles(
    symbol: str,
    asset_class: str = Query(...),
    interval: str = Query("15m"),
    outputsize: int = Query(250, ge=50, le=500),
):
    validate_asset(symbol, asset_class)
    validate_interval(interval)
    return await get_service().get_candles(symbol, asset_class, interval, outputsize)


@app.get("/api/v1/analysis", response_model=AnalysisResponse,
         dependencies=[Depends(require_shared_secret)])
async def analysis(
    symbol: str,
    asset_class: str = Query(...),
    interval: str = Query("15m"),
    outputsize: int = Query(250, ge=50, le=500),
):
    validate_asset(symbol, asset_class)
    validate_interval(interval)
    # Legacy endpoint: lite depth (visible source + 4h + 1D, max 3 cold
    # credits, usually cache-served) to bound its cost.
    return await get_service().get_asset_analysis(
        symbol, asset_class, interval, outputsize, depth="lite")


@app.get("/api/v1/assets/{symbol}/analysis", response_model=AssetAnalysisResponse,
         dependencies=[Depends(require_shared_secret)])
async def asset_analysis(
    symbol: str,
    asset_class: str = Query(...),
    interval: str = Query("15m"),
    outputsize: int = Query(250, ge=50, le=500),
    depth: str = Query("full", pattern="^(full|lite)$"),
):
    """Combined endpoint: visible candles + indicator series +
    multi-timeframe synthesis + structure detections + Decision Center
    report + freshness + quota.

    depth=full (default): cold = 4 provider credits (1m/15m/4h/1D
    fetched, 5m/30m/1h derived), 0 within cache TTLs.
    depth=lite: visible source + 4h + 1D (max 3 cold), other
    timeframes only when cached/derivable, missing ones listed.
    analysis_meta reports the exact credit spend of each response."""
    validate_asset(symbol, asset_class)
    validate_interval(interval)
    return await get_service().get_asset_analysis(
        symbol, asset_class, interval, outputsize, depth=depth)


@app.get("/api/v1/opportunities", response_model=OpportunitiesResponse,
         dependencies=[Depends(require_shared_secret)])
async def opportunities(refresh: bool = Query(False)):
    """Ranked scanner results over the 12-asset universe.

    Default is cache-only: 0 provider credits, statuses derived from
    cached 15m/4h/1D analysis (30m/1h derived locally). refresh=true
    runs the budgeted background-priority rotation over stale/missing
    core timeframes, bounded by the scanner per-run cap (default 12
    credits) and daily scanner budget (default 240/day); when budget
    or quota is exhausted the last scan is served with its age and an
    explicit deferred reason. CONFIRMED SETUP requires the Phase 1
    decision to be BUY/SELL with all WAIT gates passed and reviewer
    approval; evidence score is not a probability."""
    return await get_service().get_opportunities(refresh=refresh)


@app.get("/api/v1/overview", response_model=OverviewResponse,
         dependencies=[Depends(require_shared_secret)])
async def overview(refresh: bool = Query(False)):
    """Dashboard payload in one request: market overview (derived
    breadth proxies, QQQ index proxy, volatility regime), AI market
    outlook, top opportunities, watchlist cards, honest Phase 3 news
    placeholder, scanner budget + quota + credit meta.

    Cache-first: 0 credits by default. refresh=true first runs the
    same budgeted scanner rotation as /opportunities. Insufficient
    cached data returns an explicit insufficient-data state with what
    is missing and how to warm the cache — never fabricated values."""
    return await get_service().get_overview(refresh=refresh)


@app.get("/api/v1/assets/{symbol}/history-patterns",
         response_model=HistoryPatternsResponse,
         dependencies=[Depends(require_shared_secret)])
async def history_patterns(
    symbol: str,
    asset_class: str = Query(...),
    window: int = Query(60),
    seed: bool = Query(False),
    seed_4h: bool = Query(False),
    force: bool = Query(False),
):
    """Historical analogs from stored candles (daily, plus 4h when
    stored): similarity-scored non-overlapping windows, forward
    5/10/20-candle observed outcomes with sample sizes, important
    differences, prior-year seasonal comparison. Store-only = 0
    credits. seed=true first runs the budgeted seeding pull for this
    asset (1 credit daily, +1 for 4h with seed_4h=true; background
    priority, run/daily seed budgets, idempotent within 7 days
    unless force=true). Insufficient history is an explicit state."""
    validate_asset(symbol, asset_class)
    if window not in (20, 60):
        raise HTTPException(422, "window must be 20 or 60")
    return await get_service().get_history_patterns(
        symbol, asset_class, window=window, seed=seed,
        seed_4h=seed_4h, force=force)


@app.get("/api/v1/history/seed", response_model=SeedResponse,
         dependencies=[Depends(require_shared_secret)])
async def history_seed(
    intervals: str = Query("1D", pattern="^(1D|4h|1D,4h)$"),
    force: bool = Query(False),
):
    """Explicit budgeted seeding of stored history for the whole
    universe: one outputsize=5000 pull per asset/interval = 1 credit
    each (12 daily; 24 with 4h), background priority, per-run/daily
    seed budgets + minute reserve, idempotent within 7 days. Never
    runs automatically. Deferred targets/reasons are explicit; call
    again in a later minute to continue a deferred rotation."""
    return await get_service().seed_history(
        intervals.split(","), force=force)


@app.get("/api/v1/performance", response_model=PerformanceResponse,
         dependencies=[Depends(require_shared_secret)])
async def performance():
    """Simulated decision-tracker performance: every recorded
    analysis/scanner decision scored from stored candles only
    (0 credits) — counts, directional accuracy (defined in payload),
    BUY/SELL/asset/timeframe/setup breakdowns, MFE/MAE, TP/SL rates,
    planned vs realized R after the stated cost assumption, sample
    sizes + insufficient-sample warnings. Actual trades: none
    recorded, reported separately. No profitability claims."""
    return get_service().get_performance()


@app.get("/api/v1/news", response_model=NewsResponse,
         dependencies=[Depends(require_shared_secret)])
async def news(refresh: bool = Query(False)):
    """Free public RSS news (official feeds by default, NEWS_FEEDS to
    override): title/source/time/url, affected assets + macro tags,
    confirmed/speculation/unverified classification, relevance,
    high-impact flags; per-feed cache (45 min) with stale/unavailable
    states — never fabricated. Calendar events are honestly
    unavailable unless manually configured. 0 provider credits;
    refresh=true refetches feeds past the cache TTL."""
    return await get_service().get_news(refresh=refresh)
