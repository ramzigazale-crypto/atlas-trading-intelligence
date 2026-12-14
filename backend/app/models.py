from datetime import datetime
from typing import Literal
from pydantic import BaseModel

AssetClass = Literal["stock", "crypto"]
DataStatus = Literal["live", "delayed", "stale", "unavailable"]

class HealthResponse(BaseModel):
    status: str
    provider_configured: bool
    environment: str

class ConfigResponse(BaseModel):
    provider_configured: bool
    symbols: dict[str, list[str]]
    timeframes: list[str]
    note: str

class WatchlistItem(BaseModel):
    symbol: str
    asset_class: AssetClass
    display_name: str

class QuoteResponse(BaseModel):
    symbol: str
    asset_class: AssetClass
    price: float
    currency: str | None = None
    timestamp: datetime
    data_status: DataStatus
    provider: str

class Candle(BaseModel):
    datetime: datetime
    open: float
    high: float
    low: float
    close: float
    volume: float | None = None

class CandleResponse(BaseModel):
    symbol: str
    asset_class: AssetClass
    interval: str
    candles: list[Candle]
    data_status: DataStatus
    provider: str

class IndicatorSet(BaseModel):
    ema_20: float | None = None
    ema_50: float | None = None
    ema_200: float | None = None
    rsi_14: float | None = None
    macd: float | None = None
    macd_signal: float | None = None
    atr_14: float | None = None

class SignalDecision(BaseModel):
    decision: Literal["WAIT", "BUY", "SELL"]
    confidence: float | None = None
    reason_code: str
    explanation: str
    entry_zone: list[float] | None = None
    stop_loss: float | None = None
    take_profits: list[float] | None = None

class AnalysisResponse(BaseModel):
    symbol: str
    asset_class: AssetClass
    interval: str
    candle_count: int
    data_status: DataStatus
    indicators: IndicatorSet
    signal: SignalDecision
    disclaimer: str
