from fastapi import FastAPI, HTTPException, Query
from fastapi.middleware.cors import CORSMiddleware
from app.core.config import settings
from app.models import (
    HealthResponse, ConfigResponse, QuoteResponse, CandleResponse,
    AnalysisResponse, SignalDecision
)
from app.providers.twelve_data import ProviderNotConfigured, MarketProviderError
from app.services.market import get_quote, get_candles
from app.services.indicators import calculate_indicators

app = FastAPI(
    title="ATLAS Trading Intelligence API",
    version="0.1.0",
    description="Market research API. No order execution. No fabricated market data."
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=[settings.frontend_origin],
    allow_credentials=False,
    allow_methods=["GET"],
    allow_headers=["*"],
)

CRYPTO = ["BTC", "ETH", "SOL", "XRP"]
STOCKS = ["AAPL", "NVDA", "TSLA", "MSFT", "AMZN", "META", "QQQ", "GOOGL"]
TIMEFRAMES = ["1m", "5m", "15m", "30m", "1h", "4h", "1D"]
DISPLAY = {
    "BTC":"Bitcoin", "ETH":"Ethereum", "SOL":"Solana", "XRP":"XRP",
    "AAPL":"Apple", "NVDA":"NVIDIA", "TSLA":"Tesla", "MSFT":"Microsoft",
    "AMZN":"Amazon", "META":"Meta", "QQQ":"Invesco QQQ", "GOOGL":"Alphabet",
}

@app.exception_handler(ProviderNotConfigured)
async def provider_not_configured_handler(request, exc):
    return __import__("fastapi").responses.JSONResponse(
        status_code=503,
        content={"error":"DATA_PROVIDER_NOT_CONFIGURED","message":str(exc)}
    )

@app.exception_handler(MarketProviderError)
async def provider_error_handler(request, exc):
    return __import__("fastapi").responses.JSONResponse(
        status_code=502,
        content={"error":"MARKET_DATA_PROVIDER_ERROR","message":str(exc)}
    )

@app.get("/api/v1/health", response_model=HealthResponse)
async def health():
    return {
        "status":"ok",
        "provider_configured":bool(settings.twelve_data_api_key),
        "environment":settings.app_env,
    }

@app.get("/api/v1/config", response_model=ConfigResponse)
async def config():
    return {
        "provider_configured":bool(settings.twelve_data_api_key),
        "symbols":{"crypto":CRYPTO,"stocks":STOCKS},
        "timeframes":TIMEFRAMES,
        "note":"Market data requires a configured provider key. No placeholder data is returned.",
    }

@app.get("/api/v1/watchlist")
async def watchlist():
    return [
        {"symbol":s,"asset_class":"crypto","display_name":DISPLAY[s]} for s in CRYPTO
    ] + [
        {"symbol":s,"asset_class":"stock","display_name":DISPLAY[s]} for s in STOCKS
    ]

def validate_asset(symbol: str, asset_class: str):
    if asset_class not in ("stock", "crypto"):
        raise HTTPException(422, "asset_class must be stock or crypto")
    allowed = CRYPTO if asset_class == "crypto" else STOCKS
    if symbol.upper() not in allowed:
        raise HTTPException(422, "Symbol is not in the configured initial universe.")

@app.get("/api/v1/quote", response_model=QuoteResponse)
async def quote(symbol: str, asset_class: str = Query(...)):
    validate_asset(symbol, asset_class)
    try:
        return await get_quote(symbol, asset_class)
    except ProviderNotConfigured:
        raise
    except MarketProviderError:
        raise

@app.get("/api/v1/candles", response_model=CandleResponse)
async def candles(
    symbol: str,
    asset_class: str = Query(...),
    interval: str = Query("15m"),
    outputsize: int = Query(250, ge=50, le=500),
):
    validate_asset(symbol, asset_class)
    if interval not in TIMEFRAMES:
        raise HTTPException(422, f"Unsupported interval. Choose from: {', '.join(TIMEFRAMES)}")
    return await get_candles(symbol, asset_class, interval, outputsize)

@app.get("/api/v1/analysis", response_model=AnalysisResponse)
async def analysis(
    symbol: str,
    asset_class: str = Query(...),
    interval: str = Query("15m"),
    outputsize: int = Query(250, ge=50, le=500),
):
    validate_asset(symbol, asset_class)
    if interval not in TIMEFRAMES:
        raise HTTPException(422, f"Unsupported interval. Choose from: {', '.join(TIMEFRAMES)}")
    series = await get_candles(symbol, asset_class, interval, outputsize)
    indicators = calculate_indicators(series["candles"])
    return {
        "symbol":symbol.upper(),
        "asset_class":asset_class,
        "interval":interval,
        "candle_count":len(series["candles"]),
        "data_status":series["data_status"],
        "indicators":indicators,
        "signal":SignalDecision(
            decision="WAIT",
            confidence=None,
            reason_code="STRATEGY_NOT_VALIDATED",
            explanation="The data and indicators are available, but no validated signal strategy is enabled yet.",
        ),
        "disclaimer":"Research only; not financial advice. No automated execution."
    }
