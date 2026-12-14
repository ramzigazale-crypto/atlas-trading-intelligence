"""Decision Center (Phase 1): BUY / SELL / WAIT with explicit gates.

Decision support only — no execution, no order placement. Entry is a
preferred/watch zone derived from structure (active FVG / order block /
support-resistance) or EMA20, stop beyond structural invalidation,
targets are structural levels first (liquidity pools, swing S/R, range
extremes) with ATR projections only filling gaps and labelled as such.

WAIT gates (any one forces WAIT, each with a reason code):
DATA_MISSING, DATA_STALE, QUOTA_EXHAUSTED_STALE, TF_CONFLICT_STRONG,
INSUFFICIENT_CONFIRMATION, RR_BELOW_THRESHOLD, SETUP_INVALIDATED,
REGIME_UNCLEAR, NO_SETUP, EVIDENCE_TOO_LOW, PRICE_NOT_IN_ZONE,
REVIEWER_REJECT, REVIEWER_DOWNGRADE.

Net R:R assumes a 0.10% round-trip cost (fees+spread+slippage) charged
against both reward and risk: net = (reward - cost) / (risk + cost),
cost = 0.001 x entry reference. Threshold: net R:R to TP1 >= 1.5.
Entry reference is the current price when price is inside the entry
zone, else the zone midpoint. Prices are rounded for display by
magnitude; no exchange tick size is assumed (documented limitation).

Evidence score 0-100 is a weighted sum of measurable component
families, each family capped so correlated indicators cannot stack:
timeframe alignment 25, structure 25, indicators/momentum 20,
volume 10, premium/discount location 10, confirmation 10.
It is an evidence score — NOT a win probability.

An independent reviewer pass then challenges the setup (false sweep,
fake breakout, invalid structure, weak FVG, timeframe conflict, late
entry/chasing, poor R:R, stale data, bad location, extreme
volatility). Verdict approve / downgrade / reject; downgrade or reject
forces WAIT. BUY/SELL requires zone + confirmation + all gates +
reviewer approval.
"""

from __future__ import annotations

from datetime import datetime

ROUND_TRIP_COST_PCT = 0.10
MIN_NET_RR_TP1 = 1.5
MIN_EVIDENCE_SCORE = 55
MAX_ENTRY_DISTANCE_ATR = 1.0
SCORE_WEIGHTS = {
    "timeframe_alignment": 25,
    "structure": 25,
    "indicators_momentum": 20,
    "volume": 10,
    "location": 10,
    "confirmation": 10,
}
SCORE_LABEL = "Evidence score — not a win probability"


def _decimals(price: float) -> int:
    if price >= 1000:
        return 2
    if price >= 10:
        return 3
    return 5


def _round_price(price: float | None) -> float | None:
    if price is None:
        return None
    return round(price, _decimals(abs(price)))


def net_rr(entry: float, stop: float, target: float,
           direction: str) -> float | None:
    """Net reward:risk after the documented round-trip cost."""
    cost = entry * ROUND_TRIP_COST_PCT / 100.0
    if direction == "long":
        risk, reward = entry - stop, target - entry
    else:
        risk, reward = stop - entry, entry - target
    if risk <= 0:
        return None
    return round((reward - cost) / (risk + cost), 2)


def _regime(snapshot: dict, bias: str) -> str:
    adx = snapshot.get("adx_14")
    percentile = snapshot.get("atr_percentile")
    alignment = snapshot.get("ema_alignment")
    if percentile is not None and percentile >= 90:
        return "volatile_expansion"
    if adx is not None and adx >= 25 and alignment in ("bullish", "bearish"):
        return f"trending_{'up' if alignment == 'bullish' else 'down'}"
    if percentile is not None and percentile <= 10 and (adx or 0) < 20:
        return "low_volatility_compression"
    if adx is not None and adx < 20:
        return "ranging"
    if adx is None and alignment == "mixed":
        return "unclear"
    if bias in ("bullish", "bearish"):
        return f"transitional_{bias}"
    return "unclear"


def _entry_zone(summaries: dict, direction: str, price: float,
                atr_value: float | None) -> dict | None:
    """Preferred entry zone from active structure, else S/R, else EMA20."""
    atr_value = atr_value or price * 0.01
    candidates = []
    for tf in ("15m", "1h", "30m", "5m"):
        summary = summaries.get(tf)
        if not summary:
            continue
        for detection in summary["_structure"]["detections"]:
            if detection["type"] not in ("fvg", "order_block"):
                continue
            if detection["direction"] != ("bullish" if direction == "long"
                                          else "bearish"):
                continue
            if detection["status"] != "active" or not detection["zone"]:
                continue
            zone = detection["zone"]
            if direction == "long":
                # Pullback zone at/below price, not far beneath it.
                if zone["high"] <= price + 0.5 * atr_value \
                        and zone["low"] >= price - 2.0 * atr_value:
                    candidates.append((abs(price - zone["high"]), tf, detection))
            else:
                if zone["low"] >= price - 0.5 * atr_value \
                        and zone["high"] <= price + 2.0 * atr_value:
                    candidates.append((abs(zone["low"] - price), tf, detection))
    if candidates:
        candidates.sort(key=lambda item: item[0])
        _, tf, detection = candidates[0]
        return {
            "low": detection["zone"]["low"], "high": detection["zone"]["high"],
            "source": f"{detection['type']} ({tf})",
            "invalidation_price": detection["invalidation"]["price"],
            "detection": detection,
        }
    # Nearest structural level on the pullback side.
    levels = []
    for tf in ("15m", "1h", "4h"):
        summary = summaries.get(tf)
        if not summary:
            continue
        side = "below" if direction == "long" else "above"
        for level in summary["key_levels"][side]:
            levels.append((abs(level["price"] - price), tf, level))
    if levels:
        levels.sort(key=lambda item: item[0])
        distance, tf, level = levels[0]
        if distance <= 2.0 * atr_value:
            half = 0.25 * atr_value
            return {
                "low": level["price"] - half, "high": level["price"] + half,
                "source": f"{level['kind']} level ({tf}, {level['source']})",
                "invalidation_price": level["price"],
                "detection": None,
            }
    summary = summaries.get("15m") or next(iter(summaries.values()), None)
    ema20 = summary["indicators"].get("ema_20") if summary else None
    if ema20:
        half = 0.25 * atr_value
        return {
            "low": ema20 - half, "high": ema20 + half,
            "source": "EMA20 pullback zone (15m)",
            "invalidation_price": ema20,
            "detection": None,
        }
    return None


def _targets(summaries: dict, direction: str, entry: float, stop: float,
             atr_value: float | None) -> list[dict]:
    """TP1-3: structural levels first, ATR projections fill gaps."""
    atr_value = atr_value or entry * 0.01
    risk = abs(entry - stop)
    candidates: list[tuple[float, str]] = []
    for tf in ("15m", "1h", "4h", "1D"):
        summary = summaries.get(tf)
        if not summary:
            continue
        side = "above" if direction == "long" else "below"
        for level in summary["key_levels"][side]:
            candidates.append((level["price"],
                               f"{level['kind']} ({tf}, {level['source']})"))
        pd = summary.get("premium_discount")
        if pd:
            extreme = pd["range_high"] if direction == "long" else pd["range_low"]
            candidates.append((extreme, f"dealing-range extreme ({tf})"))
    valid = []
    for price_level, source in candidates:
        beyond = price_level > entry if direction == "long" else price_level < entry
        if beyond and abs(price_level - entry) >= 0.5 * risk:
            valid.append((abs(price_level - entry), price_level, source))
    valid.sort()
    targets: list[dict] = []
    for _, price_level, source in valid:
        if any(abs(price_level - t["price"]) < 0.25 * atr_value
               for t in targets):
            continue
        targets.append({"price": _round_price(price_level), "source": source})
        if len(targets) == 3:
            break
    multiples = [1.5, 2.5, 3.5]
    while len(targets) < 3:
        multiple = multiples[len(targets)]
        projected = entry + multiple * risk if direction == "long" \
            else entry - multiple * risk
        targets.append({
            "price": _round_price(projected),
            "source": f"ATR/risk projection ({multiple}R, no structural "
                      "level found)",
        })
    targets.sort(key=lambda t: t["price"], reverse=(direction == "short"))
    return targets


def _evidence_score(summaries, synthesis, direction, price, entry_info,
                    atr_value) -> tuple[int, dict, list[str], list[str]]:
    bias_word = "bullish" if direction == "long" else "bearish"
    families = {name: 0 for name in SCORE_WEIGHTS}
    evidence_for: list[str] = []
    evidence_against: list[str] = []

    # Timeframe alignment (25): HTF 15 + intermediate 10.
    for group, points, label in (("htf", 15, "HTF"), ("intermediate", 10, "Intermediate")):
        group_bias = synthesis[group]["bias"]
        if group_bias == bias_word:
            families["timeframe_alignment"] += points
            evidence_for.append(f"{label} bias {group_bias} aligns with setup")
        elif group_bias == "neutral":
            families["timeframe_alignment"] += points // 3
            evidence_against.append(f"{label} bias neutral (no alignment)")
        elif group_bias == "missing":
            evidence_against.append(f"{label} data missing")
        else:
            evidence_against.append(f"{label} bias {group_bias} opposes setup")

    # Structure (25): trend 10 + aligned confirmation 10 + displacement 5.
    trends = [summaries[tf]["trend"] for tf in ("15m", "1h") if tf in summaries]
    if trends and all(t == bias_word for t in trends):
        families["structure"] += 10
        evidence_for.append("15m/1h structure trend aligns")
    elif any(t == bias_word for t in trends):
        families["structure"] += 5
    if synthesis["aligned_confirmations"]:
        families["structure"] += 10
        kinds = ", ".join(sorted({c["type"] for c in
                                  synthesis["aligned_confirmations"]}))
        evidence_for.append(f"Recent aligned confirmation: {kinds}")
    else:
        evidence_against.append("No recent aligned structure confirmation")
    displacement = any(
        d["type"] == "displacement" and d["direction"] == bias_word
        for tf in ("15m", "5m") if tf in summaries
        for d in summaries[tf]["_structure"]["detections"][:12])
    if displacement:
        families["structure"] += 5
        evidence_for.append("Recent displacement in setup direction")

    # Indicators/momentum (20): EMA alignment 8 + RSI zone 6 + MACD 6.
    ref = summaries.get("15m") or summaries.get("1h")
    if ref:
        snap = ref["indicators"]
        if snap.get("ema_alignment") == bias_word:
            families["indicators_momentum"] += 8
            evidence_for.append("EMA alignment supports direction")
        rsi = snap.get("rsi_14")
        if rsi is not None:
            healthy = 50 <= rsi <= 70 if direction == "long" else 30 <= rsi <= 50
            if healthy:
                families["indicators_momentum"] += 6
                evidence_for.append(f"RSI {rsi:.0f} in healthy momentum zone")
            else:
                evidence_against.append(f"RSI {rsi:.0f} outside healthy zone")
        hist = snap.get("macd_histogram")
        if hist is not None and ((hist > 0) == (direction == "long")):
            families["indicators_momentum"] += 6
            evidence_for.append("MACD histogram supports direction")

    # Volume (10).
    if ref:
        snap = ref["indicators"]
        rel = snap.get("relative_volume")
        share = snap.get("up_volume_share_pct" if direction == "long"
                         else "down_volume_share_pct")
        if rel is None:
            evidence_against.append("Volume data unavailable (family scored 0)")
        elif rel >= 1.2 and share is not None and share >= 55:
            families["volume"] += 10
            evidence_for.append(
                f"Relative volume {rel:.2f}x with {share:.0f}% "
                f"{'up' if direction == 'long' else 'down'}-volume")
        elif rel >= 0.9:
            families["volume"] += 5

    # Location (10): premium/discount.
    pd = (summaries.get("1h") or summaries.get("15m") or {}).get(
        "premium_discount")
    if pd:
        location = pd["location"]
        good = "discount" if direction == "long" else "premium"
        if location == good:
            families["location"] += 10
            evidence_for.append(
                f"Price in {location} ({pd['position_pct']:.0f}% of dealing range)")
        elif location == "equilibrium":
            families["location"] += 6
        else:
            evidence_against.append(
                f"Price in {location} ({pd['position_pct']:.0f}% of dealing "
                f"range) — poor location for a {direction}")

    # Confirmation (10): LTF bias 5 + entry proximity 5.
    if synthesis["ltf"]["bias"] == bias_word:
        families["confirmation"] += 5
        evidence_for.append("LTF bias aligns")
    if entry_info is not None and atr_value:
        distance = entry_info["distance_atr"]
        if distance <= 0.5:
            families["confirmation"] += 5
        elif distance <= 1.0:
            families["confirmation"] += 2
            evidence_against.append(
                f"Price {distance:.1f} ATR from entry zone")

    total = max(0, min(100, sum(families.values())))
    return total, families, evidence_for, evidence_against


def _reviewer(summaries, synthesis, direction, price, entry_info, stop,
              targets, entry_ref, atr_value, score, meta) -> dict:
    """Independent challenge pass. Returns verdict + checks + strongest
    reason against."""
    bias_word = "bullish" if direction == "long" else "bearish"
    checks = []

    def add(check, result, detail):
        checks.append({"check": check, "result": result, "detail": detail})

    # False sweep / fake breakout / invalid structure.
    confirmations = synthesis["aligned_confirmations"]
    sweep = next((c for c in confirmations
                  if c["type"] == "liquidity_sweep"), None)
    if sweep:
        has_follow = any(c["type"] in ("bos", "choch") for c in confirmations)
        if has_follow:
            add("false_sweep", "pass",
                "Sweep followed by aligned BOS/CHOCH confirmation")
        else:
            add("false_sweep", "warn",
                "Liquidity sweep without follow-through BOS/CHOCH yet — "
                "could be a genuine breakout, not a reversal")
    invalid_events = [
        tf for tf in ("15m", "1h") if tf in summaries
        and summaries[tf]["structure_summary"].get("last_event")
        and summaries[tf]["structure_summary"]["last_event"]["status"]
        == "invalidated"
        and summaries[tf]["structure_summary"]["last_event"]["direction"]
        == bias_word]
    if invalid_events:
        # Fail only when nothing aligned confirmed after the reclaimed
        # break; a later aligned confirmation supersedes it (warn).
        superseded = False
        for tf in invalid_events:
            event_at = summaries[tf]["structure_summary"]["last_event"]["detected_at"]
            if any(c["detected_at"] and event_at
                   and c["detected_at"] > event_at
                   for c in confirmations):
                superseded = True
        add("fake_breakout", "warn" if superseded else "fail",
            f"Last aligned structure break on {', '.join(invalid_events)} "
            "was reclaimed (invalidated) — fake breakout risk"
            + ("; later aligned confirmation supersedes it"
               if superseded else " realised with no later confirmation"))
    # Weak FVG entry.
    detection = (entry_info or {}).get("detection")
    if detection and detection["type"] == "fvg":
        gap_atr = detection["evidence"].get("gap_atr_multiple")
        if gap_atr is not None and gap_atr < 0.25:
            add("weak_fvg", "warn",
                f"Entry FVG gap only {gap_atr:.2f} ATR — weak imbalance")
        else:
            add("weak_fvg", "pass", "Entry FVG gap is meaningful vs ATR")
    # Timeframe conflict.
    if synthesis["conflicts"]:
        strong = synthesis["setup_state"] == "conflicting"
        add("tf_conflict", "fail" if strong else "warn",
            "; ".join(synthesis["conflicts"]))
    else:
        add("tf_conflict", "pass", "No timeframe-group conflict")
    # Late entry / chasing.
    ref = summaries.get("15m") or summaries.get("1h")
    if entry_info is not None:
        distance = entry_info["distance_atr"]
        if distance > 1.5:
            add("late_entry", "fail",
                f"Price {distance:.1f} ATR from entry zone — chasing")
        elif distance > 0.5:
            add("late_entry", "warn",
                f"Price {distance:.1f} ATR from entry zone — late entry risk")
        else:
            add("late_entry", "pass", "Price at/near entry zone")
    if ref:
        snap = ref["indicators"]
        rsi = snap.get("rsi_14")
        if rsi is not None and ((direction == "long" and rsi > 75)
                                or (direction == "short" and rsi < 25)):
            add("momentum_extreme", "warn",
                f"RSI {rsi:.0f} extreme against fresh {direction} entry")
        ema20, atr_ref = snap.get("ema_20"), snap.get("atr_14")
        if ema20 and atr_ref and abs(price - ema20) > 2.0 * atr_ref:
            add("extension", "warn",
                "Price >2 ATR from EMA20 — extended, mean-reversion risk")
        percentile = snap.get("atr_percentile")
        if percentile is not None and percentile >= 90:
            add("volatility", "warn",
                f"ATR at {percentile:.0f}th percentile — extreme volatility, "
                "stops likely to be hunted")
    # R:R.
    if targets and entry_ref is not None and stop is not None:
        rr1 = net_rr(entry_ref, stop, targets[0]["price"], direction)
        if rr1 is not None and rr1 < MIN_NET_RR_TP1:
            add("poor_rr", "fail",
                f"Net R:R to TP1 {rr1} below {MIN_NET_RR_TP1} threshold")
        elif rr1 is not None and rr1 < 2.0:
            add("poor_rr", "warn", f"Net R:R to TP1 {rr1} is thin")
        else:
            add("poor_rr", "pass", f"Net R:R to TP1 {rr1}")
    # Stale data.
    stale = [tf for tf, s in summaries.items()
             if s["data_status"] in ("stale", "unavailable")]
    delayed = [tf for tf, s in summaries.items()
               if s["data_status"] == "delayed"]
    if stale:
        add("stale_data", "fail",
            f"Stale/unavailable data on {', '.join(sorted(stale))}")
    elif delayed:
        add("stale_data", "warn",
            f"Delayed data on {', '.join(sorted(delayed))} "
            "(may be market-closed session data)")
    else:
        add("stale_data", "pass", "All timeframe data live")
    # Location.
    pd = (summaries.get("1h") or summaries.get("15m") or {}).get(
        "premium_discount")
    if pd:
        pct = pd["position_pct"]
        if (direction == "long" and pct > 85) or \
                (direction == "short" and pct < 15):
            add("location", "fail",
                f"{direction} at {pct:.0f}% of dealing range — "
                "buying premium / selling discount extreme")
        elif (direction == "long" and pd["location"] == "premium") or \
                (direction == "short" and pd["location"] == "discount"):
            add("location", "warn",
                f"{direction} from {pd['location']} "
                f"({pct:.0f}% of dealing range)")
    if score < MIN_EVIDENCE_SCORE:
        add("evidence", "warn",
            f"Evidence score {score} below {MIN_EVIDENCE_SCORE}")

    fails = [c for c in checks if c["result"] == "fail"]
    warns = [c for c in checks if c["result"] == "warn"]
    if fails:
        verdict = "reject"
        strongest = fails[0]["detail"]
    elif len(warns) >= 2:
        verdict = "downgrade"
        strongest = warns[0]["detail"]
    else:
        verdict = "approve"
        strongest = (warns[0]["detail"] if warns else
                     "No major objection found; residual risk is normal "
                     "market risk and rule-based detection limits.")
    return {"verdict": verdict, "checks": checks,
            "strongest_reason_against": strongest}


def build_decision(*, symbol: str, asset_class: str, visible_interval: str,
                   multi: dict, now: datetime) -> dict:
    summaries = multi["timeframes"]
    synthesis = multi["synthesis"]
    meta = multi["meta"]
    visible = summaries.get(visible_interval)
    price = visible["price"] if visible else 0.0
    ref = summaries.get("15m") or visible
    atr_value = ref["indicators"].get("atr_14") if ref else None
    overall_bias = synthesis["overall_bias"]
    direction = ("long" if overall_bias == "bullish"
                 else "short" if overall_bias == "bearish" else None)

    regime_snapshot = (summaries.get("1h") or ref or {}).get("indicators", {})
    regime = _regime(regime_snapshot, overall_bias)

    setup_type = "none"
    if direction:
        kinds = [c["type"] for c in synthesis["aligned_confirmations"]]
        if "liquidity_sweep" in kinds:
            setup_type = "liquidity_sweep_reversal"
        elif "choch" in kinds:
            setup_type = "choch_reversal"
        elif "bos" in kinds:
            setup_type = "bos_continuation"
        elif "order_block" in kinds:
            setup_type = "order_block_retest"
        elif "fvg" in kinds:
            setup_type = "fvg_retest"
        elif synthesis["htf"]["bias"] == overall_bias:
            setup_type = "trend_continuation_developing"

    entry_info = None
    entry_ref = stop = None
    targets: list[dict] = []
    if direction and price:
        zone = _entry_zone(summaries, direction, price, atr_value)
        if zone:
            in_zone = zone["low"] <= price <= zone["high"]
            entry_ref = price if in_zone else (zone["low"] + zone["high"]) / 2.0
            distance = 0.0 if in_zone else min(
                abs(price - zone["low"]), abs(price - zone["high"]))
            entry_info = {
                **zone, "in_zone": in_zone,
                "distance_atr": (round(distance / atr_value, 2)
                                 if atr_value else 0.0),
            }
            buffer = 0.1 * (atr_value or entry_ref * 0.01)
            if direction == "long":
                stop = min(zone["low"],
                           zone["invalidation_price"] or zone["low"]) - buffer
                if entry_ref - stop < 0.3 * (atr_value or 0):
                    stop = entry_ref - 1.2 * (atr_value or entry_ref * 0.01)
            else:
                stop = max(zone["high"],
                           zone["invalidation_price"] or zone["high"]) + buffer
                if stop - entry_ref < 0.3 * (atr_value or 0):
                    stop = entry_ref + 1.2 * (atr_value or entry_ref * 0.01)
            targets = _targets(summaries, direction, entry_ref, stop, atr_value)
            for target in targets:
                target["net_rr"] = net_rr(entry_ref, stop, target["price"],
                                          direction)

    if direction:
        score, families, evidence_for, evidence_against = _evidence_score(
            summaries, synthesis, direction, price, entry_info, atr_value)
    else:
        score, families = 0, {name: 0 for name in SCORE_WEIGHTS}
        evidence_for = []
        evidence_against = ["Overall multi-timeframe bias is neutral"]

    reviewer = (_reviewer(summaries, synthesis, direction, price, entry_info,
                          stop, targets, entry_ref, atr_value, score, meta)
                if direction else {
                    "verdict": "reject",
                    "checks": [{"check": "direction", "result": "fail",
                                "detail": "No directional bias to review"}],
                    "strongest_reason_against":
                        "No directional bias — nothing to approve.",
                })

    # ---- WAIT gates -------------------------------------------------------
    gates: list[dict] = []

    def gate(code, detail):
        gates.append({"code": code, "detail": detail})

    htf_available = [tf for tf in ("1D", "4h") if tf in summaries]
    if not htf_available or visible is None or visible["candle_count"] < 50:
        gate("DATA_MISSING",
             "Critical timeframe data missing (HTF or visible series "
             "too short)")
    stale_critical = [tf for tf in (visible_interval, *htf_available)
                      if tf in summaries
                      and summaries[tf]["data_status"] in ("stale", "unavailable")]
    if stale_critical:
        gate("DATA_STALE",
             f"Stale/unavailable critical data: {', '.join(stale_critical)}")
    if meta.get("quota_exhausted") and any(
            s["source"] == "cached_stale" for s in summaries.values()):
        gate("QUOTA_EXHAUSTED_STALE",
             "Quota exhausted and analysis relies on stale cached series")
    if synthesis["setup_state"] == "conflicting":
        gate("TF_CONFLICT_STRONG",
             "Strong timeframe conflict: " + "; ".join(synthesis["conflicts"]))
    if direction is None or setup_type == "none":
        gate("NO_SETUP", "No directional setup identified")
    elif not synthesis["aligned_confirmations"] \
            or synthesis["setup_state"] != "confirmed":
        gate("INSUFFICIENT_CONFIRMATION",
             f"Setup state '{synthesis['setup_state']}': needs HTF + "
             "intermediate alignment and a recent aligned LTF "
             "confirmation event")
    if targets and targets[0].get("net_rr") is not None \
            and targets[0]["net_rr"] < MIN_NET_RR_TP1:
        gate("RR_BELOW_THRESHOLD",
             f"Net R:R to TP1 {targets[0]['net_rr']} < {MIN_NET_RR_TP1} "
             f"after {ROUND_TRIP_COST_PCT}% round-trip cost")
    if direction and stop is not None and price:
        beyond_stop = price <= stop if direction == "long" else price >= stop
        if beyond_stop:
            gate("SETUP_INVALIDATED",
                 "Price already beyond structural invalidation/stop")
    if direction:
        bias_word = "bullish" if direction == "long" else "bearish"
        for tf in ("15m", "1h"):
            summary = summaries.get(tf)
            if not summary:
                continue
            last_event = summary["structure_summary"].get("last_event")
            if (last_event and last_event["status"] == "invalidated"
                    and last_event["direction"] == bias_word
                    and not any(
                        c["detected_at"] and last_event["detected_at"]
                        and c["detected_at"] > last_event["detected_at"]
                        for c in synthesis["aligned_confirmations"])):
                gate("SETUP_INVALIDATED",
                     f"Aligned {last_event['type'].upper()} on {tf} was "
                     "reclaimed/invalidated with no later confirmation")
                break
    if regime == "unclear":
        gate("REGIME_UNCLEAR",
             "Market regime unclear (no trend strength, mixed alignment)")
    if direction and score < MIN_EVIDENCE_SCORE:
        gate("EVIDENCE_TOO_LOW",
             f"Evidence score {score} < {MIN_EVIDENCE_SCORE}")
    if entry_info and entry_info["distance_atr"] > MAX_ENTRY_DISTANCE_ATR:
        gate("PRICE_NOT_IN_ZONE",
             f"Price {entry_info['distance_atr']} ATR from preferred entry "
             "zone — wait for pullback, do not chase")
    if reviewer["verdict"] == "reject" and direction:
        gate("REVIEWER_REJECT", reviewer["strongest_reason_against"])
    elif reviewer["verdict"] == "downgrade":
        gate("REVIEWER_DOWNGRADE", reviewer["strongest_reason_against"])

    decision = "WAIT"
    if direction and not gates:
        decision = "BUY" if direction == "long" else "SELL"

    # ---- Confirmation checklist ------------------------------------------
    checklist = [
        {"key": "htf_aligned", "label": "HTF (1D/4h) bias aligned",
         "met": synthesis["htf"]["bias"] == overall_bias and direction is not None,
         "detail": f"HTF {synthesis['htf']['bias']}"},
        {"key": "intermediate_aligned",
         "label": "Intermediate (1h/30m) bias aligned",
         "met": synthesis["intermediate"]["bias"] == overall_bias
         and direction is not None,
         "detail": f"Intermediate {synthesis['intermediate']['bias']}"},
        {"key": "ltf_confirmation",
         "label": "Recent aligned LTF confirmation event",
         "met": bool(synthesis["aligned_confirmations"]),
         "detail": (", ".join(sorted({c['type'] + ' ' + c['timeframe']
                                       for c in synthesis['aligned_confirmations']}))
                    or "none in last 20 LTF candles")},
        {"key": "price_in_zone", "label": "Price in/near entry zone",
         "met": bool(entry_info and entry_info["distance_atr"] <= 0.5),
         "detail": (f"{entry_info['distance_atr']} ATR from zone"
                    if entry_info else "no entry zone")},
        {"key": "rr_threshold", "label": f"Net R:R to TP1 >= {MIN_NET_RR_TP1}",
         "met": bool(targets and (targets[0].get("net_rr") or 0)
                     >= MIN_NET_RR_TP1),
         "detail": (f"net R:R {targets[0].get('net_rr')}" if targets
                    else "no targets")},
        {"key": "data_fresh", "label": "Critical data fresh",
         "met": not stale_critical,
         "detail": ("stale: " + ", ".join(stale_critical))
         if stale_critical else "live/delayed session data"},
        {"key": "reviewer", "label": "Independent reviewer approves",
         "met": reviewer["verdict"] == "approve",
         "detail": reviewer["verdict"]},
    ]

    invalidation_conditions = []
    if stop is not None:
        invalidation_conditions.append(
            f"Close {'below' if direction == 'long' else 'above'} "
            f"{_round_price(stop)} (structural stop) invalidates the setup")
    if entry_info and entry_info.get("invalidation_price"):
        invalidation_conditions.append(
            f"Entry-zone source invalidated at "
            f"{_round_price(entry_info['invalidation_price'])}")
    invalidation_conditions.append(
        "HTF bias flipping against the setup invalidates the thesis")
    invalidation_conditions.append(
        "Aligned confirmation event being reclaimed/invalidated "
        "cancels the setup")

    blended_rr = None
    if targets:
        rrs = [t["net_rr"] for t in targets if t.get("net_rr") is not None]
        blended_rr = round(sum(rrs) / len(rrs), 2) if rrs else None

    explanation = (
        f"{decision}: {overall_bias} bias, setup {setup_type}, regime "
        f"{regime}, evidence score {score}/100. "
        + ("All gates and reviewer passed."
           if decision != "WAIT" else
           "WAIT gates: " + "; ".join(g["code"] for g in gates) + ".")
    )

    return {
        "decision": decision,
        "directional_bias": overall_bias,
        "direction": direction,
        "setup_type": setup_type,
        "setup_state": synthesis["setup_state"],
        "market_regime": regime,
        "current_price": _round_price(price) if price else None,
        "entry_zone": ({
            "low": _round_price(entry_info["low"]),
            "high": _round_price(entry_info["high"]),
            "source": entry_info["source"],
            "price_in_zone": entry_info["in_zone"],
            "distance_atr": entry_info["distance_atr"],
        } if entry_info else None),
        "entry_reference": _round_price(entry_ref),
        "stop_loss": _round_price(stop),
        "take_profits": targets,
        "net_rr_tp1": targets[0].get("net_rr") if targets else None,
        "net_rr_blended": blended_rr,
        "cost_assumption_pct": ROUND_TRIP_COST_PCT,
        "rr_threshold": MIN_NET_RR_TP1,
        "evidence_score": score,
        "evidence_score_label": SCORE_LABEL,
        "evidence_families": families,
        "evidence_weights": SCORE_WEIGHTS,
        "evidence_for": evidence_for,
        "evidence_against": evidence_against,
        "confirmation_checklist": checklist,
        "confirmation_requirements": [
            item["label"] for item in checklist if not item["met"]],
        "invalidation_conditions": invalidation_conditions,
        "wait_gates": gates,
        "reason_codes": ([g["code"] for g in gates] if gates
                         else ["SETUP_CONFIRMED"]),
        "reviewer": reviewer,
        "relevant_timeframes": sorted(summaries.keys(),
                                      key=lambda tf: ["1m", "5m", "15m", "30m",
                                                      "1h", "4h", "1D"].index(tf)),
        "timeframe_agreement": {
            "htf": synthesis["htf"], "intermediate": synthesis["intermediate"],
            "ltf": synthesis["ltf"], "conflicts": synthesis["conflicts"],
        },
        "data_freshness": {
            tf: {"data_status": s["data_status"], "source": s["source"],
                 "last_candle_at": s["last_candle_at"]}
            for tf, s in summaries.items()
        },
        "analysis_timestamp": now,
        "explanation": explanation,
    }
