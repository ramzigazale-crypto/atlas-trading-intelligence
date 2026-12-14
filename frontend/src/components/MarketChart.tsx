"use client";

import { useEffect, useRef } from "react";
import { createChart, ColorType, CandlestickSeries, type CandlestickData, type UTCTimestamp } from "lightweight-charts";
import type { Candle } from "@/lib/api";

export default function MarketChart({ candles }: { candles: Candle[] }) {
  const container = useRef<HTMLDivElement>(null);

  useEffect(() => {
    if (!container.current || candles.length === 0) return;
    const chart = createChart(container.current, {
      layout: { background: { type: ColorType.Solid, color: "#070b12" }, textColor: "#8b9bb0" },
      grid: { vertLines: { color: "#111c2b" }, horzLines: { color: "#111c2b" } },
      rightPriceScale: { borderColor: "#1c2a3c" },
      timeScale: { borderColor: "#1c2a3c", timeVisible: true, secondsVisible: false },
      width: container.current.clientWidth,
      height: 310,
      crosshair: { mode: 1 },
    });
    const series = chart.addSeries(CandlestickSeries, {
      upColor: "#20d6a0",
      downColor: "#ff5577",
      borderUpColor: "#20d6a0",
      borderDownColor: "#ff5577",
      wickUpColor: "#20d6a0",
      wickDownColor: "#ff5577",
    });
    const data: CandlestickData[] = candles.map((c) => ({
      time: Math.floor(new Date(c.datetime).getTime() / 1000) as UTCTimestamp,
      open: c.open, high: c.high, low: c.low, close: c.close,
    }));
    series.setData(data);
    chart.timeScale().fitContent();
    const observer = new ResizeObserver(() => {
      if (container.current) chart.applyOptions({ width: container.current.clientWidth });
    });
    observer.observe(container.current);
    return () => { observer.disconnect(); chart.remove(); };
  }, [candles]);

  return <div ref={container} className="chartCanvas" aria-label="Provider-sourced candlestick chart" />;
}
