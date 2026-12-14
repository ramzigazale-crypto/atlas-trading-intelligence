const API_BASE = process.env.NEXT_PUBLIC_API_BASE_URL || "http://localhost:8000";

export type Health = {
  status: string;
  provider_configured: boolean;
  environment: string;
};

export type WatchlistItem = {
  symbol: string;
  asset_class: "stock" | "crypto";
  display_name: string;
};

export type Quote = {
  symbol: string;
  asset_class: "stock" | "crypto";
  price: number;
  currency?: string | null;
  timestamp: string;
  data_status: "live" | "delayed" | "stale" | "unavailable";
  provider: string;
};

export type Candle = {
  datetime: string;
  open: number;
  high: number;
  low: number;
  close: number;
  volume?: number | null;
};

export type CandleResponse = {
  symbol: string;
  asset_class: "stock" | "crypto";
  interval: string;
  candles: Candle[];
  data_status: string;
  provider: string;
};

export type Analysis = {
  symbol: string;
  asset_class: "stock" | "crypto";
  interval: string;
  candle_count: number;
  data_status: string;
  indicators: {
    ema_20?: number | null;
    ema_50?: number | null;
    ema_200?: number | null;
    rsi_14?: number | null;
    macd?: number | null;
    macd_signal?: number | null;
    atr_14?: number | null;
  };
  signal: {
    decision: "WAIT" | "BUY" | "SELL";
    confidence?: number | null;
    reason_code: string;
    explanation: string;
  };
  disclaimer: string;
};

async function request<T>(path: string): Promise<T> {
  const response = await fetch(`${API_BASE}${path}`, { cache: "no-store" });
  if (!response.ok) {
    const payload = await response.json().catch(() => ({}));
    throw new Error(payload.message || payload.detail || `API error ${response.status}`);
  }
  return response.json() as Promise<T>;
}

export const api = {
  health: () => request<Health>("/api/v1/health"),
  watchlist: () => request<WatchlistItem[]>("/api/v1/watchlist"),
  quote: (symbol: string, assetClass: string) =>
    request<Quote>(`/api/v1/quote?symbol=${encodeURIComponent(symbol)}&asset_class=${assetClass}`),
  candles: (symbol: string, assetClass: string, interval: string) =>
    request<CandleResponse>(`/api/v1/candles?symbol=${encodeURIComponent(symbol)}&asset_class=${assetClass}&interval=${interval}&outputsize=250`),
  analysis: (symbol: string, assetClass: string, interval: string) =>
    request<Analysis>(`/api/v1/analysis?symbol=${encodeURIComponent(symbol)}&asset_class=${assetClass}&interval=${interval}&outputsize=250`),
};
