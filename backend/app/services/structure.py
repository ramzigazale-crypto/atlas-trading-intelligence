"""Rule-based market structure / SMC detection (Phase 1).

Every detection is produced by an explicit, documented rule below and
carries: type, direction, level and/or zone, timeframe, detected_at (the
candle time that completed the pattern), invalidation (price + condition),
status (active / mitigated / invalidated / swept / broken where
applicable) and evidence details. Ordinary price movement that does not
meet a rule is NOT labelled with SMC terminology.

Rules:
- Swing high/low: strict fractal — high (low) strictly greater (less)
  than `strength` candles on each side (default strength 2). A swing is
  only *known* `strength` candles after it prints; detections never use
  a swing before its confirmation candle (no lookahead).
- BOS / CHOCH: a candle CLOSE beyond the most recent confirmed,
  not-yet-broken swing high/low. If the prevailing structure trend
  (from the swing sequence / previous break) was opposite, it is a
  CHOCH (change of character); otherwise a BOS (continuation). Wick-only
  breaks are not BOS/CHOCH — they are sweep candidates. A break is
  invalidated if a later candle closes back through the broken level.
- Equal highs/lows: >= 2 swing highs (lows) within tolerance
  (0.15 x ATR, fallback 0.1% of price) with an intervening dip (rally)
  of at least the tolerance, so a flat plateau is not double-counted.
- Liquidity pools: buy-side = equal-highs clusters + unbroken swing
  highs; sell-side = equal-lows clusters + unbroken swing lows. An
  equal cluster supersedes its member swings (dedupe).
- Liquidity sweep: price wicks beyond a pool level and closes back
  inside on the same candle, or reclaims inside within the next
  2 candles without a displacement close beyond the level. A
  displacement close beyond the level that holds is a breakout, not a
  sweep. Only the first interaction with each pool is reported.
- FVG (fair value gap): 3-candle gap — bullish when low[i] > high[i-2]
  with a bullish middle candle whose body is >= 50% of its range, gap
  >= 0.10 x ATR and middle-candle range >= 1.25 x ATR when ATR is known
  (stricter than the textbook gap so ordinary drift is not labelled
  FVG); bearish mirrored. Mitigated when
  price trades back into the zone; invalidated on a close through the
  far side.
- Order block: only when a BOS/CHOCH break candle is a displacement
  candle — the last opposing candle within the 6 candles before the
  break; zone = that candle's full range. Mitigated when price returns
  into the zone; invalidated on a close through the far side.
- Displacement: body >= 60% of range AND range >= 1.5 x ATR(14).
  Without ATR, displacement is not claimed.
- Premium/discount: dealing range from the highest swing high and
  lowest swing low among recent swings (last 120 candles); equilibrium
  = 50% midpoint; price above 52.5% of range = premium, below 47.5%
  = discount, else equilibrium.
- Inducement (narrow, objective version only): a minor (strength-1,
  not strength-2) swing high is swept (wick above, close back below)
  and a bearish BOS/CHOCH follows within 5 candles (mirrored for
  bullish). Anything more subjective is deliberately not claimed.

Analysis uses closed candles only: a trailing in-progress candle
(complete=False) is excluded so detections do not repaint.
"""

from __future__ import annotations

from app.services.indicators import atr_series

SWING_STRENGTH = 2
EQUAL_TOLERANCE_ATR = 0.15
DISPLACEMENT_BODY_RATIO = 0.60
DISPLACEMENT_ATR_MULTIPLE = 1.5
FVG_MIN_GAP_ATR = 0.10
FVG_MIDDLE_RANGE_ATR = 1.25
FVG_BODY_RATIO = 0.50
SWEEP_RECLAIM_CANDLES = 2
OB_LOOKBACK = 6
INDUCEMENT_WINDOW = 5
DEALING_RANGE_LOOKBACK = 120

_TYPE_CAPS = {
    "swing_high": 4, "swing_low": 4, "bos": 8, "choch": 8,
    "equal_highs": 6, "equal_lows": 6, "liquidity_pool": 10,
    "liquidity_sweep": 6, "fvg": 10, "order_block": 6,
    "displacement": 6, "inducement": 4, "premium_discount": 1,
}
MAX_DETECTIONS = 48


def closed_candles(candles: list[dict]) -> list[dict]:
    """Candles usable for structure: incomplete candles excluded."""
    return [c for c in candles if c.get("complete", True)]


def swing_points(candles: list[dict], strength: int = SWING_STRENGTH) -> list[dict]:
    swings = []
    for i in range(strength, len(candles) - strength):
        window = candles[i - strength:i + strength + 1]
        high = candles[i]["high"]
        low = candles[i]["low"]
        if all(high > c["high"] for j, c in enumerate(window)
               if j != strength):
            swings.append({"index": i, "kind": "high", "price": high,
                           "time": candles[i].get("datetime"),
                           "strength": strength,
                           "confirmed_index": i + strength})
        if all(low < c["low"] for j, c in enumerate(window)
               if j != strength):
            swings.append({"index": i, "kind": "low", "price": low,
                           "time": candles[i].get("datetime"),
                           "strength": strength,
                           "confirmed_index": i + strength})
    return sorted(swings, key=lambda s: s["index"])


def _body_ratio(candle: dict) -> float:
    span = candle["high"] - candle["low"]
    if span <= 0:
        return 0.0
    return abs(candle["close"] - candle["open"]) / span


def displacement_at(candles: list[dict], index: int,
                    atr_values: list[float | None]) -> dict | None:
    candle = candles[index]
    atr_value = atr_values[index] if index < len(atr_values) else None
    if not atr_value:
        return None
    span = candle["high"] - candle["low"]
    body = _body_ratio(candle)
    if body >= DISPLACEMENT_BODY_RATIO and span >= DISPLACEMENT_ATR_MULTIPLE * atr_value:
        return {
            "direction": "bullish" if candle["close"] > candle["open"] else "bearish",
            "body_ratio": round(body, 3),
            "range_atr_multiple": round(span / atr_value, 2),
        }
    return None


def _detection(type_: str, direction: str, timeframe: str, detected_at,
               level=None, zone=None, invalidation_price=None,
               invalidation_condition=None, status="active",
               evidence=None) -> dict:
    return {
        "type": type_,
        "direction": direction,
        "timeframe": timeframe,
        "level": level,
        "zone": zone,
        "detected_at": detected_at,
        "invalidation": {
            "price": invalidation_price,
            "condition": invalidation_condition,
        },
        "status": status,
        "evidence": evidence or {},
    }


def _zone(low: float, high: float) -> dict:
    return {"low": low, "high": high}


# ---------------------------------------------------------------------------
# BOS / CHOCH state machine
# ---------------------------------------------------------------------------

def _structure_events(candles, swings, atr_values, timeframe):
    """Returns (events, final_trend). Events are detection dicts plus
    internal keys prefixed '_' used by order-block/inducement logic."""
    events = []
    known_highs: list[dict] = []
    known_lows: list[dict] = []
    broken: set[tuple[int, str]] = set()
    trend: str | None = None
    swing_by_confirm: dict[int, list[dict]] = {}
    for swing in swings:
        swing_by_confirm.setdefault(swing["confirmed_index"], []).append(swing)

    def sequence_trend() -> str | None:
        if len(known_highs) >= 2 and len(known_lows) >= 2:
            hh = known_highs[-1]["price"] > known_highs[-2]["price"]
            hl = known_lows[-1]["price"] > known_lows[-2]["price"]
            lh = known_highs[-1]["price"] < known_highs[-2]["price"]
            ll = known_lows[-1]["price"] < known_lows[-2]["price"]
            if hh and hl:
                return "bullish"
            if lh and ll:
                return "bearish"
        return None

    for i, candle in enumerate(candles):
        for swing in swing_by_confirm.get(i, []):
            (known_highs if swing["kind"] == "high" else known_lows).append(swing)
        if trend is None:
            trend = sequence_trend()

        for kind, known, direction in (("high", known_highs, "bullish"),
                                       ("low", known_lows, "bearish")):
            candidates = [s for s in known
                          if (s["index"], kind) not in broken]
            if not candidates:
                continue
            swing = candidates[-1]
            level = swing["price"]
            broke = (candle["close"] > level if kind == "high"
                     else candle["close"] < level)
            if not broke:
                continue
            broken.add((swing["index"], kind))
            # Equal/lower same-kind swings are broken by the same close;
            # without this, equal highs emit duplicate BOS events.
            for other in known:
                if (kind == "high" and other["price"] <= level) or \
                        (kind == "low" and other["price"] >= level):
                    broken.add((other["index"], kind))
            prior_trend = trend
            event_type = ("choch" if prior_trend is not None
                          and prior_trend != direction else "bos")
            disp = displacement_at(candles, i, atr_values)
            status = "active"
            invalidated_at = None
            for j in range(i + 1, len(candles)):
                reclaim = (candles[j]["close"] < level if kind == "high"
                           else candles[j]["close"] > level)
                if reclaim:
                    status = "invalidated"
                    invalidated_at = candles[j].get("datetime")
                    break
            events.append(_detection(
                event_type, direction, timeframe, candle.get("datetime"),
                level=level,
                invalidation_price=level,
                invalidation_condition=(
                    f"Close back {'below' if kind == 'high' else 'above'} "
                    f"the broken swing {'high' if kind == 'high' else 'low'}"),
                status=status,
                evidence={
                    "broken_swing_time": swing["time"],
                    "broken_swing_price": level,
                    "break_close": candle["close"],
                    "prior_trend": prior_trend or "range_or_unknown",
                    "displacement": bool(disp and disp["direction"] == direction),
                    "invalidated_at": invalidated_at,
                    "_index": i,
                    "_swing_index": swing["index"],
                },
            ))
            trend = direction
    return events, trend


# ---------------------------------------------------------------------------
# Equal highs/lows + liquidity pools + sweeps
# ---------------------------------------------------------------------------

def _equal_clusters(candles, swings, kind, tolerance):
    """Clusters of same-kind swings within tolerance, separated by a
    counter-move of at least the tolerance."""
    same = [s for s in swings if s["kind"] == kind]
    clusters: list[list[dict]] = []
    current: list[dict] = []
    for swing in same:
        if not current:
            current = [swing]
            continue
        reference = current[0]["price"]
        if abs(swing["price"] - reference) <= tolerance:
            between = candles[current[-1]["index"] + 1:swing["index"]]
            if between:
                if kind == "high":
                    excursion = min(c["low"] for c in between)
                    separated = excursion <= min(reference, swing["price"]) - tolerance
                else:
                    excursion = max(c["high"] for c in between)
                    separated = excursion >= max(reference, swing["price"]) + tolerance
            else:
                separated = False
            if separated:
                current.append(swing)
                continue
        if len(current) >= 2:
            clusters.append(current)
        current = [swing]
    if len(current) >= 2:
        clusters.append(current)
    return clusters


def _pool_interaction(candles, pool, atr_values):
    """First interaction with a pool: ('sweep', index, reclaim_index) |
    ('broken', index, None) | (None, None, None)."""
    level, side, start = pool["level"], pool["side"], pool["start_index"]
    for i in range(start, len(candles)):
        candle = candles[i]
        beyond_wick = candle["high"] > level if side == "buy" else candle["low"] < level
        if not beyond_wick:
            continue
        closed_beyond = (candle["close"] > level if side == "buy"
                         else candle["close"] < level)
        if not closed_beyond:
            return "sweep", i, i
        disp = displacement_at(candles, i, atr_values)
        disp_beyond = bool(disp and disp["direction"] ==
                           ("bullish" if side == "buy" else "bearish"))
        if disp_beyond:
            return "broken", i, None
        for j in range(i + 1, min(i + 1 + SWEEP_RECLAIM_CANDLES, len(candles))):
            reclaimed = (candles[j]["close"] < level if side == "buy"
                         else candles[j]["close"] > level)
            if reclaimed:
                return "sweep", i, j
        return "broken", i, None
    return None, None, None


def _liquidity(candles, swings, atr_values, timeframe, current_price):
    detections = []
    atr_latest = next((v for v in reversed(atr_values) if v), None)
    tolerance = (EQUAL_TOLERANCE_ATR * atr_latest if atr_latest
                 else 0.001 * current_price)
    pools = []
    clustered_members: set[tuple[int, str]] = set()

    for kind, side in (("high", "buy"), ("low", "sell")):
        for cluster in _equal_clusters(candles, swings, kind, tolerance):
            prices = [s["price"] for s in cluster]
            level = max(prices) if kind == "high" else min(prices)
            for s in cluster:
                clustered_members.add((s["index"], kind))
            detections.append(_detection(
                "equal_highs" if kind == "high" else "equal_lows",
                "neutral", timeframe,
                candles[cluster[-1]["confirmed_index"]].get("datetime")
                if cluster[-1]["confirmed_index"] < len(candles) else cluster[-1]["time"],
                level=level, zone=_zone(min(prices), max(prices)),
                invalidation_price=level,
                invalidation_condition=(
                    "Close beyond the equal level (liquidity taken / breakout)"),
                evidence={
                    "swing_count": len(cluster),
                    "swing_prices": prices,
                    "swing_times": [s["time"] for s in cluster],
                    "tolerance": round(tolerance, 8),
                    "side": f"{side}-side liquidity",
                },
            ))
            pools.append({
                "side": side, "level": level, "zone": _zone(min(prices), max(prices)),
                "source": "equal_highs" if kind == "high" else "equal_lows",
                "start_index": cluster[-1]["confirmed_index"] + 1,
                "formed_at": cluster[-1]["time"],
                "swing_count": len(cluster),
            })

    # Single-swing pools: recent unbroken swings not in an equal cluster.
    for kind, side in (("high", "buy"), ("low", "sell")):
        same = [s for s in swings if s["kind"] == kind
                and (s["index"], kind) not in clustered_members]
        for swing in same[-8:]:
            pools.append({
                "side": side, "level": swing["price"], "zone": None,
                "source": f"swing_{kind}",
                "start_index": swing["confirmed_index"] + 1,
                "formed_at": swing["time"],
                "swing_count": 1,
            })

    pool_records = []
    for pool in pools:
        outcome, index, reclaim_index = _pool_interaction(candles, pool, atr_values)
        status = {"sweep": "swept", "broken": "broken", None: "active"}[outcome]
        record = {**pool, "status": status,
                  "interaction_index": index, "reclaim_index": reclaim_index}
        pool_records.append(record)
        detections.append(_detection(
            "liquidity_pool", "neutral", timeframe, pool["formed_at"],
            level=pool["level"], zone=pool["zone"],
            invalidation_price=pool["level"],
            invalidation_condition=(
                "Swept (wick beyond, close back inside) or broken "
                "(close beyond and holds)"),
            status=status,
            evidence={
                "side": f"{pool['side']}-side",
                "source": pool["source"],
                "swing_count": pool["swing_count"],
                "interaction_at": (candles[index].get("datetime")
                                   if index is not None else None),
            },
        ))
        if outcome == "sweep":
            candle = candles[index]
            direction = "bearish" if pool["side"] == "buy" else "bullish"
            disp = displacement_at(candles, reclaim_index, atr_values)
            detections.append(_detection(
                "liquidity_sweep", direction, timeframe,
                candles[reclaim_index].get("datetime"),
                level=pool["level"], zone=pool["zone"],
                invalidation_price=pool["level"],
                invalidation_condition=(
                    f"Close back {'above' if pool['side'] == 'buy' else 'below'} "
                    "the swept level and hold (sweep failed / breakout)"),
                status="active",
                evidence={
                    "side": f"{pool['side']}-side liquidity swept",
                    "pool_source": pool["source"],
                    "wick_extreme": (candle["high"] if pool["side"] == "buy"
                                     else candle["low"]),
                    "sweep_candle_close": candle["close"],
                    "candles_to_reclaim": reclaim_index - index,
                    "reclaim_displacement": bool(
                        disp and disp["direction"] == direction),
                    "_index": reclaim_index,
                },
            ))
    return detections, pool_records


# ---------------------------------------------------------------------------
# FVG / order blocks / displacement / inducement / premium-discount
# ---------------------------------------------------------------------------

def _fair_value_gaps(candles, atr_values, timeframe):
    detections = []
    for i in range(2, len(candles)):
        first, middle, third = candles[i - 2], candles[i - 1], candles[i]
        atr_value = atr_values[i]
        min_gap = FVG_MIN_GAP_ATR * atr_value if atr_value else 0.0
        bullish_gap = third["low"] - first["high"]
        bearish_gap = first["low"] - third["high"]
        direction = zone = None
        middle_range_ok = (atr_value is None or
                           middle["high"] - middle["low"]
                           >= FVG_MIDDLE_RANGE_ATR * atr_value)
        if (bullish_gap > min_gap and middle_range_ok
                and middle["close"] > middle["open"]
                and _body_ratio(middle) >= FVG_BODY_RATIO):
            direction, zone = "bullish", _zone(first["high"], third["low"])
        elif (bearish_gap > min_gap and middle_range_ok
                and middle["close"] < middle["open"]
                and _body_ratio(middle) >= FVG_BODY_RATIO):
            direction, zone = "bearish", _zone(third["high"], first["low"])
        if direction is None:
            continue
        status, mitigated_at, invalidated_at = "active", None, None
        for j in range(i + 1, len(candles)):
            candle = candles[j]
            if direction == "bullish":
                if candle["close"] < zone["low"]:
                    status, invalidated_at = "invalidated", candle.get("datetime")
                    break
                if candle["low"] <= zone["high"] and status == "active":
                    status, mitigated_at = "mitigated", candle.get("datetime")
            else:
                if candle["close"] > zone["high"]:
                    status, invalidated_at = "invalidated", candle.get("datetime")
                    break
                if candle["high"] >= zone["low"] and status == "active":
                    status, mitigated_at = "mitigated", candle.get("datetime")
        gap = zone["high"] - zone["low"]
        detections.append(_detection(
            "fvg", direction, timeframe, third.get("datetime"),
            level=(zone["low"] + zone["high"]) / 2.0, zone=zone,
            invalidation_price=zone["low"] if direction == "bullish" else zone["high"],
            invalidation_condition=(
                f"Close {'below' if direction == 'bullish' else 'above'} "
                "the far side of the gap"),
            status=status,
            evidence={
                "gap_size": round(gap, 8),
                "gap_atr_multiple": (round(gap / atr_value, 3)
                                     if atr_value else None),
                "middle_candle_body_ratio": round(_body_ratio(middle), 3),
                "mitigated_at": mitigated_at,
                "invalidated_at": invalidated_at,
                "_index": i,
            },
        ))
    return detections


def _order_blocks(candles, events, timeframe):
    detections = []
    used: set[int] = set()
    for event in events:
        if not event["evidence"].get("displacement"):
            continue
        direction = event["direction"]
        event_index = event["evidence"]["_index"]
        ob_index = None
        for j in range(event_index - 1, max(-1, event_index - 1 - OB_LOOKBACK), -1):
            candle = candles[j]
            opposing = (candle["close"] < candle["open"] if direction == "bullish"
                        else candle["close"] > candle["open"])
            if opposing:
                ob_index = j
                break
        if ob_index is None or ob_index in used:
            continue
        used.add(ob_index)
        ob = candles[ob_index]
        zone = _zone(ob["low"], ob["high"])
        status, mitigated_at = "active", None
        for j in range(event_index + 1, len(candles)):
            candle = candles[j]
            if direction == "bullish" and candle["close"] < zone["low"]:
                status = "invalidated"
                break
            if direction == "bearish" and candle["close"] > zone["high"]:
                status = "invalidated"
                break
            if (candle["low"] <= zone["high"] and candle["high"] >= zone["low"]
                    and status == "active"):
                status, mitigated_at = "mitigated", candle.get("datetime")
        detections.append(_detection(
            "order_block", direction, timeframe, event["detected_at"],
            level=(zone["low"] + zone["high"]) / 2.0, zone=zone,
            invalidation_price=zone["low"] if direction == "bullish" else zone["high"],
            invalidation_condition=(
                f"Close {'below' if direction == 'bullish' else 'above'} "
                "the order-block range"),
            status=status,
            evidence={
                "ob_candle_time": ob.get("datetime"),
                "linked_event": event["type"],
                "linked_event_level": event["level"],
                "mitigated_at": mitigated_at,
                "_index": ob_index,
            },
        ))
    return detections


def _displacements(candles, atr_values, timeframe):
    detections = []
    for i, candle in enumerate(candles):
        disp = displacement_at(candles, i, atr_values)
        if disp is None:
            continue
        detections.append(_detection(
            "displacement", disp["direction"], timeframe,
            candle.get("datetime"), level=candle["close"],
            zone=_zone(candle["low"], candle["high"]),
            invalidation_price=candle["open"],
            invalidation_condition="Close back through the displacement candle open",
            evidence={**disp, "_index": i},
        ))
    return detections


def _inducements(candles, swings_major, events, timeframe):
    """Narrow inducement: minor swing swept, then opposite-direction
    BOS/CHOCH within INDUCEMENT_WINDOW candles."""
    minor = swing_points(candles, strength=1)
    major_keys = {(s["index"], s["kind"]) for s in swings_major}
    detections = []
    for swing in minor:
        if (swing["index"], swing["kind"]) in major_keys:
            continue
        level = swing["price"]
        for i in range(swing["confirmed_index"] + 1, len(candles)):
            candle = candles[i]
            if swing["kind"] == "high":
                swept = candle["high"] > level and candle["close"] < level
                direction = "bearish"
            else:
                swept = candle["low"] < level and candle["close"] > level
                direction = "bullish"
            if candle["high"] > level and swing["kind"] == "high" and not swept:
                break  # closed beyond: breakout, not inducement
            if candle["low"] < level and swing["kind"] == "low" and not swept:
                break
            if not swept:
                continue
            linked = next(
                (e for e in events
                 if e["direction"] == direction
                 and i < e["evidence"]["_index"] <= i + INDUCEMENT_WINDOW),
                None)
            if linked is not None:
                detections.append(_detection(
                    "inducement", direction, timeframe,
                    linked["detected_at"], level=level,
                    invalidation_price=level,
                    invalidation_condition=(
                        "Close back beyond the induced minor swing level"),
                    evidence={
                        "minor_swing_time": swing["time"],
                        "minor_swing_kind": swing["kind"],
                        "swept_at": candle.get("datetime"),
                        "linked_event": linked["type"],
                        "candles_sweep_to_event":
                            linked["evidence"]["_index"] - i,
                        "_index": linked["evidence"]["_index"],
                    },
                ))
            break
    return detections


def _premium_discount(candles, swings, timeframe, current_price):
    recent = [s for s in swings
              if s["index"] >= len(candles) - DEALING_RANGE_LOOKBACK]
    highs = [s["price"] for s in recent if s["kind"] == "high"]
    lows = [s["price"] for s in recent if s["kind"] == "low"]
    if not highs or not lows:
        return None, None
    range_high, range_low = max(highs), min(lows)
    if range_high <= range_low:
        return None, None
    equilibrium = (range_high + range_low) / 2.0
    position_pct = (100.0 * (current_price - range_low)
                    / (range_high - range_low))
    location = ("premium" if position_pct > 52.5
                else "discount" if position_pct < 47.5 else "equilibrium")
    summary = {
        "range_high": range_high, "range_low": range_low,
        "equilibrium": equilibrium,
        "position_pct": round(position_pct, 1),
        "location": location,
        "outside_range": position_pct > 100 or position_pct < 0,
    }
    detection = _detection(
        "premium_discount", "neutral", timeframe,
        candles[-1].get("datetime") if candles else None,
        level=equilibrium, zone=_zone(range_low, range_high),
        invalidation_price=None,
        invalidation_condition="New swing beyond the dealing range redefines it",
        evidence=dict(summary),
    )
    return detection, summary


# ---------------------------------------------------------------------------
# Public entry point
# ---------------------------------------------------------------------------

def detect_structure(candles: list[dict], timeframe: str,
                     atr_values: list[float | None] | None = None,
                     current_price: float | None = None) -> dict:
    """Full structure analysis for one timeframe's candles."""
    closed = closed_candles(candles)
    if current_price is None:
        current_price = candles[-1]["close"] if candles else 0.0
    if len(closed) < 5:
        return {
            "detections": [], "swings": [],
            "key_levels": {"above": [], "below": []},
            "premium_discount": None,
            "summary": {"trend": None, "last_event": None,
                        "nearest_buy_side_liquidity": None,
                        "nearest_sell_side_liquidity": None,
                        "insufficient_candles": True},
        }
    if atr_values is None or len(atr_values) != len(closed):
        atr_values = atr_series([c["high"] for c in closed],
                                [c["low"] for c in closed],
                                [c["close"] for c in closed])

    swings = swing_points(closed)
    events, trend = _structure_events(closed, swings, atr_values, timeframe)
    liquidity, pools = _liquidity(closed, swings, atr_values, timeframe,
                                  current_price)
    fvgs = _fair_value_gaps(closed, atr_values, timeframe)
    order_blocks = _order_blocks(closed, events, timeframe)
    displacements = _displacements(closed, atr_values, timeframe)
    inducements = _inducements(closed, swings, events, timeframe)
    pd_detection, pd_summary = _premium_discount(
        closed, swings, timeframe, current_price)

    swing_detections = [
        _detection(f"swing_{s['kind']}",
                   "bearish" if s["kind"] == "high" else "bullish",
                   timeframe, s["time"], level=s["price"],
                   invalidation_price=s["price"],
                   invalidation_condition=(
                       f"Close beyond the swing {s['kind']}"),
                   evidence={"confirmed_at":
                             closed[s["confirmed_index"]].get("datetime")
                             if s["confirmed_index"] < len(closed) else None,
                             "strength": s["strength"]})
        for s in swings
    ]

    all_detections = (swing_detections + events + liquidity + fvgs
                      + order_blocks + displacements + inducements
                      + ([pd_detection] if pd_detection else []))

    # Cap per type (most recent first), dedupe, then overall cap.
    capped: list[dict] = []
    seen: set[tuple] = set()
    by_type: dict[str, list[dict]] = {}
    for detection in all_detections:
        by_type.setdefault(detection["type"], []).append(detection)
    for type_, items in by_type.items():
        items.sort(key=lambda d: (d["detected_at"] is not None,
                                  d["detected_at"]), reverse=True)
        for detection in items[:_TYPE_CAPS.get(type_, 6)]:
            key = (type_, detection["direction"],
                   round(detection["level"], 8) if detection["level"] else None,
                   str(detection["detected_at"]))
            if key in seen:
                continue
            seen.add(key)
            capped.append(detection)
    capped.sort(key=lambda d: (d["detected_at"] is not None,
                               d["detected_at"]), reverse=True)
    capped = capped[:MAX_DETECTIONS]

    # Key levels nearest above/below current price.
    level_candidates = []
    for pool in pools:
        if pool["status"] == "active":
            level_candidates.append({
                "price": pool["level"], "kind": f"{pool['side']}_side_liquidity",
                "source": pool["source"], "timeframe": timeframe})
    for detection in fvgs + order_blocks:
        if detection["status"] == "active" and detection["zone"]:
            level_candidates.append({
                "price": detection["zone"]["high"], "kind": "resistance",
                "source": detection["type"], "timeframe": timeframe})
            level_candidates.append({
                "price": detection["zone"]["low"], "kind": "support",
                "source": detection["type"], "timeframe": timeframe})
    if pd_summary:
        level_candidates.append({
            "price": pd_summary["equilibrium"], "kind": "equilibrium",
            "source": "premium_discount", "timeframe": timeframe})
    above = sorted((l for l in level_candidates if l["price"] > current_price),
                   key=lambda l: l["price"])[:6]
    below = sorted((l for l in level_candidates if l["price"] < current_price),
                   key=lambda l: -l["price"])[:6]
    for level in above:
        if level["kind"] in ("resistance", "support"):
            level["kind"] = "resistance"
    for level in below:
        if level["kind"] in ("resistance", "support"):
            level["kind"] = "support"
    for level in above + below:
        level["distance_pct"] = (
            round(100.0 * (level["price"] - current_price) / current_price, 3)
            if current_price else None)

    active_buy = [p for p in pools if p["side"] == "buy"
                  and p["status"] == "active" and p["level"] > current_price]
    active_sell = [p for p in pools if p["side"] == "sell"
                   and p["status"] == "active" and p["level"] < current_price]
    last_event = events[-1] if events else None
    summary = {
        "trend": trend,
        "last_event": ({
            "type": last_event["type"], "direction": last_event["direction"],
            "level": last_event["level"],
            "detected_at": last_event["detected_at"],
            "status": last_event["status"],
            "displacement": last_event["evidence"].get("displacement"),
        } if last_event else None),
        "nearest_buy_side_liquidity": (
            min(p["level"] for p in active_buy) if active_buy else None),
        "nearest_sell_side_liquidity": (
            max(p["level"] for p in active_sell) if active_sell else None),
        "active_fvg_count": sum(1 for d in fvgs if d["status"] == "active"),
        "active_order_block_count": sum(
            1 for d in order_blocks if d["status"] == "active"),
        "insufficient_candles": False,
    }
    return {
        "detections": capped,
        "swings": swings,
        "key_levels": {"above": above, "below": below},
        "premium_discount": pd_summary,
        "summary": summary,
        # Internal (stripped before API serialisation where needed):
        "_events": events, "_pools": pools, "_fvgs": fvgs,
        "_order_blocks": order_blocks, "_closed_count": len(closed),
    }


def public_detections(detections: list[dict]) -> list[dict]:
    """Detections with internal '_' evidence keys removed."""
    cleaned = []
    for detection in detections:
        item = {k: v for k, v in detection.items() if not k.startswith("_")}
        item["evidence"] = {k: v for k, v in detection["evidence"].items()
                            if not k.startswith("_")}
        cleaned.append(item)
    return cleaned
