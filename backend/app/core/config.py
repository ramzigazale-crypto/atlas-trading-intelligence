from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    app_env: str = "development"
    twelve_data_api_key: str = ""
    twelve_data_base_url: str = "https://api.twelvedata.com"

    # CORS allowlist. FRONTEND_ORIGINS (comma-separated) takes precedence;
    # FRONTEND_ORIGIN is kept as a single-origin fallback for older deploys.
    frontend_origin: str = "http://localhost:3000"
    frontend_origins: str = ""

    # Optional shared secret. If set, data endpoints require the
    # X-ATLAS-Key header. If unset, endpoints are open but rate-limited.
    # NOTE: a browser frontend can only send a public value, so this is
    # abuse friction, not real authentication. See README.
    atlas_api_shared_secret: str = ""

    # Quote freshness: age (seconds) at or below which a quote is "live".
    market_data_max_age_seconds: int = 180

    # Provider quota budgets (Twelve Data free tier: 8/min, 800/day).
    # Defaults stay one credit under the per-minute cap.
    quota_credits_per_minute: int = 7
    quota_credits_per_day: int = 800
    # Max seconds an interactive request will wait for a minute-slot
    # before returning QUOTA_EXHAUSTED instead of hanging.
    quota_max_wait_seconds: float = 30.0
    # JSON ledger path. Default is under the backend working directory;
    # on ephemeral disks (e.g. Render free) it resets on redeploy/restart.
    quota_state_path: str = "data/quota_state.json"

    # Scanner budgets (Phase 2). The scanner is cache-only by default;
    # an explicit refresh may spend at most scanner_run_budget_credits
    # per run and scanner_daily_budget_credits per UTC day, always at
    # background priority (yields the last minute-slots to interactive
    # use). Defaults: 12/run (4 assets x 3 core TFs) and 240/day of the
    # 800/day free budget, leaving the rest for interactive analysis.
    scanner_daily_budget_credits: int = 240
    scanner_run_budget_credits: int = 12
    # JSON scanner-budget ledger (best-effort, like the quota ledger;
    # ephemeral disks reset it on restart).
    scanner_state_path: str = "data/scanner_state.json"

    # Phase 3 memory layer (SQLite candle store + decision tracker).
    # ATLAS_DB_PATH default data/atlas.db (relative to backend cwd).
    # Render free has an ephemeral disk: the DB resets on redeploy/
    # restart unless a persistent disk / external Postgres is attached
    # (see README; DATABASE_URL/Postgres is documented, not implemented
    # — SQLite via stdlib keeps zero extra dependencies).
    atlas_db_path: str = "data/atlas.db"
    # History seeding budgets: one large daily pull = 1 credit/asset
    # (12 for the universe; +12 more if 4h is also seeded). Seeding is
    # explicit only (never on page load), background priority, and
    # idempotent (skipped when seeded within the last 7 days).
    history_seed_run_budget_credits: int = 12
    history_seed_daily_budget_credits: int = 24
    # Decision tracker dedupe: same asset+decision+setup+entry zone
    # re-generated within this window updates last_seen instead of
    # inserting a duplicate row.
    tracker_dedupe_window_hours: float = 4.0

    # News & macro (Phase 3): free public RSS only, no API key.
    # NEWS_FEEDS overrides the defaults: comma-separated entries, each
    # either "Name|https://…" or a bare URL. Empty = built-in defaults
    # (official feeds; see services/news.py — defaults are documented
    # as unverified-offline and every feed failure is labelled, never
    # fabricated). Set NEWS_FEEDS=off to disable news fetching.
    news_feeds: str = ""
    news_cache_ttl_seconds: int = 2700  # 45 min per feed
    news_timeout_seconds: float = 6.0
    # High-impact macro/direct news published within this window adds
    # a NEWS_RISK_HIGH WAIT gate for affected assets (never tilts
    # direction; evidence score is unchanged).
    news_gate_window_hours: float = 2.0
    # Optional manually configured calendar events (JSON list of
    # {title, starts_at, assets, source}); no free reliable calendar
    # source is bundled, so events are otherwise honestly unavailable.
    atlas_manual_events_json: str = ""

    # Per-IP API rate limiting (requests per minute).
    rate_limit_per_minute: int = 120
    rate_limit_health_per_minute: int = 600

    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    @property
    def cors_origins(self) -> list[str]:
        if self.frontend_origins.strip():
            origins = [o.strip().rstrip("/") for o in self.frontend_origins.split(",") if o.strip()]
            if origins:
                return origins
        return [self.frontend_origin.strip().rstrip("/")]


settings = Settings()
