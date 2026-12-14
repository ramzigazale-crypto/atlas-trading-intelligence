"use client";

/**
 * Phase 3 memory UI: Historical Patterns panel (per asset) and the
 * Performance section (simulated decision tracker).
 *
 * Honesty rules mirrored from the backend: analog aggregates are
 * observed samples with sample sizes (never probabilities), seeding
 * is an explicit budgeted action with its credit cost labelled (never
 * automatic), performance is simulated-only with insufficient-sample
 * warnings and no profitability claims.
 */

import { useCallback, useEffect, useRef, useState } from "react";
import {
  AlertTriangle, Database, Gauge, History, RefreshCw,
} from "lucide-react";
import {
  api, type AnalogReport, type HistoryPatterns, type Performance,
  type PerformanceAggregate, type SeedResult, type WatchlistItem,
} from "@/lib/api";
import { formatPct, formatPrice, formatTime } from "@/lib/format";

/* ---------------- Historical Patterns ---------------- */

export function HistoricalPatternsPanel({selected}: {
  selected: WatchlistItem;
}) {
  const [windowSize, setWindowSize] = useState(60);
  const [data, setData] = useState<HistoryPatterns | null>(null);
  const [loading, setLoading] = useState(false);
  const [seeding, setSeeding] = useState<string | null>(null);
  const [error, setError] = useState<Error | null>(null);
  const [seedNote, setSeedNote] = useState<string | null>(null);
  const abort = useRef<AbortController | null>(null);

  const load = useCallback(async (seed: boolean, seed4h: boolean) => {
    abort.current?.abort();
    const controller = new AbortController();
    abort.current = controller;
    if (seed) setSeeding(seed4h ? "asset4h" : "asset");
    else setLoading(true);
    try {
      const result = await api.historyPatterns(
        selected.symbol, selected.asset_class, windowSize,
        seed, seed4h, controller.signal);
      setData(result);
      setError(null);
      if (result.seed) setSeedNote(describeSeed(result.seed));
    } catch (err) {
      if ((err as Error).name !== "AbortError") setError(err as Error);
    } finally {
      if (!controller.signal.aborted) {
        setLoading(false);
        setSeeding(null);
      }
    }
  }, [selected, windowSize]);

  useEffect(() => {
    setData(null);
    setSeedNote(null);
    void load(false, false);
    return () => abort.current?.abort();
  }, [load]);

  const seedAll = useCallback(async () => {
    setSeeding("all");
    try {
      const result = await api.seedHistory("1D");
      setSeedNote(describeSeed(result));
      await load(false, false);
    } catch (err) {
      setError(err as Error);
    } finally {
      setSeeding(null);
    }
  }, [load]);

  const daily = data?.daily;
  return (
    <section className="panel dashboardSection" id="history">
      <div className="panelHeader">
        <div>
          <div className="panelEyebrow">
            HISTORICAL PATTERNS · STORED CANDLES · OBSERVED SAMPLES
          </div>
          <h2>Historical patterns — {selected.symbol}</h2>
        </div>
        <div className="sectionMeta">
          {data && (
            <span className="scanMeta">
              {data.credits_spent} credits · stored{" "}
              {Object.entries(data.stored_intervals)
                .map(([tf, n]) => `${tf}:${n}`).join(" ") || "none"} ·
              seed budget {data.seed_budget.daily_used_credits}/
              {data.seed_budget.daily_budget_credits} today
            </span>
          )}
          <History size={17} />
        </div>
      </div>

      <div className="memoryToolbar">
        <div className="timeframes" role="tablist" aria-label="Analog window">
          {[20, 60].map(size => (
            <button key={size} role="tab" aria-selected={windowSize === size}
              className={windowSize === size ? "tfActive" : ""}
              onClick={() => setWindowSize(size)}>
              {size} candles
            </button>
          ))}
        </div>
        <button className="retryButton" disabled={seeding != null}
          onClick={() => void load(true, false)}
          title="One outputsize=5000 daily pull for this asset">
          <Database size={13} />
          {seeding === "asset" ? "Seeding…" :
            `Seed ${selected.symbol} daily history (1 credit)`}
        </button>
        <button className="retryButton" disabled={seeding != null}
          onClick={() => void load(true, true)}
          title="Daily + 4h pulls for this asset">
          <Database size={13} />
          {seeding === "asset4h" ? "Seeding…" : "Seed daily + 4h (2 credits)"}
        </button>
        <button className="retryButton" disabled={seeding != null}
          onClick={() => void seedAll()}
          title="Budgeted + idempotent; deferred assets are listed">
          <Database size={13} />
          {seeding === "all" ? "Seeding…" :
            "Seed all assets daily (≤12 credits)"}
        </button>
      </div>
      {seedNote && <div className="memoryNote" role="status">{seedNote}</div>}
      {error && (
        <div className="memoryNote errorNote" role="alert">
          <AlertTriangle size={14} /> {error.message}
          <button className="retryButton" onClick={() => void load(false, false)}>
            <RefreshCw size={13} /> Retry
          </button>
        </div>
      )}

      {loading && !data ? (
        <div className="sectionEmpty">
          <div className="loader" />
          <b>Matching stored history</b>
          <span>Store-only request — no provider credits spent.</span>
        </div>
      ) : daily ? (
        <>
          <AnalogBlock report={daily} title="Daily analogs" />
          {data?.four_hour && data.four_hour.stored_candles > 0 && (
            <AnalogBlock report={data.four_hour} title="4h analogs" />
          )}
          <p className="memoryCaveat">{daily.caveat}</p>
        </>
      ) : (
        <div className="sectionEmpty">
          <History size={22} />
          <b>No historical data yet</b>
          <span>Seed daily history above (1 credit per asset) or open
            analyses — fetched candles accumulate in the store.</span>
        </div>
      )}
    </section>
  );
}

function describeSeed(seed: SeedResult): string {
  const parts = [
    `Seed spent ${seed.credits_spent} credit(s)`,
    seed.seeded.length
      ? `seeded ${seed.seeded.map(s =>
          `${s.target} (${s.candles_stored_total} stored)`).join(", ")}`
      : null,
    seed.skipped.length
      ? `skipped ${seed.skipped.map(s => s.target).join(", ")} (already seeded <7 days)`
      : null,
    seed.deferred.length
      ? `deferred ${seed.deferred.join(", ")} (${(seed.deferred_reason ?? "").replaceAll("_", " ")}) — retry in a later minute`
      : null,
    seed.errors.length
      ? `errors: ${seed.errors.map(e => `${e.target} ${e.code}`).join(", ")}`
      : null,
  ].filter(Boolean);
  return parts.join(" · ");
}

function AnalogBlock({report, title}: {report: AnalogReport; title: string}) {
  if (report.status !== "ok") {
    return (
      <div className="sectionEmpty">
        <Database size={22} />
        <b>{title}: insufficient stored history</b>
        <span>{report.note}</span>
        <span>
          Stored {report.interval} candles: {report.stored_candles}
          {report.latest_at && <> · latest {formatTime(report.latest_at)}</>}
        </span>
      </div>
    );
  }
  const current = report.current_window;
  return (
    <div className="analogBlock">
      <h3>
        {title} · {report.window}-candle window ·{" "}
        {report.comparable_windows} comparable windows ·{" "}
        {report.stored_candles} stored candles
      </h3>
      {current && (
        <p className="analogCurrent">
          Current window {formatTime(current.start_at)} →{" "}
          {formatTime(current.end_at)} · return {formatPct(current.return_pct)} ·
          ATR {current.atr_pct.toFixed(2)}% · RSI {current.rsi ?? "—"} ·{" "}
          {current.structure} · close {formatPrice(current.end_close)}
        </p>
      )}
      <div className="aggregateGrid">
        {["5", "10", "20"].map(horizon => {
          const agg = report.aggregate[horizon];
          return (
            <div className="metricCard" key={horizon}>
              <div className="metricTop">
                <span>FORWARD {horizon} CANDLES</span>
              </div>
              <b className={(agg?.median_return_pct ?? 0) >= 0
                ? "pctUp" : "pctDown"}>
                {agg?.sample_size
                  ? formatPct(agg.median_return_pct) : "—"}
              </b>
              <small>
                median observed return · n={agg?.sample_size ?? 0}
                {agg?.sample_size ? (
                  <> · {agg.pct_positive}% positive · median MFE{" "}
                    {formatPct(agg.median_mfe_pct)} · median MAE{" "}
                    {formatPct(agg.median_mae_pct)}</>
                ) : " · no forward data"}
              </small>
              <small className="proxyNote">
                observed sample — not a probability
              </small>
            </div>
          );
        })}
      </div>
      <div className="tableWrap">
        <table className="memoryTable">
          <thead>
            <tr>
              <th>Analog window end</th><th>Similarity</th>
              <th>Window return</th><th>ATR%</th><th>RSI</th>
              <th>Structure</th><th>Fwd 5</th><th>Fwd 10</th>
              <th>Fwd 20</th><th>Important differences</th>
            </tr>
          </thead>
          <tbody>
            {report.matches.map((match, i) => (
              <tr key={i}>
                <td>{new Date(match.window_end_at).toLocaleDateString()}</td>
                <td>{match.similarity.toFixed(2)}</td>
                <td>{formatPct(match.window_return_pct)}</td>
                <td>{match.atr_pct.toFixed(2)}</td>
                <td>{match.rsi ?? "—"}</td>
                <td>{match.structure}</td>
                {["5", "10", "20"].map(h => (
                  <td key={h}>
                    {match.forward[h]
                      ? formatPct(match.forward[h]!.return_pct) : "—"}
                  </td>
                ))}
                <td className="diffCell">
                  {match.differences.join("; ") || "none flagged"}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      {report.seasonal.length > 0 && (
        <p className="analogCurrent">
          <b>Same calendar window, prior years:</b>{" "}
          {report.seasonal.map(row => (
            <span key={row.year}>
              {row.year}: window {formatPct(row.window_return_pct)},
              fwd20 {row.forward_20
                ? formatPct(row.forward_20.return_pct) : "—"}{" · "}
            </span>
          ))}
        </p>
      )}
      <p className="memoryCaveat">
        Similarity = {report.similarity_formula}. {report.note}
      </p>
    </div>
  );
}

/* ---------------- Performance ---------------- */

export function PerformanceSection() {
  const [data, setData] = useState<Performance | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<Error | null>(null);

  const load = useCallback(async () => {
    setLoading(true);
    try {
      setData(await api.performance());
      setError(null);
    } catch (err) {
      setError(err as Error);
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => { void load(); }, [load]);

  const summary = data?.summary;
  return (
    <section className="panel dashboardSection" id="performance">
      <div className="panelHeader">
        <div>
          <div className="panelEyebrow">
            DECISION TRACKER · SIMULATED OUTCOMES ONLY
          </div>
          <h2>Performance</h2>
        </div>
        <div className="sectionMeta">
          {data && (
            <span className="scanMeta">
              {data.credits_spent} credits · actual trades recorded:{" "}
              {data.actual.recorded}
            </span>
          )}
          <Gauge size={17} />
        </div>
      </div>

      {loading && !data ? (
        <div className="sectionEmpty">
          <div className="loader" />
          <b>Loading tracker</b>
          <span>Scoring uses stored candles only — 0 credits.</span>
        </div>
      ) : error && !data ? (
        <div className="sectionEmpty errorState">
          <AlertTriangle size={22} />
          <b>Performance unavailable</b>
          <span>{error.message}</span>
          <button className="retryButton" onClick={() => void load()}>
            <RefreshCw size={13} /> Retry
          </button>
        </div>
      ) : data && summary ? (
        <>
          {data.warnings.map((warning, i) => (
            <div className="memoryNote" role="status" key={i}>
              <AlertTriangle size={14} /> {warning}
            </div>
          ))}
          <div className="metricGrid overviewGrid">
            <SummaryCard label="RECORDED / OPEN / CLOSED"
              value={`${summary.total_recorded} / ${summary.open} / ${summary.closed}`}
              detail={`${summary.not_scored} not scored · ${summary.expired_no_entry} expired (no entry)`} />
            <SummaryCard label="DIRECTIONAL ACCURACY (SIMULATED)"
              value={summary.directional_accuracy_pct != null
                ? `${summary.directional_accuracy_pct}%` : "—"}
              detail={`n=${summary.directional_sample} closed activated · realized R > 0 after ${data.cost_assumption_pct}% cost`} />
            <SummaryCard label="AVG / MEDIAN REALIZED R"
              value={`${fmt(summary.avg_realized_r)} / ${fmt(summary.median_realized_r)}`}
              detail={`planned net R:R (TP1) avg ${fmt(summary.avg_planned_net_rr_tp1)}`} />
            <SummaryCard label="TARGET / STOP / EXPIRED"
              value={`${summary.target} / ${summary.stop} / ${summary.expired}`}
              detail={`TP1 ${fmtPct(summary.tp1_hit_rate_pct)} · TP2 ${fmtPct(summary.tp2_hit_rate_pct)} · TP3 ${fmtPct(summary.tp3_hit_rate_pct)} · SL ${fmtPct(summary.sl_hit_rate_pct)} (n=${summary.closed})`} />
            <SummaryCard label="AVG MFE / MAE (R)"
              value={`${fmt(summary.avg_mfe_r)} / ${fmt(summary.avg_mae_r)}`}
              detail="over activated period until simulated exit" />
            <SummaryCard label="ACTUAL TRADES"
              value={String(data.actual.recorded)}
              detail={data.actual.note} />
          </div>

          <BreakdownTable title="By decision (BUY vs SELL vs WAIT)"
            rows={data.by_decision.map(r => ({key: r.decision, ...r}))} />
          <BreakdownTable title="By asset"
            rows={data.by_asset.map(r => ({key: r.symbol, ...r}))} />
          <BreakdownTable title="By timeframe"
            rows={data.by_timeframe.map(r =>
              ({key: r.primary_timeframe, ...r}))} />
          <BreakdownTable title="By setup type"
            rows={data.by_setup.map(r => ({key: r.setup_type, ...r}))} />

          <h3 className="memorySubhead">Recent recorded decisions</h3>
          {data.recent_decisions.length === 0 ? (
            <div className="sectionEmpty">
              <Gauge size={22} />
              <b>No decisions recorded yet</b>
              <span>Open an asset analysis or refresh the scanner —
                every generated decision is recorded (simulated) and
                scored later from stored candles.</span>
            </div>
          ) : (
            <div className="tableWrap">
              <table className="memoryTable">
                <thead>
                  <tr>
                    <th>Asset</th><th>Decision</th><th>Setup</th>
                    <th>Source</th><th>Recorded</th><th>Evidence</th>
                    <th>Outcome</th><th>Realized R</th><th>MFE/MAE R</th>
                  </tr>
                </thead>
                <tbody>
                  {data.recent_decisions.map(d => (
                    <tr key={d.id}>
                      <td>{d.symbol}<small> {d.primary_timeframe ?? ""}</small></td>
                      <td>{d.decision}</td>
                      <td>{d.setup_type.replaceAll("_", " ")}</td>
                      <td>{d.source}{d.seen_count > 1
                        ? ` ×${d.seen_count}` : ""}</td>
                      <td>{formatTime(d.created_at)}</td>
                      <td>{d.evidence_score ?? "—"}/100</td>
                      <td>{d.outcome.replaceAll("_", " ")}</td>
                      <td>{fmt(d.realized_r)}</td>
                      <td>{fmt(d.mfe_r)} / {fmt(d.mae_r)}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
          <div className="sectionFoot">
            <span>
              Simulated setup outcomes after a {data.cost_assumption_pct}%
              round-trip cost assumption — not traded results, no
              profitability claim. {data.credits_note}
            </span>
            <button className="retryButton" onClick={() => void load()}
              disabled={loading}>
              <RefreshCw size={13} /> Re-score from stored candles
            </button>
          </div>
        </>
      ) : null}
    </section>
  );
}

function SummaryCard({label, value, detail}: {
  label: string; value: string; detail: string;
}) {
  return (
    <div className="metricCard">
      <div className="metricTop"><span>{label}</span></div>
      <b>{value}</b>
      <small>{detail}</small>
    </div>
  );
}

function BreakdownTable({title, rows}: {
  title: string;
  rows: (PerformanceAggregate & { key: string })[];
}) {
  if (rows.length === 0) return null;
  return (
    <>
      <h3 className="memorySubhead">{title}</h3>
      <div className="tableWrap">
        <table className="memoryTable">
          <thead>
            <tr>
              <th>Group</th><th>Recorded</th><th>Closed</th>
              <th>Accuracy</th><th>Avg R</th><th>TP1 rate</th>
              <th>SL rate</th><th>Sample</th>
            </tr>
          </thead>
          <tbody>
            {rows.map(row => (
              <tr key={row.key}>
                <td>{row.key.replaceAll("_", " ")}</td>
                <td>{row.total_recorded}</td>
                <td>{row.closed}</td>
                <td>{row.directional_accuracy_pct != null
                  ? `${row.directional_accuracy_pct}% (n=${row.directional_sample})`
                  : "—"}</td>
                <td>{fmt(row.avg_realized_r)}</td>
                <td>{fmtPct(row.tp1_hit_rate_pct)}</td>
                <td>{fmtPct(row.sl_hit_rate_pct)}</td>
                <td>{row.insufficient_sample
                  ? "insufficient (<10 closed)" : "ok"}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </>
  );
}

function fmt(value: number | null | undefined): string {
  return value == null ? "—" : value.toFixed(2);
}

function fmtPct(value: number | null | undefined): string {
  return value == null ? "—" : `${value}%`;
}

