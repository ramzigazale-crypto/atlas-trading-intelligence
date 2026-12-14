"""Twelve Data provider adapter.

Phase 0 fixes vs the original:
- Requests `timezone=UTC` explicitly (provider default is exchange-local,
  which silently corrupted every stock candle timestamp).
- Parses date-only daily strings (`YYYY-MM-DD`) so 1D works.
- Pooled httpx.AsyncClient instead of one client per request.
- Typed errors (rate limit w/ retry-after, auth, bad symbol, timeout,
  network, invalid response) so nothing escapes as a bare 500.
- Response validation: dedupe (keep last), sort ascending, gap detection,
  skipped-row counting, in-progress candle completeness flag.
"""

from __future__ import annotations

import math
from datetime import datetime, timedelta, timezone

import httpx

from app.core.config import settings

# Provider interval string -> seconds. Used for gap/completeness checks.
INTERVAL_SECONDS = {
    "1min": 60,
    "5min": 300,
    "15min": 900,
    "30min": 1800,
    "1h": 3600,
    "4h": 14400,
    "1day": 86400,
}


class ProviderNotConfigured(Exception):
    """No API key configured on the server."""


class MarketProviderError(Exception):
    """Base class for provider failures. `code` is API-facing."""

    code = "MARKET_DATA_PROVIDER_ERROR"
    http_status = 502

    def __init__(self, message: str, *, retry_after: float | None = None):
        super().__init__(message)
        self.retry_after = retry_after


class ProviderRateLimitError(MarketProviderError):
    code = "PROVIDER_RATE_LIMITED"
    http_status = 429


class ProviderAuthError(MarketProviderError):
    code = "PROVIDER_AUTH_ERROR"
    http_status = 502


class ProviderBadSymbolError(MarketProviderError):
    code = "PROVIDER_BAD_SYMBOL"
    http_status = 422


class ProviderTimeoutError(MarketProviderError):
    code = "PROVIDER_TIMEOUT"
    http_status = 504


class ProviderNetworkError(MarketProviderError):
    code = "PROVIDER_UNREACHABLE"
    http_status = 502


class ProviderInvalidResponseError(MarketProviderError):
    code = "PROVIDER_INVALID_RESPONSE"
    http_status = 502


def _parse_retry_after(response: httpx.Response) -> float | None:
    header = response.headers.get("Retry-After")
    if header:
        try:
            return max(0.0, float(header))
        except ValueError:
            pass
    return None


def parse_candle_datetime(raw: str) -> datetime:
    """Parse a Twelve Data datetime string as UTC.

    Intraday: 'YYYY-MM-DD HH:MM:SS'. Daily: 'YYYY-MM-DD' (midnight UTC).
    We always request timezone=UTC, so naive strings are UTC by contract.
    """
    raw = raw.strip()
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y-%m-%d"):
        try:
            return datetime.strptime(raw, fmt).replace(tzinfo=timezone.utc)
        except ValueError:
            continue
    raise ValueError(f"Unparseable provider datetime: {raw!r}")


class TwelveDataProvider:
    name = "twelve_data"

    def __init__(
        self,
        api_key: str | None = None,
        base_url: str | None = None,
        transport: httpx.AsyncBaseTransport | None = None,
        timeout: float = 15.0,
        clock=None,
    ):
        # api_key=None means "read from settings at call time" so env
        # changes are honoured; pass "" explicitly to force unconfigured.
        self._api_key = api_key
        self._base_url = base_url
        self._transport = transport
        self._timeout = timeout
        self._clock = clock or (lambda: datetime.now(timezone.utc))
        self._client: httpx.AsyncClient | None = None

    @property
    def api_key(self) -> str:
        return settings.twelve_data_api_key if self._api_key is None else self._api_key

    @property
    def base_url(self) -> str:
        return (self._base_url or settings.twelve_data_base_url).rstrip("/")

    @property
    def configured(self) -> bool:
        return bool(self.api_key)

    def _get_client(self) -> httpx.AsyncClient:
        if self._client is None or self._client.is_closed:
            self._client = httpx.AsyncClient(
                timeout=self._timeout,
                transport=self._transport,
                limits=httpx.Limits(max_connections=10, max_keepalive_connections=5),
            )
        return self._client

    async def aclose(self) -> None:
        if self._client is not None and not self._client.is_closed:
            await self._client.aclose()
        self._client = None

    def _require_key(self) -> None:
        if not self.api_key:
            raise ProviderNotConfigured("Twelve Data API key is not configured.")

    async def _get(self, endpoint: str, params: dict) -> dict:
        self._require_key()
        params = {**params, "apikey": self.api_key, "timezone": "UTC"}
        url = f"{self.base_url}/{endpoint.lstrip('/')}"
        try:
            response = await self._get_client().get(url, params=params)
        except httpx.TimeoutException as exc:
            raise ProviderTimeoutError("Market-data provider timed out.") from exc
        except httpx.HTTPError as exc:
            raise ProviderNetworkError("Market-data provider could not be reached.") from exc

        try:
            payload = response.json()
        except ValueError:
            payload = None
        if not isinstance(payload, dict):
            if response.status_code == 429:
                raise ProviderRateLimitError(
                    "Market-data provider rate limit reached.",
                    retry_after=_parse_retry_after(response),
                )
            raise ProviderInvalidResponseError("Provider returned a non-JSON response.")

        # Twelve Data signals errors both via HTTP status and a JSON body
        # like {"code": 429, "message": "...", "status": "error"}.
        code = payload.get("code")
        try:
            code = int(code) if code is not None else None
        except (TypeError, ValueError):
            code = None
        effective = code or (response.status_code if response.status_code >= 400 else None)
        if effective is not None or payload.get("status") == "error":
            message = str(payload.get("message") or "Market-data provider returned an error.")
            if effective == 429:
                raise ProviderRateLimitError(message, retry_after=_parse_retry_after(response))
            if effective in (401, 403):
                raise ProviderAuthError("Market-data provider rejected the server credentials.")
            if effective in (400, 404):
                raise ProviderBadSymbolError(message)
            raise MarketProviderError(message)
        return payload

    async def quote(self, symbol: str) -> dict:
        payload = await self._get("quote", {"symbol": symbol})
        try:
            price = float(payload["close"])
            timestamp = datetime.fromtimestamp(int(payload["timestamp"]), tz=timezone.utc)
        except (KeyError, TypeError, ValueError) as exc:
            raise ProviderInvalidResponseError(
                "Provider quote response was missing a valid price or timestamp."
            ) from exc
        if not math.isfinite(price):
            raise ProviderInvalidResponseError("Provider quote price was not finite.")
        return {"price": price, "timestamp": timestamp, "currency": payload.get("currency")}

    async def candles(self, symbol: str, interval: str, outputsize: int) -> dict:
        """Return {candles, gaps, duplicates_removed, skipped_rows}.

        Each candle: datetime (aware UTC), OHLCV, complete (False for the
        in-progress final candle where determinable).
        """
        payload = await self._get("time_series", {
            "symbol": symbol,
            "interval": interval,
            "outputsize": outputsize,
            "order": "ASC",
        })
        values = payload.get("values")
        if not isinstance(values, list) or not values:
            raise ProviderInvalidResponseError("Provider returned no candle series.")

        by_time: dict[datetime, dict] = {}
        duplicates = 0
        skipped = 0
        for row in values:
            try:
                dt = parse_candle_datetime(str(row["datetime"]))
                candle = {
                    "datetime": dt,
                    "open": float(row["open"]),
                    "high": float(row["high"]),
                    "low": float(row["low"]),
                    "close": float(row["close"]),
                    "volume": float(row["volume"]) if row.get("volume") not in (None, "") else None,
                }
                if not all(math.isfinite(candle[k]) for k in ("open", "high", "low", "close")):
                    raise ValueError("non-finite OHLC")
                if candle["high"] < candle["low"]:
                    raise ValueError("high < low")
            except (KeyError, TypeError, ValueError):
                skipped += 1
                continue
            if dt in by_time:
                duplicates += 1
            by_time[dt] = candle  # keep last occurrence

        if not by_time:
            raise ProviderInvalidResponseError("Provider returned no parseable candles.")

        candles = [by_time[dt] for dt in sorted(by_time)]
        step = INTERVAL_SECONDS.get(interval)
        now = self._clock()
        gaps: list[dict] = []
        for i, candle in enumerate(candles):
            candle["complete"] = not (
                step is not None and candle["datetime"] + timedelta(seconds=step) > now
            )
            if step is not None and i > 0:
                delta = (candle["datetime"] - candles[i - 1]["datetime"]).total_seconds()
                # Intraday stock series legitimately gap overnight/weekends,
                # so only report intraday holes shorter than a day (within a
                # session / continuous crypto) plus daily-series holes.
                if delta > step * 1.5 and (interval == "1day" or delta < 86400):
                    gaps.append({
                        "after": candles[i - 1]["datetime"],
                        "before": candle["datetime"],
                        "missing_intervals": int(round(delta / step)) - 1,
                    })
        return {
            "candles": candles,
            "gaps": gaps,
            "duplicates_removed": duplicates,
            "skipped_rows": skipped,
        }
