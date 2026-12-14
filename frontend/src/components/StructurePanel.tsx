"use client";

/** Structure / SMC detections table for the visible timeframe. */

import { Layers3 } from "lucide-react";
import type { StructureDetection } from "@/lib/api";
import { formatPrice } from "@/lib/format";

export default function StructurePanel({detections, timeframe}: {
  detections: StructureDetection[];
  timeframe: string;
}) {
  const shown = detections.slice(0, 14);
  return (
    <section className="panel structurePanel">
      <div className="panelHeader">
        <div><div className="panelEyebrow">MARKET STRUCTURE / SMC · {timeframe}</div><h2>Structure detections</h2></div>
        <span className="calculationTag"><Layers3 size={13}/> RULE-BASED · {detections.length} DETECTIONS</span>
      </div>
      {shown.length === 0 ? (
        <div className="comingSoon"><Layers3 size={20}/><b>No structure detections</b>
        <span>Nothing met the documented SMC rules on this timeframe, or data has not loaded. Ordinary moves are not labelled.</span></div>
      ) : (
        <div className="structureTable" role="table" aria-label="Structure detections">
          <div className="structureHead" role="row">
            <span>Type</span><span>Direction</span><span>Level / zone</span><span>Status</span><span>Invalidation</span>
          </div>
          {shown.map((d, i) => (
            <div className="structureRow" role="row" key={i}>
              <span className="structureType">{d.type.replaceAll("_", " ")}</span>
              <span className={`bias-${d.direction}`}>{d.direction}</span>
              <span>{d.zone ? `${formatPrice(d.zone.low)} – ${formatPrice(d.zone.high)}`
                : d.level != null ? formatPrice(d.level) : "—"}</span>
              <span>{d.status}</span>
              <span>{d.invalidation.price != null ? formatPrice(d.invalidation.price) : "—"}</span>
            </div>
          ))}
        </div>
      )}
    </section>
  );
}
