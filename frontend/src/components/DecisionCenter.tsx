"use client";

/** Decision Center panel (Phase 1): BUY/SELL/WAIT with gates, evidence
 * score (not a probability), checklist and independent reviewer. */

import { AlertTriangle, CircleDot, ShieldCheck, Sparkles } from "lucide-react";
import type { AssetAnalysis, DecisionReport } from "@/lib/api";
import { formatPrice, formatTime } from "@/lib/format";

export function DataRow({label, value}: {label: string, value: string}) {
  return <div className="dataRow"><span>{label}</span><b>{value}</b></div>;
}

export default function DecisionCenter({decision, analysis}: {
  decision: DecisionReport | null;
  analysis: AssetAnalysis | null;
}) {
  const meta = analysis?.analysis_meta;
  if (!decision) {
    return (
      <section className="panel signalPanel">
        <div className="panelHeader"><div><div className="panelEyebrow">DECISION CENTER</div><h2>Trade assessment</h2></div><div className="aiIcon"><Sparkles size={17}/></div></div>
        <div className="signalDecision"><div className="waitIcon"><CircleDot size={22}/></div><div><b>WAIT</b><span>AWAITING_DATA</span></div><span className="decisionBadge">NO TRADE</span></div>
        <p className="signalExplanation">A decision report appears after verified multi-timeframe data loads. No simulated prices or fabricated signals.</p>
        <div className="disciplineNote"><ShieldCheck size={15}/> Zone + confirmation + gates + reviewer required for BUY / SELL.</div>
      </section>
    );
  }
  const agreement = decision.timeframe_agreement;
  return (
    <section className="panel signalPanel decisionPanel">
      <div className="panelHeader"><div><div className="panelEyebrow">DECISION CENTER</div><h2>Trade assessment</h2></div><div className="aiIcon"><Sparkles size={17}/></div></div>
      <div className={`signalDecision decision-${decision.decision.toLowerCase()}`}>
        <div className="waitIcon"><CircleDot size={22}/></div>
        <div><b>{decision.decision}</b><span>{decision.reason_codes.join(" · ")}</span></div>
        <span className="decisionBadge">{decision.decision === "WAIT" ? "NO TRADE" : "SETUP CONFIRMED"}</span>
      </div>
      <p className="signalExplanation">{decision.explanation}</p>

      <div className="decisionMeta">
        <span>Bias <b>{decision.directional_bias}</b></span>
        <span>Setup <b>{decision.setup_type.replaceAll("_", " ")}</b> ({decision.setup_state})</span>
        <span>Regime <b>{decision.market_regime.replaceAll("_", " ")}</b></span>
      </div>

      <div className="evidenceScore">
        <div className="evidenceHead">
          <span>{decision.evidence_score_label}</span>
          <b>{decision.evidence_score}/100</b>
        </div>
        <div className="evidenceBar"><i style={{width: `${decision.evidence_score}%`}}/></div>
      </div>

      <div className="signalRows">
        <DataRow label="Preferred entry zone" value={decision.entry_zone
          ? `${formatPrice(decision.entry_zone.low)} – ${formatPrice(decision.entry_zone.high)}${decision.entry_zone.price_in_zone ? " (price in zone)" : ` (${decision.entry_zone.distance_atr} ATR away)`}`
          : "—"}/>
        {decision.entry_zone && <DataRow label="Zone source" value={decision.entry_zone.source}/>}
        <DataRow label="Stop loss (invalidation)" value={decision.stop_loss != null ? formatPrice(decision.stop_loss) : "—"}/>
        {decision.take_profits.map((tp, i) => (
          <DataRow key={i} label={`TP${i + 1} · ${tp.source}`}
            value={`${formatPrice(tp.price)}${tp.net_rr != null ? ` · net R:R ${tp.net_rr}` : ""}`}/>
        ))}
        <DataRow label={`Net R:R (TP1 / blended, ${decision.cost_assumption_pct}% cost)`}
          value={`${decision.net_rr_tp1 ?? "—"} / ${decision.net_rr_blended ?? "—"} (min ${decision.rr_threshold})`}/>
      </div>

      <div className="tfAgreement">
        <span className={`tfChip bias-${agreement.htf.bias}`}>HTF 1D/4h {agreement.htf.bias}</span>
        <span className={`tfChip bias-${agreement.intermediate.bias}`}>1h/30m {agreement.intermediate.bias}</span>
        <span className={`tfChip bias-${agreement.ltf.bias}`}>LTF 15m/5m/1m {agreement.ltf.bias}</span>
      </div>
      {agreement.conflicts.length > 0 && (
        <div className="conflictNote"><AlertTriangle size={13}/> {agreement.conflicts.join("; ")}</div>
      )}

      <div className="evidenceCols">
        <div>
          <h3>Evidence for</h3>
          <ul>{decision.evidence_for.slice(0, 5).map((item, i) => <li key={i}>{item}</li>)}</ul>
        </div>
        <div>
          <h3>Evidence against</h3>
          <ul>{decision.evidence_against.slice(0, 5).map((item, i) => <li key={i}>{item}</li>)}</ul>
        </div>
      </div>

      <div className="checklist">
        <h3>Confirmation checklist</h3>
        {decision.confirmation_checklist.map(item => (
          <div key={item.key} className={`checkItem ${item.met ? "met" : "unmet"}`}>
            <span>{item.met ? "✓" : "○"}</span>
            <div><b>{item.label}</b><small>{item.detail}</small></div>
          </div>
        ))}
      </div>

      {decision.news_risk && decision.news_risk.level === "high" && (
        <div className="conflictNote">
          <AlertTriangle size={13}/> News risk HIGH — {decision.news_risk.note}{" "}
          {decision.news_risk.items.map(item =>
            `[${item.source}] ${item.title}`).join("; ")}
        </div>
      )}

      {decision.wait_gates.length > 0 && (
        <div className="waitGates">
          <h3>Why WAIT</h3>
          {decision.wait_gates.map(gate => (
            <div key={gate.code} className="gateItem"><b>{gate.code}</b><span>{gate.detail}</span></div>
          ))}
        </div>
      )}

      <div className="reviewerBox">
        <div className="reviewerHead">
          <span>INDEPENDENT REVIEWER</span>
          <b className={`verdict-${decision.reviewer.verdict}`}>{decision.reviewer.verdict.toUpperCase()}</b>
        </div>
        <p><b>Strongest reason against:</b> {decision.reviewer.strongest_reason_against}</p>
      </div>

      <div className="invalidationBox">
        <h3>Invalidation</h3>
        <ul>{decision.invalidation_conditions.map((item, i) => <li key={i}>{item}</li>)}</ul>
      </div>

      <div className="freshnessGrid">
        {Object.entries(decision.data_freshness).map(([tf, info]) => (
          <span key={tf} className={`freshChip status-${info.data_status || "unavailable"}`}>
            {tf} {info.data_status || "?"} · {info.source}
          </span>
        ))}
      </div>
      {meta && (
        <div className="analysisMeta">
          Analysis depth {meta.depth} · {meta.credits_spent} credit{meta.credits_spent === 1 ? "" : "s"} spent
          {meta.derived_timeframes.length > 0 && <> · derived {meta.derived_timeframes.join("/")}</>}
          {meta.cached_timeframes.length > 0 && <> · cached {meta.cached_timeframes.join("/")}</>}
          {meta.missing_timeframes.length > 0 && <> · missing {meta.missing_timeframes.map(m => `${m.interval} (${m.reason})`).join(", ")}</>}
          <> · {formatTime(decision.analysis_timestamp)}</>
        </div>
      )}
      <div className="disciplineNote"><ShieldCheck size={15}/> Watch zones + confirmation only. No execution.</div>
    </section>
  );
}
