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
    # From server cache only; null when nothing cached yet. The watchlist
    # endpoint never spends provider credits.
    cached_price: float | None = None
    cached_price_at: datetime | None = None
    cached_price_age_seconds: float | None = None
    cached_price_source: str | None = None


class QuotaSnapshot(BaseModel):
    credits_per_minute_limit: int
    credits_used_minute: int
    credits_remaining_minute: int
    credits_per_day_limit: int
    credits_used_day: int
    credits_remaining_day: int
    exhausted: bool
    reset_at: datetime | None = None
    last_successful_update: datetime | None = None


class Freshness(BaseModel):
    """Additive freshness metadata on every data response."""

    data_status: DataStatus
    data_age_seconds: float | None = None
    last_updated_at: datetime | None = None
    expected_latest_candle_at: datetime | None = None
    freshness_note: str | None = None
    cache_hit: bool = False
    cache_age_seconds: float | None = None


class QuoteResponse(Freshness):
    symbol: str
    asset_class: AssetClass
    price: float
    currency: str | None = None
    timestamp: datetime
    provider: str
    quota: QuotaSnapshot | None = None


class Candle(BaseModel):
    datetime: datetime
    open: float
    high: float
    low: float
    close: float
    volume: float | None = None
    # False for the in-progress final candle where determinable.
    complete: bool = True


class CandleGap(BaseModel):
    after: datetime
    before: datetime
    missing_intervals: int


class CandleResponse(Freshness):
    symbol: str
    asset_class: AssetClass
    interval: str
    candles: list[Candle]
    provider: str
    gaps: list[CandleGap] = []
    duplicates_removed: int = 0
    skipped_rows: int = 0
    quota: QuotaSnapshot | None = None


class IndicatorSet(BaseModel):
    # Pre-Phase-1 scalar fields (unchanged).
    ema_20: float | None = None
    ema_50: float | None = None
    ema_200: float | None = None
    rsi_14: float | None = None
    macd: float | None = None
    macd_signal: float | None = None
    atr_14: float | None = None
    # Phase 1 additions.
    ema_100: float | None = None
    macd_histogram: float | None = None
    vwap: float | None = None
    vwap_note: str | None = None
    roc_10_pct: float | None = None
    relative_volume: float | None = None
    volume_trend: str | None = None
    volume_trend_ratio: float | None = None
    up_volume_share_pct: float | None = None
    down_volume_share_pct: float | None = None
    ema_alignment: str | None = None
    ema20_slope_atr_per_candle: float | None = None
    adx_14: float | None = None
    trend_strength: str | None = None
    atr_pct: float | None = None
    atr_percentile: float | None = None
    volatility_regime: str | None = None


class IndicatorSeries(BaseModel):
    """Indicator series aligned 1:1 with the returned candles
    (None during warmup)."""
    timestamps: list[datetime]
    series: dict[str, list[float | None]]


class StructureDetection(BaseModel):
    type: str
    direction: str
    timeframe: str
    level: float | None = None
    zone: dict | None = None
    detected_at: datetime | None = None
    invalidation: dict = {}
    status: str
    evidence: dict = {}


class SignalDecision(BaseModel):
    decision: Literal["WAIT", "BUY", "SELL"]
    confidence: float | None = None
    reason_code: str
    explanation: str
    entry_zone: list[float] | None = None
    stop_loss: float | None = None
    take_profits: list[float] | None = None


class AnalysisResponse(Freshness):
    symbol: str
    asset_class: AssetClass
    interval: str
    candle_count: int
    indicators: IndicatorSet
    signal: SignalDecision
    disclaimer: str
    quota: QuotaSnapshot | None = None


class TimeframeSummary(BaseModel):
    interval: str
    source: str  # fetched | cached | derived | cached_stale
    derived_from: str | None = None
    derived_window_complete: bool | None = None
    candle_count: int
    data_status: str | None = None
    data_age_seconds: float | None = None
    cache_hit: bool = False
    last_candle_at: datetime | None = None
    price: float
    bias: str
    bias_score: int
    bias_reasons: list[str] = []
    trend: str | None = None
    indicators: IndicatorSet
    structure_summary: dict = {}
    premium_discount: dict | None = None
    key_levels: dict = {}
    recent_confirmations: list[dict] = []


class MultiTimeframeSummary(BaseModel):
    timeframes: dict[str, TimeframeSummary]
    synthesis: dict


class AnalysisMeta(BaseModel):
    depth: str
    credits_spent: int
    credits_note: str
    fetched_timeframes: list[str] = []
    cached_timeframes: list[str] = []
    derived_timeframes: list[str] = []
    missing_timeframes: list[dict] = []
    quota_exhausted: bool = False


class DecisionReport(BaseModel):
    decision: Literal["WAIT", "BUY", "SELL"]
    directional_bias: str
    direction: str | None = None
    setup_type: str
    setup_state: str
    market_regime: str
    current_price: float | None = None
    entry_zone: dict | None = None
    entry_reference: float | None = None
    stop_loss: float | None = None
    take_profits: list[dict] = []
    net_rr_tp1: float | None = None
    net_rr_blended: float | None = None
    cost_assumption_pct: float
    rr_threshold: float
    evidence_score: int
    evidence_score_label: str
    evidence_families: dict = {}
    evidence_weights: dict = {}
    evidence_for: list[str] = []
    evidence_against: list[str] = []
    confirmation_checklist: list[dict] = []
    confirmation_requirements: list[str] = []
    invalidation_conditions: list[str] = []
    wait_gates: list[dict] = []
    reason_codes: list[str] = []
    reviewer: dict = {}
    # Phase 3: high-impact news gate assessment (level none|high).
    news_risk: dict = {}
    relevant_timeframes: list[str] = []
    timeframe_agreement: dict = {}
    data_freshness: dict = {}
    analysis_timestamp: datetime
    explanation: str


class AssetAnalysisResponse(AnalysisResponse):
    """Combined payload: candles + indicators + decision report +
    multi-timeframe summary + structure + freshness + quota.

    Cold depth=full costs 4 provider credits (1m/15m/4h/1D fetched,
    5m/30m/1h derived); repeat within cache TTL costs 0. See
    analysis_meta for the exact spend of each response."""

    candles: list[Candle]
    provider: str
    gaps: list[CandleGap] = []
    duplicates_removed: int = 0
    skipped_rows: int = 0
    # Phase 1 additions (optional for backward compatibility).
    decision_report: DecisionReport | None = None
    multi_timeframe: MultiTimeframeSummary | None = None
    structure: list[StructureDetection] = []
    indicator_series: IndicatorSeries | None = None
    analysis_meta: AnalysisMeta | None = None



# ---------------------------------------------------------------------------
# Phase 2: scanner / overview contracts
# ---------------------------------------------------------------------------

class Opportunity(BaseModel):
    """One scanned asset: status, bias, setup summary, freshness.

    Evidence score is not a win probability. Prices/changes come from
    cached candles only and carry their age/source/window labels."""

    symbol: str
    asset_class: AssetClass
    display_name: str
    status: str  # CONFIRMED SETUP | WAITING FOR CONFIRMATION |
    #              DEVELOPING | INVALIDATED | NO OPPORTUNITY
    status_reason: str
    previous_status: str | None = None
    status_changed_at: datetime | None = None
    decision: Literal["WAIT", "BUY", "SELL"]
    direction: str | None = None
    bias: str
    bias_score: float | None = None
    htf_bias: str | None = None
    htf_score: float | None = None
    setup_type: str
    setup_state: str
    market_regime: str
    timeframes: list[str] = []
    evidence_score: int
    evidence_score_label: str
    net_rr_tp1: float | None = None
    entry_zone: dict | None = None
    stop_loss: float | None = None
    take_profit_1: dict | None = None
    price: float | None = None
    price_source: str | None = None
    price_age_seconds: float | None = None
    percent_change: float | None = None
    percent_change_window: str | None = None
    percent_change_base_at: datetime | None = None
    data_state: str  # live | delayed | stale | insufficient
    data_statuses: dict = {}
    cache_age_seconds: float | None = None
    last_candle_at: datetime | None = None
    last_scanned_at: datetime
    missing_timeframes: list[str] = []
    wait_gate_codes: list[str] = []
    reviewer_verdict: str | None = None
    atr_pct: float | None = None
    atr_percentile: float | None = None
    adx_14: float | None = None
    rsi_14: float | None = None
    liquidity: dict = {}
    key_levels: dict = {}
    conflicts: list[str] = []
    # Phase 3: scanner news-risk flag (cached RSS only).
    news_risk: dict = {}
    rank: int | None = None
    rank_score: float | None = None


class OpportunitiesResponse(BaseModel):
    """Ranked scanner results. Cache-only (credits_spent=0) unless
    refresh=true ran the budgeted background rotation."""

    generated_at: datetime
    last_scanned_at: datetime
    scan_age_seconds: float
    cache_only: bool
    credits_spent: int
    opportunities: list[Opportunity]
    refresh: dict = {}
    scanner_budget: dict = {}
    status_changes: list[dict] = []
    ranking_note: str
    quota: QuotaSnapshot | None = None


class OverviewResponse(BaseModel):
    """One dashboard payload: market overview + AI outlook + top
    opportunities + watchlist cards + news placeholder + credit meta.
    Cache-first; insufficient cached data is an explicit state."""

    generated_at: datetime
    last_scanned_at: datetime
    scan_age_seconds: float
    cache_only: bool
    credits_spent: int
    insufficient_data: bool
    missing_assets: list[str] = []
    how_to_warm_cache: str | None = None
    market_overview: dict = {}
    ai_outlook: dict = {}
    top_opportunities: list[Opportunity] = []
    watchlist: list[Opportunity] = []
    news_events: dict = {}
    scanner: dict = {}
    quota: QuotaSnapshot | None = None


# ---------------------------------------------------------------------------
# Phase 3: history patterns / performance / news contracts
# (nested payloads are documented dicts, like the overview sections)
# ---------------------------------------------------------------------------

class HistoryPatternsResponse(BaseModel):
    """Stored-candle analog matching. Store-only (0 credits) unless
    seed=true ran the budgeted seeding pull (1 credit per
    asset/interval, idempotent). Aggregates are observed samples with
    sample sizes, never probabilities."""

    symbol: str
    asset_class: AssetClass
    generated_at: datetime
    window: int
    daily: dict = {}
    four_hour: dict | None = None
    stored_intervals: dict = {}
    seed_state: dict = {}
    seed_budget: dict = {}
    seed: dict | None = None
    credits_spent: int = 0
    credits_note: str = ""
    db: dict = {}
    quota: QuotaSnapshot | None = None


class SeedResponse(BaseModel):
    """Budgeted history seeding result (explicit action only)."""

    requested: bool
    performed: bool
    credits_spent: int
    seeded: list[dict] = []
    skipped: list[dict] = []
    deferred: list[str] = []
    deferred_reason: str | None = None
    errors: list[dict] = []
    budget: dict = {}
    quota: QuotaSnapshot | None = None


class PerformanceResponse(BaseModel):
    """Simulated decision-tracker performance. Actual trades: none
    recorded (separate block). Sample sizes everywhere; insufficient
    samples are flagged; no profitability claims."""

    generated_at: datetime
    simulated: bool = True
    actual: dict = {}
    cost_assumption_pct: float
    definitions: dict = {}
    summary: dict = {}
    by_decision: list[dict] = []
    by_asset: list[dict] = []
    by_timeframe: list[dict] = []
    by_setup: list[dict] = []
    recent_decisions: list[dict] = []
    warnings: list[str] = []
    credits_spent: int = 0
    credits_note: str = ""
    db: dict = {}
    quota: QuotaSnapshot | None = None


class NewsResponse(BaseModel):
    """Free public RSS news + honest calendar state. 0 provider
    credits; feed failures labelled, never fabricated."""

    generated_at: datetime
    status: str
    note: str
    items: list[dict] = []
    feeds: list[dict] = []
    events: dict = {}
    credits_spent: int = 0
    credits_note: str = ""
    gate_window_hours: float = 2.0
    cache_ttl_seconds: int = 2700
