"use client";

/**
 * Compact chart (Phase 2): candles + EMA20/50 + volume histogram +
 * structural price lines (entry zone / SL / TP / S/R / liquidity /
 * FVG / order-block zone edges).
 *
 * The chart instance is created once and updated in place — refreshes
 * replace series data and price lines without recreating/flickering
 * the chart or resetting the user's zoom. fitContent runs only when
 * seriesKey (symbol+timeframe) changes. Data is deduped and sorted by
 * time before setData (lightweight-charts throws otherwise).
 */

import { useEffect, useRef } from "react";
import {
  createChart, ColorType, CandlestickSeries, HistogramSeries, LineSeries,
  LineStyle,
  type CandlestickData, type HistogramData, type IChartApi, type IPriceLine,
  type ISeriesApi, type LineData, type UTCTimestamp,
} from "lightweight-charts";
import type { Candle } from "@/lib/api";

export type ChartLevel = {
  price: number;
  title: string;
  color: string;
  dashed?: boolean;
  axisLabel?: boolean;
};

type Props = {
  candles: Candle[];
  /** EMA series aligned 1:1 with candles (null during warmup). */
  ema20?: (number | null)[];
  ema50?: (number | null)[];
  levels?: ChartLevel[];
  /** Symbol+timeframe identity; changing it refits the time scale. */
  seriesKey: string;
};

function toTime(iso: string): UTCTimestamp {
  return Math.floor(new Date(iso).getTime() / 1000) as UTCTimestamp;
}

export default function MarketChart({
  candles, ema20 = [], ema50 = [], levels = [], seriesKey,
}: Props) {
  const container = useRef<HTMLDivElement>(null);
  const chartRef = useRef<IChartApi | null>(null);
  const candleSeries = useRef<ISeriesApi<"Candlestick"> | null>(null);
  const ema20Series = useRef<ISeriesApi<"Line"> | null>(null);
  const ema50Series = useRef<ISeriesApi<"Line"> | null>(null);
  const volumeSeries = useRef<ISeriesApi<"Histogram"> | null>(null);
  const priceLines = useRef<IPriceLine[]>([]);
  const lastSeriesKey = useRef<string | null>(null);

  // Create once.
  useEffect(() => {
    if (!container.current) return;
    const chart = createChart(container.current, {
      layout: {
        background: { type: ColorType.Solid, color: "#070b12" },
        textColor: "#8b9bb0",
      },
      grid: {
        vertLines: { color: "#111c2b" },
        horzLines: { color: "#111c2b" },
      },
      rightPriceScale: { borderColor: "#1c2a3c" },
      timeScale: {
        borderColor: "#1c2a3c", timeVisible: true, secondsVisible: false,
      },
      width: container.current.clientWidth,
      height: container.current.clientHeight || 340,
      crosshair: { mode: 1 },
    });
    const candlesSeries = chart.addSeries(CandlestickSeries, {
      upColor: "#20d6a0", downColor: "#ff5577",
      borderUpColor: "#20d6a0", borderDownColor: "#ff5577",
      wickUpColor: "#20d6a0", wickDownColor: "#ff5577",
    });
    candlesSeries.priceScale().applyOptions({
      scaleMargins: { top: 0.08, bottom: 0.2 },
    });
    const ema20S = chart.addSeries(LineSeries, {
      color: "#4de2d0", lineWidth: 1, priceLineVisible: false,
      lastValueVisible: false, crosshairMarkerVisible: false,
    });
    const ema50S = chart.addSeries(LineSeries, {
      color: "#e7b75d", lineWidth: 1, priceLineVisible: false,
      lastValueVisible: false, crosshairMarkerVisible: false,
    });
    const volumeS = chart.addSeries(HistogramSeries, {
      priceScaleId: "volume", priceLineVisible: false,
      lastValueVisible: false,
    });
    chart.priceScale("volume").applyOptions({
      scaleMargins: { top: 0.84, bottom: 0 },
    });
    chartRef.current = chart;
    candleSeries.current = candlesSeries;
    ema20Series.current = ema20S;
    ema50Series.current = ema50S;
    volumeSeries.current = volumeS;
    const observer = new ResizeObserver(() => {
      if (container.current) {
        chart.applyOptions({
          width: container.current.clientWidth,
          height: container.current.clientHeight || 340,
        });
      }
    });
    observer.observe(container.current);
    return () => {
      observer.disconnect();
      chart.remove();
      chartRef.current = null;
      candleSeries.current = null;
      priceLines.current = [];
      lastSeriesKey.current = null;
    };
  }, []);

  // Update in place on data/level changes.
  useEffect(() => {
    const chart = chartRef.current;
    const series = candleSeries.current;
    if (!chart || !series) return;
    const byTime = new Map<number, Candle>();
    for (const candle of candles) {
      if (![candle.open, candle.high, candle.low, candle.close]
        .every(Number.isFinite)) continue;
      byTime.set(toTime(candle.datetime), candle);
    }
    const sorted = [...byTime.entries()].sort((a, b) => a[0] - b[0]);
    const data: CandlestickData[] = sorted.map(([time, c]) => ({
      time: time as UTCTimestamp,
      open: c.open, high: c.high, low: c.low, close: c.close,
    }));
    series.setData(data);

    const emaData = (values: (number | null)[]): LineData[] => {
      const points = new Map<number, number>();
      candles.forEach((candle, index) => {
        const value = values[index];
        if (value != null && Number.isFinite(value)) {
          points.set(toTime(candle.datetime), value);
        }
      });
      return [...points.entries()].sort((a, b) => a[0] - b[0])
        .map(([time, value]) => ({ time: time as UTCTimestamp, value }));
    };
    ema20Series.current?.setData(emaData(ema20));
    ema50Series.current?.setData(emaData(ema50));

    const volume: HistogramData[] = sorted
      .filter(([, c]) => c.volume != null && Number.isFinite(c.volume))
      .map(([time, c]) => ({
        time: time as UTCTimestamp,
        value: c.volume as number,
        color: c.close >= c.open ? "#20d6a055" : "#ff557755",
      }));
    volumeSeries.current?.setData(volume);

    for (const line of priceLines.current) series.removePriceLine(line);
    priceLines.current = [];
    const seen = new Set<string>();
    for (const level of levels) {
      if (!Number.isFinite(level.price)) continue;
      const key = `${level.title}:${level.price}`;
      if (seen.has(key)) continue;
      seen.add(key);
      priceLines.current.push(series.createPriceLine({
        price: level.price,
        color: level.color,
        lineWidth: 1,
        lineStyle: level.dashed === false ? LineStyle.Solid
          : LineStyle.Dashed,
        axisLabelVisible: level.axisLabel !== false,
        title: level.title,
      }));
    }
    if (lastSeriesKey.current !== seriesKey) {
      lastSeriesKey.current = seriesKey;
      if (data.length) chart.timeScale().fitContent();
    }
  }, [candles, ema20, ema50, levels, seriesKey]);

  return (
    <div ref={container} className="chartCanvas"
      aria-label="Provider-sourced candlestick chart with EMA20/50, volume and structural levels" />
  );
}
