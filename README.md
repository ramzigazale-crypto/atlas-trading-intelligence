# ATLAS Trading Intelligence

A responsive cyber-terminal web app for stock and crypto market research. This repository is an implementation foundation, not a live trading signal service. It deliberately refuses to invent prices, candles, indicators, or decisions when a provider is not configured. Decision support only — no order execution.

## Included

- Next.js + TypeScript frontend with a cyber-terminal dashboard
- FastAPI backend with typed API contracts
- Configurable Twelve Data market-data adapter
- Explicit `unavailable`, `delayed`, `live`, and `stale` data states
- Watchlist for BTC, ETH, SOL, XRP, AAPL, NVDA, TSLA, MSFT, AMZN, META, QQQ, GOOGL
- Supported timeframes: 1m, 5m, 15m, 30m, 1h, 4h, 1D
- Health, configuration, watchlist, quote, candle, analysis, combined asset-analysis, quota, overview, and opportunities endpoints
- Server-side cache + credit-quota manager: repeat views inside cache TTLs cost zero provider credits
- Series indicators computed locally (EMA 20/50/100/200, RSI, MACD, ATR, ADX, session VWAP, volume, volatility regime, ROC)
- Rule-based market structure / SMC detection (swings, BOS/CHOCH, equal highs/lows, liquidity pools/sweeps, FVG, order blocks, premium/discount, displacement, narrow inducement) — each with level/zone, invalidation, status and evidence
- Multi-timeframe engine (1m–1D): cold full analysis fetches 1m/15m/4h/1D (4 credits) and derives 5m/30m/1h; HTF/intermediate/LTF synthesis with explicit conflicts
- Decision Center: BUY/SELL/WAIT with entry watch zone, stop, TP1–3, net R:R (0.10% round-trip cost), evidence score (not a win probability), confirmation checklist, WAIT gates with reason codes, and an independent reviewer that can force WAIT
- Dashboard: Market Overview (derived breadth proxies, QQQ index proxy, volatility regime), AI Market Outlook, Top Opportunities, watchlist cards, compact chart (15m/1h/4h/1D, EMA20/50, volume, S/R + liquidity + FVG/OB levels), Historical Patterns, Performance, News & Events
- Budgeted scanner: cache-only by default (0 credits); explicit refresh fetches stale/missing 15m/4h/1D at background priority within per-run (default 12) and daily (default 240) scanner budgets, ranked CONFIRMED SETUP / WAITING FOR CONFIRMATION / DEVELOPING / INVALIDATED / NO OPPORTUNITY
- Historical pattern intelligence (Phase 3): SQLite candle store populated from every provider fetch (no extra credits) + explicit budgeted seeding (one outputsize=5000 daily pull = 1 credit/asset, 12 for the universe, optional 4h); normalized-window analog matching (20/60 candles, documented similarity formula) with forward 5/10/20-candle observed outcomes, sample sizes, important differences, and prior-year seasonal comparison — observed samples, never probabilities
- Decision tracker + performance (Phase 3): every generated analysis/scanner decision recorded (deduplicated), simulated outcomes scored from stored candles only (activation on entry-zone touch, TP1/SL/expiry exit, MFE/MAE in R and %, TP1–3/SL hit rates, planned vs realized R after the 0.10% cost assumption), breakdowns by decision/asset/timeframe/setup with insufficient-sample warnings; actual trades: none recorded, reported separately; no profitability claims
- News & macro (Phase 3): free public RSS only (official Federal Reserve / SEC / BLS feeds by default, `NEWS_FEEDS` to override, no API key), per-feed 45-min cache with stale/unavailable states, affected-asset + macro-tag mapping, confirmed/speculation/unverified classification heuristic, and a NEWS_RISK_HIGH WAIT gate for high-impact items inside a 2h window (never direction-tilting); economic calendar honestly unavailable unless manually configured — nothing fabricated

## Architecture

```text
Browser (Next.js)
    |
    | HTTP / JSON
    v
FastAPI application
    |-- Market data service (cache + quota + single-flight dedupe)
    |     `-- Twelve Data adapter (API key required, timezone=UTC)
    |-- Indicator series + structure/SMC detection (local computation)
    |-- Multi-timeframe synthesis + Decision Center (WAIT gates + reviewer)
    |-- Budgeted cache-only scanner + market overview aggregation
    |-- SQLite memory layer (ATLAS_DB_PATH, stdlib sqlite3):
    |     candle history store + decision tracker + seed ledger
    |-- Historical analog matching over stored candles
    `-- Free public RSS news (per-feed cache, classification, WAIT gate)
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
| `TWELVE_DATA_API_KEY` | For market data | Twelve Data API key (server-side only) |
| `TWELVE_DATA_BASE_URL` | No | Defaults to `https://api.twelvedata.com` |
| `FRONTEND_ORIGINS` | Production | Comma-separated CORS allowlist, e.g. `https://atlas-trading-intelligence-alpha.vercel.app,http://localhost:3000` |
| `FRONTEND_ORIGIN` | No | Legacy single-origin fallback if `FRONTEND_ORIGINS` is unset |
| `ATLAS_API_SHARED_SECRET` | No | If set, data endpoints require the `X-ATLAS-Key` header. Browser values are public, so this is abuse friction, not real auth |
| `QUOTA_CREDITS_PER_MINUTE` | No | Provider credit budget/minute, default 7 (free tier cap is 8) |
| `QUOTA_CREDITS_PER_DAY` | No | Provider credit budget/day, default 800 |
| `QUOTA_MAX_WAIT_SECONDS` | No | Max wait for a per-minute credit slot, default 30 |
| `QUOTA_STATE_PATH` | No | JSON credit-ledger path, default `data/quota_state.json` (resets on ephemeral-disk restarts) |
| `RATE_LIMIT_PER_MINUTE` | No | Per-IP API rate limit, default 120 (health: `RATE_LIMIT_HEALTH_PER_MINUTE`, default 600) |
| `MARKET_DATA_MAX_AGE_SECONDS` | No | Defaults to 180; older quotes are marked delayed/stale |
| `SCANNER_DAILY_BUDGET_CREDITS` | No | Scanner refresh budget/day, default 240 of the 800/day provider budget |
| `SCANNER_RUN_BUDGET_CREDITS` | No | Scanner refresh cap per run, default 12 credits |
| `SCANNER_STATE_PATH` | No | JSON scanner-budget ledger path, default `data/scanner_state.json` |
| `ATLAS_DB_PATH` | No | SQLite candle-store/decision-tracker path, default `data/atlas.db` (ephemeral on Render free — resets on redeploy/restart; attach a persistent disk to keep history) |
| `HISTORY_SEED_RUN_BUDGET_CREDITS` | No | History-seeding cap per run, default 12 credits (1 per asset/interval pull) |
| `HISTORY_SEED_DAILY_BUDGET_CREDITS` | No | History-seeding budget/day, default 24 credits |
| `TRACKER_DEDUPE_WINDOW_HOURS` | No | Decision-tracker dedupe window, default 4h |
| `NEWS_FEEDS` | No | RSS override: comma-separated `Name\|https://…` or bare URLs; empty = official defaults (Federal Reserve/SEC/BLS, unverified-offline); `off` disables news |
| `NEWS_CACHE_TTL_SECONDS` | No | Per-feed RSS cache TTL, default 2700 (45 min) |
| `NEWS_TIMEOUT_SECONDS` | No | Per-feed fetch timeout, default 6 |
| `NEWS_GATE_WINDOW_HOURS` | No | High-impact news WAIT-gate window, default 2h |
| `ATLAS_MANUAL_EVENTS_JSON` | No | Manually verified calendar events as JSON list of `{title, starts_at, assets, source}`; unset = calendar honestly unavailable |
| `APP_ENV` | No | `development` or `production` |

Frontend (`frontend/.env.local`):

| Variable | Description |
|---|---|
| `NEXT_PUBLIC_API_BASE_URL` | Backend URL; defaults to `http://localhost:8000`. On Vercel set this to the Render backend URL |
| `NEXT_PUBLIC_ATLAS_API_KEY` | Optional; must match backend `ATLAS_API_SHARED_SECRET` if set |

## API contracts

All responses are JSON. Timestamps are ISO-8601 UTC. Prices are decimal numbers from the configured provider; they are never fabricated.

### `GET /api/v1/health`

Returns service health and whether the provider key is configured. Does not claim market-data availability just because the API is healthy.

### `GET /api/v1/config`

Returns supported symbols, asset classes, timeframes, and whether a data provider is configured.

### `GET /api/v1/watchlist`

Returns the configured initial watchlist.

### `GET /api/v1/assets/{symbol}/analysis` (combined, preferred)

`GET /api/v1/assets/BTC/analysis?asset_class=crypto&interval=15m&outputsize=250`

Returns visible candles + indicator series + multi-timeframe summary +
structure detections + Decision Center report + freshness + quota snapshot.
`depth=full` (default): cold = **4 provider credits** (1m/15m/4h/1D fetched,
5m/30m/1h derived only from complete windows), **0** on repeat inside cache
TTLs. `depth=lite`: visible source + 4h + 1D (max 3 cold), other timeframes
only when cached/derivable. `analysis_meta` reports the exact credit spend,
fetched/cached/derived/missing timeframes of every response; missing
timeframes are listed with reasons, never fabricated. When quota is nearly
spent, optional timeframes are skipped or served from explicitly-labelled
stale cache, and the decision gates to WAIT.

### `GET /api/v1/overview` and `GET /api/v1/opportunities`

Cache-first dashboard payloads: market overview + AI outlook + top
opportunities + watchlist cards (`/overview`), or the full ranked scanner
results (`/opportunities`). Default cost: **0 provider credits** (cached
15m/4h/1D analysis, 30m/1h derived locally). `?refresh=true` runs the
budgeted background-priority scanner rotation over stale/missing core
timeframes, bounded by the scanner per-run cap (default 12 credits) and
daily scanner budget (default 240/day), yielding the last minute-slots to
interactive use; when budget/quota is exhausted the last scan is served
with its age and an explicit deferred reason. CONFIRMED SETUP requires the
Decision Center to emit BUY/SELL with all WAIT gates passed and reviewer
approval. Insufficient cached data returns an explicit insufficient-data
state (missing assets + how to warm the cache); crypto/stock breadth and
the QQQ index figure are labelled derived proxies. The overview embeds
the real RSS news block (see `/api/v1/news`).

### `GET /api/v1/assets/{symbol}/history-patterns`

`GET /api/v1/assets/BTC/history-patterns?asset_class=crypto&window=60`

Historical analogs from stored candles (daily, plus 4h when stored):
similarity-scored non-overlapping windows (formula in the payload),
forward 5/10/20-candle observed outcomes with sample sizes, important
differences, prior-year seasonal comparison. **Store-only = 0 credits.**
`&seed=true` first runs the budgeted seeding pull for this asset
(1 credit daily, +1 for 4h with `&seed_4h=true`; background priority,
seed run/daily budgets, idempotent within 7 days unless `&force=true`).
Insufficient history is an explicit state with the stored count.

### `GET /api/v1/history/seed`

Explicit budgeted seeding for the whole universe:
`?intervals=1D` (12 credits) or `?intervals=1D,4h` (24 credits),
1 credit per asset/interval outputsize=5000 pull, background priority,
per-run/daily seed budgets + minute reserve, idempotent within 7 days.
Deferred targets/reasons are explicit — call again in a later minute to
continue. Never runs automatically (not on page load).

### `GET /api/v1/performance`

Simulated decision-tracker performance, scored from stored candles only
(**0 credits**): counts, directional accuracy (share of closed activated
directional decisions with realized R > 0 after the 0.10% cost
assumption), BUY/SELL/asset/timeframe/setup breakdowns, MFE/MAE,
TP1–3/SL hit rates, planned vs realized R, sample sizes and
insufficient-sample warnings, recent recorded decisions. Actual trades:
none recorded (reported separately). No profitability claims; the
zero-state at start is honest.

### `GET /api/v1/news`

Free public RSS news (**0 provider credits**; `?refresh=true` refetches
past the per-feed cache TTL): title/source/time/url, affected assets +
macro tags, confirmed/speculation/unverified classification (documented
heuristic: official source = confirmed, rumour keywords = speculation,
else unverified), relevance score, high-impact flag; per-feed
ok/stale/unavailable states — headlines are never fabricated. Calendar
events are honestly unavailable unless `ATLAS_MANUAL_EVENTS_JSON` is
configured. High-impact items inside the gate window (default 2h) add a
`NEWS_RISK_HIGH` WAIT gate to affected assets' decision reports and a
flag on scanner opportunities; news never tilts direction or evidence.

### `GET /api/v1/quota`

Credits used/remaining (minute + day), exhausted state, reset time, and last
successful provider update. Costs no provider credits.

### `GET /api/v1/quote`

`GET /api/v1/quote?symbol=BTC&asset_class=crypto` (crypto symbols are mapped
to `BTC/USD` server-side)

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
`/api/v1/candles?symbol=BTC&asset_class=crypto&interval=5m&outputsize=200`
(intervals: `1m 5m 15m 30m 1h 4h 1D`)

Returns `candles[]` with `datetime`, `open`, `high`, `low`, `close`, `volume`, plus `data_status` and `provider`.

### `GET /api/v1/analysis`

Legacy endpoint (lite depth: visible source + 4h + 1D, max 3 cold credits,
usually cache-served). Returns indicators and a signal object derived from
the Decision Center report; WAIT carries explicit gate reason codes.

## Data integrity rules

- Missing API key: market endpoints return 503; never show placeholder market values.
- Provider errors / rate limits: surfaced as errors; never silently fall back to invented data.
- Freshness is judged against the expected latest candle for the interval and
  asset class (crypto 24/7; US stocks by session): `live` / `delayed` / `stale`
  with age and last-updated timestamps. Cached data is labelled with its age
  and never presented as live. Market-closed stock data is `delayed`, not `stale`.
- Provider quota: cache (interval-aware TTLs) + credit ledger (default
  7/min, 800/day) + single-flight dedupe + backoff on provider 429. Exhaustion
  returns `429 QUOTA_EXHAUSTED` with reset time; cached views keep working.
  Page load / asset switch = 1 credit (was 2); repeat views within TTL = 0.
  Dashboard overview/opportunities are cache-only (0 credits); scanner
  refresh is manual, background-priority, and capped per run/day.
- Candle data is sourced from the provider; indicators are computed from those candles.
- No order execution, broker credentials, or automatic trading is included.
- Provider entitlements may make some stock feeds delayed or unavailable. The app displays the provider's actual availability status; exchange-level real-time entitlements must be confirmed with the provider.
- History/tracker persistence is SQLite on the local disk. On Render free the disk is ephemeral: stored candles, recorded decisions, and seed state reset on redeploy/restart (the app degrades to explicit insufficient/zero states, never fabricated history). Attach a Render persistent disk (paid) and point `ATLAS_DB_PATH` at it, or port `app/db.py` to an external Postgres (`DATABASE_URL`) — documented option, not implemented; SQLite via stdlib keeps zero extra dependencies.
- Default RSS feeds are official public feeds documented as unverified-offline (tested against synthetic fixtures with mock transports, never live). Feed failures surface as stale/unavailable; override with `NEWS_FEEDS` if a default URL moves.
- Twelve Data Basic (free) is licensed for internal/non-display use per the audit — confirm your plan covers how you display this data before any public/commercial use.

## Provider-credit summary (Twelve Data free: 8/min, 800/day; ATLAS budget 7/min)

| Action | Credits |
|---|---:|
| Page load / overview / opportunities (cache-only) | 0 |
| Asset analysis, repeat inside cache TTLs | 0 |
| Asset analysis cold, depth=full (1m/15m/4h/1D fetched, rest derived) | 4 |
| Asset analysis cold, depth=lite | ≤3 |
| Scanner refresh (`?refresh=true`) | ≤12/run, ≤240/day (background, minute reserve) |
| History patterns / performance / news | 0 |
| Seed one asset daily (+4h) | 1 (+1), idempotent 7 days |
| Seed whole universe daily (+4h) | ≤12 (≤24), budgeted, may defer across minutes |

## Development notes

- The Twelve Data adapter maps crypto symbols such as `BTC` to `BTC/USD`.
- The frontend has a polling-ready API boundary but does not pretend to stream live updates. WebSocket streaming should be added only after provider entitlement and subscription behavior are verified.
- Per-IP rate limiting and an optional shared-secret header guard the data
  endpoints; real user authentication and persistent watchlists are later
  phases. Persistence is SQLite (`app/db.py`); see the ephemeral-disk note.
- The scanner and seeding are on-demand (no background job; Render free
  sleeps when idle), so statuses/history age until a manual refresh,
  analysis, or seed action.
- Tests: `cd backend && pip install -r requirements-dev.txt && python -m pytest`
  (mocked provider + mock RSS transports — no network, no key; synthetic
  fixtures are labelled as such). CI runs backend pytest + frontend
  typecheck/build on every push/PR.

## Deployment

- **Frontend (Vercel):** root directory `frontend/`; set
  `NEXT_PUBLIC_API_BASE_URL` to the Render backend URL (and
  `NEXT_PUBLIC_ATLAS_API_KEY` if the backend secret is set). Without it the
  deployed site falls back to `http://localhost:8000` and shows no data.
- **Backend (Render):** `render.yaml` blueprint (Docker, free plan, health
  check `/api/v1/health`). Set `TWELVE_DATA_API_KEY` and
  `FRONTEND_ORIGINS=https://atlas-trading-intelligence-alpha.vercel.app,http://localhost:3000`
  in the dashboard; optionally `ATLAS_API_SHARED_SECRET`. Values are never
  committed to the repo.
- Render free tier sleeps when idle (cold starts) and has an ephemeral disk,
  so the quota/scanner ledgers and the SQLite history/tracker DB reset on
  restart/redeploy. Optional Phase 3 env vars (`ATLAS_DB_PATH`,
  `NEWS_FEEDS`, seed budgets) have safe defaults; set them in the dashboard
  only to override.
- After first deploy: open the dashboard, use **Seed all assets daily
  (≤12 credits)** in Historical Patterns once (may defer across minutes —
  retry), then analogs/performance populate as decisions record and
  candles accumulate. Verify on iPhone (PWA) after deploy.

## Implementation status

- Phase 0 — reliability & quota foundation (cache, quota ledger, combined
  endpoint, rate limiting, mobile watchlist, tests/CI): done.
- Phase 1 — intelligence core (series indicators, SMC structure,
  multi-timeframe synthesis, Decision Center + reviewer): done.
- Phase 2 — dashboard & budgeted scanner (overview/outlook/opportunities/
  watchlist, compact chart): done.
- Phase 3 — memory (SQLite candle store + seeded analogs, decision
  tracker + simulated performance, free-RSS news + WAIT gating): done.
- Later, only if wanted: real user auth, persistent watchlists, external
  Postgres, AI interpretation of structured evidence (never invented
  numerical inputs), streaming after provider entitlement verification.


## Install on iPhone / iPad

ATLAS now includes PWA metadata, an app icon, service-worker registration, and a safe offline fallback.

1. Deploy the frontend to an HTTPS host (PWA installation requires HTTPS, except localhost during development).
2. Open the deployed ATLAS URL in Safari.
3. Tap Share → Add to Home Screen.
4. Keep "Open as Web App" enabled if Safari shows that option, then tap Add.

The app opens from the Home Screen in a standalone window. Market data still requires an internet connection and a running backend. The service worker deliberately does not cache API responses, quotes, candles, or analysis, so stale market data is not presented as current.

For desktop Chromium browsers, use the install icon in the address bar when available.
