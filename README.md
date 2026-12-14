# ATLAS Trading Intelligence

A responsive cyber-terminal web app for stock and crypto market research. This repository is an implementation foundation, not a live trading signal service. It deliberately refuses to invent prices, candles, indicators, or AI signals when a provider is not configured.

## Included

- Next.js + TypeScript frontend with a cyber-terminal dashboard
- FastAPI backend with typed API contracts
- Configurable Twelve Data market-data adapter
- Explicit `unavailable`, `delayed`, `live`, and `stale` data states
- Watchlist for BTC, ETH, SOL, XRP, AAPL, NVDA, TSLA, MSFT, AMZN, META, QQQ, GOOGL
- Supported timeframes: 1m, 5m, 15m, 30m, 1h, 4h, 1D
- Health, configuration, watchlist, quote, candle, and analysis endpoints
- Deterministic technical indicators (EMA, RSI, MACD, ATR) over provider-supplied candles
- Signal contract defaults to `WAIT`; no BUY/SELL signals are generated until a validated strategy is implemented

## Architecture

```text
Browser (Next.js)
    |
    | HTTP / JSON
    v
FastAPI application
    |-- Market data service
    |     `-- Twelve Data adapter (API key required)
    |-- Technical analysis service (computed from fetched candles)
    |-- Signal contract (WAIT until strategy is validated)
    `-- PostgreSQL (optional in this foundation; persistence is next phase)
```

## Requirements

- Node.js 20+
- Python 3.11+
- A Twelve Data API key for actual market data
- Docker Compose is optional

## Quick start

### 1. Configure backend

```bash
cd backend
python -m venv .venv
# macOS/Linux:
source .venv/bin/activate
# Windows PowerShell:
# .venv\Scripts\Activate.ps1

pip install -r requirements.txt
cp .env.example .env
```

Set `TWELVE_DATA_API_KEY` in `backend/.env`. Without it, market endpoints return an explicit `503 DATA_PROVIDER_NOT_CONFIGURED` response. No sample prices are substituted.

Run the API:

```bash
uvicorn app.main:app --reload --port 8000
```

API docs: http://localhost:8000/docs

### 2. Configure frontend

In a second terminal:

```bash
cd frontend
cp .env.local.example .env.local
npm install
npm run dev
```

Open http://localhost:3000. The frontend calls `http://localhost:8000` by default.

## Environment variables

Backend (`backend/.env`):

| Variable | Required | Description |
|---|---:|---|
| `TWELVE_DATA_API_KEY` | For market data | Twelve Data API key |
| `TWELVE_DATA_BASE_URL` | No | Defaults to `https://api.twelvedata.com` |
| `FRONTEND_ORIGIN` | No | Defaults to `http://localhost:3000` |
| `MARKET_DATA_MAX_AGE_SECONDS` | No | Defaults to 180; older quotes are marked stale |
| `APP_ENV` | No | `development` or `production` |

Frontend (`frontend/.env.local`):

| Variable | Description |
|---|---|
| `NEXT_PUBLIC_API_BASE_URL` | Backend URL; defaults to `http://localhost:8000` |

## API contracts

All responses are JSON. Timestamps are ISO-8601 UTC. Prices are decimal numbers from the configured provider; they are never fabricated.

### `GET /api/v1/health`

Returns service health and whether the provider key is configured. Does not claim market-data availability just because the API is healthy.

### `GET /api/v1/config`

Returns supported symbols, asset classes, timeframes, and whether a data provider is configured.

### `GET /api/v1/watchlist`

Returns the configured initial watchlist.

### `GET /api/v1/markets/{symbol}/quote`

Example: `GET /api/v1/markets/BTC/USD/quote` is not used; use `GET /api/v1/markets/BTC/USD/quote` only if symbol path routing is adjusted. The canonical query form is:

`GET /api/v1/quote?symbol=BTC/USD&asset_class=crypto`

For stocks: `GET /api/v1/quote?symbol=AAPL&asset_class=stock`

Response shape:

```json
{
  "symbol": "AAPL",
  "asset_class": "stock",
  "price": 0,
  "currency": "USD",
  "timestamp": "2026-01-01T00:00:00Z",
  "data_status": "live",
  "provider": "twelve_data"
}
```

The numeric value above is a schema illustration only, not market data. The actual API returns provider data or an explicit error.

### `GET /api/v1/candles`

Query parameters: `symbol`, `asset_class`, `interval`, `outputsize` (max 500).

Example:
`/api/v1/candles?symbol=BTC/USD&asset_class=crypto&interval=5min&outputsize=200`

Returns `candles[]` with `datetime`, `open`, `high`, `low`, `close`, `volume`, plus `data_status` and `provider`.

### `GET /api/v1/analysis`

Same query parameters as candles. Returns available indicator calculations and a signal object. In this foundation the signal is always `WAIT` with reason `STRATEGY_NOT_VALIDATED`. This is intentional: technical indicators alone are not a defensible trade recommendation.

## Data integrity rules

- Missing API key: market endpoints return 503; never show placeholder market values.
- Provider errors / rate limits: surfaced as errors; never silently fall back to invented data.
- Quote age over configured threshold: marked `stale`.
- Candle data is sourced from the provider; indicators are computed from those candles.
- No order execution, broker credentials, or automatic trading is included.
- Provider entitlements may make some stock feeds delayed or unavailable. The app displays the provider's actual availability status; exchange-level real-time entitlements must be confirmed with the provider.

## Development notes

- The Twelve Data adapter maps crypto symbols such as `BTC` to `BTC/USD`.
- The frontend has a polling-ready API boundary but does not pretend to stream live updates. WebSocket streaming should be added only after provider entitlement and subscription behavior are verified.
- Add authentication, persistent watchlists, PostgreSQL migrations, rate limiting, observability, and deployment secrets before public deployment.

## Next implementation milestones

1. Add tests and provider response fixtures (fixtures must be clearly labelled test data).
2. Add database persistence for watchlists, signal snapshots, and audit logs.
3. Implement explicit SMC / market-structure algorithms with unit tests.
4. Add a strategy evaluation layer and historical walk-forward validation.
5. Add AI interpretation of structured evidence only; never let the model invent numerical inputs.
6. Add a streaming adapter after confirming the market-data plan supports the desired symbols and intervals.


## Install on iPhone / iPad

ATLAS now includes PWA metadata, an app icon, service-worker registration, and a safe offline fallback.

1. Deploy the frontend to an HTTPS host (PWA installation requires HTTPS, except localhost during development).
2. Open the deployed ATLAS URL in Safari.
3. Tap Share → Add to Home Screen.
4. Keep "Open as Web App" enabled if Safari shows that option, then tap Add.

The app opens from the Home Screen in a standalone window. Market data still requires an internet connection and a running backend. The service worker deliberately does not cache API responses, quotes, candles, or analysis, so stale market data is not presented as current.

For desktop Chromium browsers, use the install icon in the address bar when available.
