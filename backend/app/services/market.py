from datetime import datetime, timezone
from app.core.config import settings
from app.providers.twelve_data import TwelveDataProvider

provider = TwelveDataProvider()

INTERVAL_MAP = {
    "1m": "1min", "5m": "5min", "15m": "15min", "30m": "30min",
    "1h": "1h", "4h": "4h", "1D": "1day",
}

def provider_symbol(symbol: str, asset_class: str) -> str:
    symbol = symbol.upper().strip()
    if asset_class == "crypto" and "/" not in symbol:
        return f"{symbol}/USD"
    return symbol

def quote_status(timestamp: datetime) -> str:
    age = (datetime.now(timezone.utc) - timestamp).total_seconds()
    return "stale" if age > settings.market_data_max_age_seconds else "live"

async def get_quote(symbol: str, asset_class: str):
    resolved = provider_symbol(symbol, asset_class)
    data = await provider.quote(resolved)
    return {
        "symbol": symbol.upper(),
        "asset_class": asset_class,
        **data,
        "data_status": quote_status(data["timestamp"]),
        "provider": provider.name,
    }

async def get_candles(symbol: str, asset_class: str, interval: str, outputsize: int):
    resolved = provider_symbol(symbol, asset_class)
    candles = await provider.candles(resolved, INTERVAL_MAP[interval], outputsize)
    # Historical candle series is provider-sourced. Do not label the series as live streaming.
    latest = candles[-1]["datetime"]
    status = quote_status(latest)
    return {
        "symbol": symbol.upper(),
        "asset_class": asset_class,
        "interval": interval,
        "candles": candles,
        "data_status": status,
        "provider": provider.name,
    }
