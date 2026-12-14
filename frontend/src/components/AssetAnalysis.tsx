"use client";

/**
 * Asset Analysis section (Phase 2): compact chart (visible TFs only
 * 15m/1h/4h/1D; internal TFs stay in the engine) + Decision Center +
 * indicators + structure detections.
 *
 * Chart overlays: EMA20/50 series from the API, entry zone / SL / TP
 * lines, nearest key S/R, liquidity pool levels, and active FVG /
 * order-block zone edges as price lines. Volume histogram renders
 * when the provider series carries volume.
 */

import { useMemo } from "react";
import {
  AlertTriangle, Cpu, Database, RefreshCw,
} from "lucide-react";
import type { AssetAnalysis as Analysis, WatchlistItem } from "@/lib/api";
import MarketChart, { type ChartLevel } from "@/components/MarketChart";
import DecisionCenter from "@/components/DecisionCenter";
import StructurePanel from "@/components/StructurePanel";
import { HistoricalPatternsPanel } from "@/components/MemorySections";

export const VISIBLE_TIMEFRAMES = ["15m", "1h", "4h", "1D"];

type Props = {
  selected: WatchlistItem;
  timeframe: string;
  onTimeframe: (tf: string) => void;
  analysis: Analysis | null;
  loading: boolean;
  error: Error | null;
  onRetry: () => void;
};

function buildLevels(analysis: Analysis | null): ChartLevel[] {
  if (!analysis) return [];
  const levels: ChartLevel[] = [];
  const decision = analysis.decision_report;
  if (decision?.entry_zone) {
    levels.push({price: decision.entry_zone.low, title: "ENTRY", color: "#4de2d0", dashed: false});
    levels.push({price: decision.entry_zone.high, title: "ENTRY", color: "#4de2d0", dashed: false});
  }
  if (decision?.stop_loss != null) {
    levels.push({price: decision.stop_loss, title: "SL", color: "#ff5577", dashed: false});
  }
  decision?.take_profits.forEach((tp, i) =>
    levels.push({price: tp.price, title: `TP${i + 1}`, color: "#20d6a0", dashed: false}));

  const summary = analysis.multi_timeframe?.timeframes[analysis.interval];
  for (const level of (summary?.key_levels?.above ?? []).slice(0, 2)) {
    levels.push({price: level.price, title: "R", color: "#718198", axisLabel: false});
  }
  for (const level of (summary?.key_levels?.below ?? []).slice(0, 2)) {
    levels.push({price: level.price, title: "S", color: "#718198", axisLabel: false});
  }
  const buySide = summary?.structure_summary?.nearest_buy_side_liquidity;
  const sellSide = summary?.structure_summary?.nearest_sell_side_liquidity;
  if (buySide != null) {
    levels.push({price: buySide, title: "BSL", color: "#e7b75d", axisLabel: false});
  }
  if (sellSide != null) {
    levels.push({price: sellSide, title: "SSL", color: "#e7b75d", axisLabel: false});
  }
  // Active FVG / order-block zone edges (nearest few, no axis labels).
  const price = analysis.candles[analysis.candles.length - 1]?.close;
  const zones = (analysis.structure ?? [])
    .filter(d => (d.type === "fvg" || d.type === "order_block")
      && d.status === "active" && d.zone)
    .sort((a, b) => price == null ? 0
      : Math.abs(((a.zone!.low + a.zone!.high) / 2) - price)
        - Math.abs(((b.zone!.low + b.zone!.high) / 2) - price))
    .slice(0, 3);
  for (const zone of zones) {
    const color = zone.type === "fvg" ? "#9aafff" : "#c792ea";
    const title = zone.type === "fvg" ? "FVG" : "OB";
    levels.push({price: zone.zone!.low, title, color, axisLabel: false});
    levels.push({price: zone.zone!.high, title, color, axisLabel: false});
  }
  return levels.slice(0, 16);
}

export default function AssetAnalysisSection({
  selected, timeframe, onTimeframe, analysis, loading, error, onRetry,
}: Props) {
  const candles = analysis?.candles ?? [];
  const levels = useMemo(() => buildLevels(analysis), [analysis]);
  const ema20 = analysis?.indicator_series?.series.ema_20 ?? [];
  const ema50 = analysis?.indicator_series?.series.ema_50 ?? [];
  const hasVolume = candles.some(c => c.volume != null);
  const decision = analysis?.decision_report ?? null;

  return (
    <section id="analysis" className="analysisSection">
      <div className="workspaceGrid">
        <section className="panel chartPanel">
          <div className="panelHeader">
            <div>
              <div className="panelEyebrow">
                ASSET ANALYSIS <span className="livePill">PROVIDER DATA</span>
              </div>
              <h2>{selected.symbol}
                <small> / {selected.asset_class.toUpperCase()} · {selected.display_name}</small>
              </h2>
            </div>
            <span className={`dataStateChip status-${analysis?.data_status ?? "unavailable"}`}>
              {analysis ? analysis.data_status : "no data"}
            </span>
          </div>
          <div className="chartToolbar">
            <div className="timeframes" role="tablist" aria-label="Chart timeframe">
              {VISIBLE_TIMEFRAMES.map(tf => (
                <button key={tf} role="tab" aria-selected={timeframe === tf}
                  className={timeframe === tf ? "tfActive" : ""}
                  onClick={() => onTimeframe(tf)}>{tf}</button>
              ))}
            </div>
            <span className="chartLegend">
              <i className="legendEma20" /> EMA20
              <i className="legendEma50" /> EMA50
              {hasVolume && <><i className="legendVolume" /> Volume</>}
            </span>
          </div>
          {loading && !analysis ? (
            <div className="emptyState">
              <div className="loader" />
              <b>Requesting provider data</b>
              <span>Waiting for verified candles and analysis…</span>
            </div>
          ) : error && !analysis ? (
            <div className="emptyState errorState">
              <AlertTriangle size={25} />
              <b>Market data unavailable</b>
              <span>{error.message}</span>
              <small>No sample data is displayed.</small>
              <button className="retryButton" onClick={onRetry}>
                <RefreshCw size={13} /> Retry
              </button>
            </div>
          ) : candles.length ? (
            <>
              <MarketChart candles={candles} ema20={ema20} ema50={ema50}
                levels={levels}
                seriesKey={`${selected.symbol}:${timeframe}`} />
              <div className="chartFoot">
                <span><i className="legendUp" /> Bullish candle</span>
                <span><i className="legendDown" /> Bearish candle</span>
                <span>
                  {candles.length} provider candles · entry/SL/TP + S/R +
                  liquidity + FVG/OB levels
                </span>
              </div>
            </>
          ) : (
            <div className="emptyState">
              <Database size={25} />
              <b>No verified candles</b>
              <span>Connect a market-data provider to populate this chart.</span>
            </div>
          )}
        </section>

        <DecisionCenter decision={decision} analysis={analysis} />
      </div>

      <section className="panel indicatorPanel">
        <div className="panelHeader">
          <div>
            <div className="panelEyebrow">COMPUTED FROM VERIFIED CANDLES</div>
            <h2>Technical indicators</h2>
          </div>
          <span className="calculationTag"><Cpu size={13} /> LOCAL CALCULATION</span>
        </div>
        <div className="indicatorGrid">
          <Indicator label="EMA 20" value={analysis?.indicators.ema_20} />
          <Indicator label="EMA 50" value={analysis?.indicators.ema_50} />
          <Indicator label="EMA 100" value={analysis?.indicators.ema_100} />
          <Indicator label="EMA 200" value={analysis?.indicators.ema_200} />
          <Indicator label="RSI 14" value={analysis?.indicators.rsi_14} />
          <Indicator label="MACD" value={analysis?.indicators.macd} />
          <Indicator label="ATR 14" value={analysis?.indicators.atr_14} />
          <Indicator label="VWAP" value={analysis?.indicators.vwap} />
          <Indicator label="ADX 14" value={analysis?.indicators.adx_14} />
          <Indicator label="REL VOLUME" value={analysis?.indicators.relative_volume} />
          <Indicator label="ROC 10 %" value={analysis?.indicators.roc_10_pct} />
          <Indicator label="ATR %ILE" value={analysis?.indicators.atr_percentile} />
        </div>
      </section>

      <StructurePanel detections={analysis?.structure ?? []} timeframe={timeframe} />
      <HistoricalPatternsPanel selected={selected} />
    </section>
  );
}

function Indicator({label, value}: {label: string, value: number | undefined | null}) {
  return (
    <div className="indicator">
      <span>{label}</span>
      <b>{value == null ? "—"
        : value.toLocaleString(undefined, {maximumFractionDigits: 4})}</b>
      <small>{value == null ? "Insufficient data" : "Computed"}</small>
    </div>
  );
}
