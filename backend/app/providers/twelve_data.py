from datetime import datetime, timezone
import httpx
from app.core.config import settings

class ProviderNotConfigured(Exception):
    pass

class MarketProviderError(Exception):
    pass

class TwelveDataProvider:
    name = "twelve_data"

    def _require_key(self):
        if not settings.twelve_data_api_key:
            raise ProviderNotConfigured("Twelve Data API key is not configured.")

    async def _get(self, endpoint: str, params: dict):
        self._require_key()
        params = {**params, "apikey": settings.twelve_data_api_key}
        url = f"{settings.twelve_data_base_url.rstrip('/')}/{endpoint.lstrip('/')}"
        async with httpx.AsyncClient(timeout=15.0) as client:
            response = await client.get(url, params=params)
        if response.status_code == 429:
            raise MarketProviderError("Market-data provider rate limit reached.")
        response.raise_for_status()
        payload = response.json()
        if payload.get("status") == "error" or payload.get("code"):
            raise MarketProviderError(payload.get("message", "Market-data provider returned an error."))
        return payload

    async def quote(self, symbol: str):
        payload = await self._get("quote", {"symbol": symbol})
        try:
            price = float(payload["close"])
            timestamp = datetime.fromtimestamp(int(payload["timestamp"]), tz=timezone.utc)
        except (KeyError, TypeError, ValueError):
            raise MarketProviderError("Provider quote response was missing a valid price or timestamp.")
        return {
            "price": price,
            "timestamp": timestamp,
            "currency": payload.get("currency"),
        }

    async def candles(self, symbol: str, interval: str, outputsize: int):
        payload = await self._get("time_series", {
            "symbol": symbol,
            "interval": interval,
            "outputsize": outputsize,
            "order": "ASC",
        })
        values = payload.get("values")
        if not isinstance(values, list):
            raise MarketProviderError("Provider returned no candle series.")
        result = []
        for row in values:
            try:
                dt = datetime.strptime(row["datetime"], "%Y-%m-%d %H:%M:%S").replace(tzinfo=timezone.utc)
                result.append({
                    "datetime": dt,
                    "open": float(row["open"]),
                    "high": float(row["high"]),
                    "low": float(row["low"]),
                    "close": float(row["close"]),
                    "volume": float(row["volume"]) if row.get("volume") not in (None, "") else None,
                })
            except (KeyError, TypeError, ValueError):
                continue
        if not result:
            raise MarketProviderError("Provider returned no parseable candles.")
        return result
