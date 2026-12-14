const API_BASE = process.env.NEXT_PUBLIC_API_BASE_URL || "http://localhost:8000";
// Optional shared secret matching backend ATLAS_API_SHARED_SECRET. This is
// a public browser value (abuse friction, not real auth) — see README.
const API_KEY = process.env.NEXT_PUBLIC_ATLAS_API_KEY || "";

export type Health = {
  status: string;
  provider_configured: boolean;
  environment: string;
};

export type WatchlistItem = {
  symbol: string;
  asset_class: "stock" | "crypto";
  display_name: string;
  cached_price?: number | null;
  cached_price_at?: string | null;
  cached_price_age_seconds?: number | null;
  cached_price_source?: string | null;
};

export type DataStatus = "live" | "delayed" | "stale" | "unavailable";

export type Quota = {
  credits_per_minute_limit: number;
  credits_used_minute: number;
  credits_remaining_minute: number;
  credits_per_day_limit: number;
  credits_used_day: number;
  credits_remaining_day: number;
  exhausted: boolean;
  reset_at?: string | null;
  last_successful_update?: string | null;
};

export type Quote = {
  symbol: string;
  asset_class: "stock" | "crypto";
  price: number;
  currency?: string | null;
  timestamp: string;
  data_status: DataStatus;
  provider: string;
};

export type Candle = {
  datetime: string;
  open: number;
  high: number;
  low: number;
  close: number;
  volume?: number | null;
  complete?: boolean;
};

export type Indicators = {
  ema_20?: number | null;
  ema_50?: number | null;
  ema_200?: number | null;
  rsi_14?: number | null;
  macd?: number | null;
  macd_signal?: number | null;
  atr_14?: number | null;
  ema_100?: number | null;
  macd_histogram?: number | null;
  vwap?: number | null;
  vwap_note?: string | null;
  roc_10_pct?: number | null;
  relative_volume?: number | null;
  volume_trend?: string | null;
  up_volume_share_pct?: number | null;
  down_volume_share_pct?: number | null;
  ema_alignment?: string | null;
  adx_14?: number | null;
  trend_strength?: string | null;
  atr_pct?: number | null;
  atr_percentile?: number | null;
  volatility_regime?: string | null;
};

export type StructureDetection = {
  type: string;
  direction: string;
  timeframe: string;
  level?: number | null;
  zone?: { low: number; high: number } | null;
  detected_at?: string | null;
  invalidation: { price?: number | null; condition?: string | null };
  status: string;
  evidence: Record<string, unknown>;
};

export type TakeProfit = { price: number; source: string; net_rr?: number | null };

export type DecisionReport = {
  decision: "WAIT" | "BUY" | "SELL";
  directional_bias: string;
  direction?: string | null;
  setup_type: string;
  setup_state: string;
  market_regime: string;
  current_price?: number | null;
  entry_zone?: {
    low: number; high: number; source: string;
    price_in_zone: boolean; distance_atr: number;
  } | null;
  entry_reference?: number | null;
  stop_loss?: number | null;
  take_profits: TakeProfit[];
  net_rr_tp1?: number | null;
  net_rr_blended?: number | null;
  cost_assumption_pct: number;
  rr_threshold: number;
  evidence_score: number;
  evidence_score_label: string;
  evidence_for: string[];
  evidence_against: string[];
  confirmation_checklist: { key: string; label: string; met: boolean; detail: string }[];
  confirmation_requirements: string[];
  invalidation_conditions: string[];
  wait_gates: { code: string; detail: string }[];
  reason_codes: string[];
  reviewer: {
    verdict: string;
    checks: { check: string; result: string; detail: string }[];
    strongest_reason_against: string;
  };
  news_risk?: NewsRisk;
  relevant_timeframes: string[];
  timeframe_agreement: {
    htf: { bias: string; score?: number | null };
    intermediate: { bias: string; score?: number | null };
    ltf: { bias: string; score?: number | null };
    conflicts: string[];
  };
  data_freshness: Record<string, { data_status?: string | null; source: string; last_candle_at?: string | null }>;
  analysis_timestamp: string;
  explanation: string;
};

export type TimeframeSummary = {
  interval: string;
  source: string;
  derived_from?: string | null;
  candle_count: number;
  data_status?: string | null;
  bias: string;
  bias_score: number;
  trend?: string | null;
  key_levels?: {
    above?: { price: number; kind: string; source: string }[];
    below?: { price: number; kind: string; source: string }[];
  };
  structure_summary?: {
    nearest_buy_side_liquidity?: number | null;
    nearest_sell_side_liquidity?: number | null;
  };
};

export type AnalysisMeta = {
  depth: string;
  credits_spent: number;
  credits_note: string;
  fetched_timeframes: string[];
  cached_timeframes: string[];
  derived_timeframes: string[];
  missing_timeframes: { interval: string; reason: string }[];
  quota_exhausted: boolean;
};

export type Signal = {
  decision: "WAIT" | "BUY" | "SELL";
  confidence?: number | null;
  reason_code: string;
  explanation: string;
  entry_zone?: number[] | null;
  stop_loss?: number | null;
  take_profits?: number[] | null;
};

/** Combined payload: candles + indicators + Decision Center report +
 * multi-timeframe summary + structure + freshness + quota. Cold
 * depth=full costs 4 provider credits (1m/15m/4h/1D fetched,
 * 5m/30m/1h derived); repeat within cache TTL costs 0. */
export type AssetAnalysis = {
  symbol: string;
  asset_class: "stock" | "crypto";
  interval: string;
  candles: Candle[];
  candle_count: number;
  data_status: DataStatus;
  data_age_seconds?: number | null;
  last_updated_at?: string | null;
  freshness_note?: string | null;
  cache_hit: boolean;
  cache_age_seconds?: number | null;
  indicators: Indicators;
  signal: Signal;
  decision_report?: DecisionReport | null;
  multi_timeframe?: {
    timeframes: Record<string, TimeframeSummary>;
    synthesis: Record<string, unknown>;
  } | null;
  structure?: StructureDetection[];
  indicator_series?: {
    timestamps: string[];
    series: Record<string, (number | null)[]>;
  } | null;
  analysis_meta?: AnalysisMeta | null;
  provider: string;
  quota?: Quota | null;
  disclaimer: string;
};

/* ---- Phase 2: scanner / overview ---- */

export type OpportunityStatus =
  | "CONFIRMED SETUP" | "WAITING FOR CONFIRMATION" | "DEVELOPING"
  | "INVALIDATED" | "NO OPPORTUNITY";

export type Opportunity = {
  symbol: string;
  asset_class: "stock" | "crypto";
  display_name: string;
  status: OpportunityStatus;
  status_reason: string;
  previous_status?: string | null;
  status_changed_at?: string | null;
  decision: "WAIT" | "BUY" | "SELL";
  direction?: string | null;
  bias: string;
  bias_score?: number | null;
  htf_bias?: string | null;
  setup_type: string;
  setup_state: string;
  market_regime: string;
  timeframes: string[];
  evidence_score: number;
  evidence_score_label: string;
  net_rr_tp1?: number | null;
  entry_zone?: { low: number; high: number; source: string;
                 price_in_zone: boolean; distance_atr: number } | null;
  stop_loss?: number | null;
  take_profit_1?: TakeProfit | null;
  price?: number | null;
  price_source?: string | null;
  price_age_seconds?: number | null;
  percent_change?: number | null;
  percent_change_window?: string | null;
  data_state: "live" | "delayed" | "stale" | "insufficient";
  cache_age_seconds?: number | null;
  last_candle_at?: string | null;
  last_scanned_at: string;
  missing_timeframes: string[];
  wait_gate_codes: string[];
  reviewer_verdict?: string | null;
  news_risk?: NewsRisk;
  rank?: number | null;
  rank_score?: number | null;
};

export type ScannerBudget = {
  daily_budget_credits: number;
  daily_used_credits: number;
  daily_remaining_credits: number;
  run_budget_credits: number;
  last_run_spent_credits?: number | null;
  budget_exhausted: boolean;
};

export type ScannerRefresh = {
  requested: boolean;
  performed: boolean;
  credits_spent: number;
  fetched: string[];
  deferred_reason?: string | null;
  errors: { symbol: string; interval: string; code: string; message: string }[];
};

export type Breadth = {
  label: string;
  available: number;
  total: number;
  bullish: number;
  bearish: number;
  neutral: number;
  missing: number;
  breadth_score?: number | null;
  breadth_label: string;
};

export type Overview = {
  generated_at: string;
  last_scanned_at: string;
  scan_age_seconds: number;
  cache_only: boolean;
  credits_spent: number;
  insufficient_data: boolean;
  missing_assets: string[];
  how_to_warm_cache?: string | null;
  market_overview: {
    crypto_sentiment_proxy: Breadth & { btc_htf_bias?: string | null };
    stock_direction: Breadth & { qqq_htf_bias?: string | null };
    major_index_proxy: {
      label: string; symbol: string; price?: number | null;
      percent_change?: number | null;
      percent_change_window?: string | null; data_state?: string | null;
    };
    volatility: {
      label: string; avg_atr_pct?: number | null;
      avg_atr_percentile?: number | null; regime?: string | null;
      assets_included: number;
    };
    assets_with_data: number;
    assets_total: number;
  };
  ai_outlook: {
    state: string;
    overall_bias: string;
    bias_score?: number | null;
    bias_score_note?: string;
    trend_strength?: { avg_adx?: number | null; label?: string | null } | null;
    momentum?: { avg_rsi?: number | null; label?: string | null } | null;
    structure_summary?: {
      setup_states: Record<string, number>;
      assets_with_tf_conflicts: number;
      confirmed_setups: number;
      waiting_for_confirmation: number;
      developing: number;
    } | null;
    liquidity_conditions?: {
      label: string;
      BTC?: { timeframe?: string | null; nearest_buy_side?: number | null;
              nearest_sell_side?: number | null } | null;
      QQQ?: { timeframe?: string | null; nearest_buy_side?: number | null;
              nearest_sell_side?: number | null } | null;
    } | null;
    key_support_resistance?: {
      label: string;
      BTC?: { above?: { price: number; kind: string }[];
              below?: { price: number; kind: string }[] } | null;
      QQQ?: { above?: { price: number; kind: string }[];
              below?: { price: number; kind: string }[] } | null;
    } | null;
    reasons: string[];
  };
  top_opportunities: Opportunity[];
  watchlist: Opportunity[];
  news_events: NewsPayload;
  scanner: {
    budget: ScannerBudget;
    refresh: ScannerRefresh;
    status_changes: { symbol: string; from_status: string;
                      to_status: string; changed_at: string }[];
    ranking_note: string;
  };
  quota?: Quota | null;
};

export type Opportunities = {
  generated_at: string;
  last_scanned_at: string;
  scan_age_seconds: number;
  cache_only: boolean;
  credits_spent: number;
  opportunities: Opportunity[];
  refresh: ScannerRefresh;
  scanner_budget: ScannerBudget;
  ranking_note: string;
  quota?: Quota | null;
};

/* ---- Phase 3: history patterns / performance / news ---- */

export type NewsRisk = {
  level: "none" | "high" | string;
  gate_window_hours?: number;
  items: {
    title: string; source: string; published_at?: string | null;
    classification: string; affected_assets: string[];
    macro_tags: string[]; age_hours?: number;
  }[];
  note: string;
};

export type NewsItem = {
  title: string;
  url?: string | null;
  published_at?: string | null;
  summary?: string | null;
  source: string;
  affected_assets: string[];
  macro_tags: string[];
  classification: "confirmed" | "speculation" | "unverified" | string;
  classification_reason?: string;
  relevance_score: number;
  high_impact: boolean;
};

export type NewsPayload = {
  generated_at?: string;
  status: string;
  note: string;
  items: NewsItem[];
  feeds: {
    name: string; url: string; status: string;
    error?: string | null; item_count: number;
    fetched_at?: string | null; age_seconds?: number;
    cache_hit?: boolean; stale?: boolean;
  }[];
  events: {
    status: string;
    items: {
      title: string; starts_at: string;
      affected_assets: string[]; source: string;
      classification: string;
    }[];
    note: string;
  };
  credits_spent?: number;
  credits_note?: string;
  gate_window_hours?: number;
  cache_ttl_seconds?: number;
};

export type ForwardOutcome = {
  return_pct: number; mfe_pct: number; mae_pct: number;
} | null;

export type AnalogMatch = {
  similarity: number;
  similarity_parts: Record<string, number>;
  window_start_at: string;
  window_end_at: string;
  window_return_pct: number;
  atr_pct: number;
  rsi?: number | null;
  structure: string;
  differences: string[];
  forward: Record<string, ForwardOutcome>;
};

export type AnalogReport = {
  interval: string;
  window: number;
  status: string;
  stored_candles: number;
  earliest_at?: string | null;
  latest_at?: string | null;
  comparable_windows: number;
  current_window?: {
    start_at: string; end_at: string; return_pct: number;
    atr_pct: number; rsi?: number | null; structure: string;
    end_close: number;
  };
  matches: AnalogMatch[];
  aggregate: Record<string, {
    sample_size: number;
    median_return_pct?: number;
    pct_positive?: number;
    median_mfe_pct?: number;
    median_mae_pct?: number;
    label?: string;
  }>;
  seasonal: {
    year: number; window_end_at: string;
    window_return_pct?: number | null;
    forward_20: ForwardOutcome;
  }[];
  similarity_formula: string;
  caveat: string;
  note: string;
};

export type HistoryPatterns = {
  symbol: string;
  asset_class: "stock" | "crypto";
  generated_at: string;
  window: number;
  daily: AnalogReport;
  four_hour?: AnalogReport | null;
  stored_intervals: Record<string, number>;
  seed_state: Record<string, {
    seeded_at: string; candles_stored: number; credits: number;
  } | null>;
  seed_budget: {
    run_budget_credits: number; daily_budget_credits: number;
    daily_used_credits: number; daily_remaining_credits: number;
  };
  seed?: SeedResult | null;
  credits_spent: number;
  credits_note: string;
  quota?: Quota | null;
};

export type SeedResult = {
  requested: boolean;
  performed: boolean;
  credits_spent: number;
  seeded: { target: string; candles_returned: number;
            candles_stored_total: number; credits: number }[];
  skipped: { target: string; reason: string }[];
  deferred: string[];
  deferred_reason?: string | null;
  errors: { target: string; code: string; message: string }[];
  budget?: HistoryPatterns["seed_budget"];
  quota?: Quota | null;
};

export type PerformanceAggregate = {
  total_recorded: number;
  open: number;
  closed: number;
  not_scored: number;
  expired_no_entry: number;
  target: number;
  stop: number;
  expired: number;
  directional_accuracy_pct?: number | null;
  directional_sample: number;
  avg_realized_r?: number | null;
  median_realized_r?: number | null;
  avg_planned_net_rr_tp1?: number | null;
  avg_mfe_r?: number | null;
  avg_mae_r?: number | null;
  tp1_hit_rate_pct?: number | null;
  tp2_hit_rate_pct?: number | null;
  tp3_hit_rate_pct?: number | null;
  sl_hit_rate_pct?: number | null;
  insufficient_sample: boolean;
};

export type TrackedDecision = {
  id: number;
  symbol: string;
  decision: string;
  direction?: string | null;
  setup_type: string;
  source: string;
  simulated: boolean;
  created_at: string;
  last_seen_at: string;
  seen_count: number;
  primary_timeframe?: string | null;
  entry_zone?: { low: number; high: number } | null;
  entry_reference?: number | null;
  stop_loss?: number | null;
  take_profits: (number | null)[];
  planned_net_rr_tp1?: number | null;
  evidence_score?: number | null;
  reviewer_verdict?: string | null;
  outcome: string;
  closed_at?: string | null;
  subsequent_return_pct?: number | null;
  mfe_r?: number | null;
  mae_r?: number | null;
  tp1_hit?: boolean | null;
  tp2_hit?: boolean | null;
  tp3_hit?: boolean | null;
  sl_hit?: boolean | null;
  realized_r?: number | null;
};

export type Performance = {
  generated_at: string;
  simulated: boolean;
  actual: { recorded: number; note: string };
  cost_assumption_pct: number;
  definitions: Record<string, unknown>;
  summary: PerformanceAggregate;
  by_decision: (PerformanceAggregate & { decision: string })[];
  by_asset: (PerformanceAggregate & { symbol: string })[];
  by_timeframe: (PerformanceAggregate & { primary_timeframe: string })[];
  by_setup: (PerformanceAggregate & { setup_type: string })[];
  recent_decisions: TrackedDecision[];
  warnings: string[];
  credits_spent: number;
  credits_note: string;
  quota?: Quota | null;
};

export class ApiError extends Error {
  status: number;
  code: string;
  retryAfterSeconds: number | null;
  quota: Quota | null;

  constructor(message: string, status: number, code: string,
              retryAfterSeconds: number | null, quota: Quota | null) {
    super(message);
    this.status = status;
    this.code = code;
    this.retryAfterSeconds = retryAfterSeconds;
    this.quota = quota;
  }
}

async function request<T>(path: string, signal?: AbortSignal): Promise<T> {
  const headers: Record<string, string> = {};
  if (API_KEY) headers["X-ATLAS-Key"] = API_KEY;
  const response = await fetch(`${API_BASE}${path}`, {
    cache: "no-store",
    headers,
    signal,
  });
  if (!response.ok) {
    const payload = await response.json().catch(() => ({}));
    const retryAfter = response.headers.get("Retry-After");
    throw new ApiError(
      payload.message || payload.detail || `API error ${response.status}`,
      response.status,
      payload.error || "API_ERROR",
      retryAfter ? Number(retryAfter) : null,
      payload.quota || null,
    );
  }
  return response.json() as Promise<T>;
}

export const api = {
  health: (signal?: AbortSignal) => request<Health>("/api/v1/health", signal),
  watchlist: (signal?: AbortSignal) => request<WatchlistItem[]>("/api/v1/watchlist", signal),
  quota: (signal?: AbortSignal) => request<Quota>("/api/v1/quota", signal),
  /** Cache-first dashboard payload (0 credits). refresh=true runs the
   * budgeted background scanner rotation (run/daily caps server-side). */
  overview: (refresh = false, signal?: AbortSignal) =>
    request<Overview>(`/api/v1/overview${refresh ? "?refresh=true" : ""}`, signal),
  opportunities: (refresh = false, signal?: AbortSignal) =>
    request<Opportunities>(
      `/api/v1/opportunities${refresh ? "?refresh=true" : ""}`, signal),
  assetAnalysis: (symbol: string, assetClass: string, interval: string,
                  signal?: AbortSignal) =>
    request<AssetAnalysis>(
      `/api/v1/assets/${encodeURIComponent(symbol)}/analysis` +
      `?asset_class=${assetClass}&interval=${interval}&outputsize=250`,
      signal,
    ),
  /** Stored-candle analogs (0 credits). seed=true runs the budgeted
   * seeding pull first (1 credit daily, +1 for 4h), idempotent. */
  historyPatterns: (symbol: string, assetClass: string, window = 60,
                    seed = false, seed4h = false,
                    signal?: AbortSignal) =>
    request<HistoryPatterns>(
      `/api/v1/assets/${encodeURIComponent(symbol)}/history-patterns` +
      `?asset_class=${assetClass}&window=${window}` +
      `${seed ? "&seed=true" : ""}${seed4h ? "&seed_4h=true" : ""}`,
      signal,
    ),
  /** Seed daily history for the whole universe (<=12 credits, budgeted
   * + idempotent server-side; deferred targets are explicit). */
  seedHistory: (intervals = "1D", signal?: AbortSignal) =>
    request<SeedResult>(`/api/v1/history/seed?intervals=${intervals}`,
      signal),
  /** Simulated tracker performance (0 credits; scored from stored
   * candles on request). */
  performance: (signal?: AbortSignal) =>
    request<Performance>("/api/v1/performance", signal),
  /** Free public RSS news (0 provider credits; per-feed cache). */
  news: (refresh = false, signal?: AbortSignal) =>
    request<NewsPayload>(`/api/v1/news${refresh ? "?refresh=true" : ""}`,
      signal),
};
