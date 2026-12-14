"""Multi-timeframe analysis engine (Phase 1).

Timeframes: 1m / 5m / 15m / 30m / 1h / 4h / 1D.

Quota design (Twelve Data free: 8 credits/min, 800/day; ATLAS budget
7/min): a cold ``depth=full`` analysis fetches exactly four series —
1m x500, 15m x2000, 4h x500, 1D x500 = **4 credits** — and derives
5m (from 1m), 30m and 1h (from 15m; 2000x15m yields 500x1h, enough for
EMA200 stability). Repeat analysis inside cache TTLs = 0 credits
(shortest TTL is 1m at 60s, so a refresh after >60s typically costs
1 credit for the 1m series only). ``depth=lite`` fetches the visible
timeframe's source + 4h + 1D (max 3 credits cold, often fewer) and
derives what it can; anything else is reported missing, never invented.

Derivation is only used when the underlying window is complete: a
derived bucket must contain every expected source candle, contiguous,
or it is excluded (a trailing in-progress bucket is kept but flagged
complete=False). Derived series are labelled with their source and
completeness counts — no false precision.

Degradation: optional timeframe fetches are skipped (reported in
``missing`` with a reason) when the minute/day quota is nearly spent,
rather than queueing behind the quota manager or fabricating data.
Expired-cache series may be used as an explicitly-stale fallback.
Background-priority analysis yields the last minute-slots to
interactive use, matching the quota manager's reserve.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

from app.core.quota import BACKGROUND_RESERVE, PRIORITY_BACKGROUND
from app.services.indicators import indicator_bundle
from app.services.structure import detect_structure, public_detections

INTERVAL_SECONDS = {
    "1m": 60, "5m": 300, "15m": 900, "30m": 1800,
    "1h": 3600, "4h": 14400, "1D": 86400,
}
ALL_TIMEFRAMES = ["1m", "5m", "15m", "30m", "1h", "4h", "1D"]
HTF = ["1D", "4h"]
INTERMEDIATE = ["1h", "30m"]
LTF = ["15m", "5m", "1m"]

# Which fetched series each timeframe comes from, and how.
# tf -> (source_tf, derived?)
TF_SOURCE = {
    "1m": ("1m", False), "5m": ("1m", True),
    "15m": ("15m", False), "30m": ("15m", True), "1h": ("15m", True),
    "4h": ("4h", False), "1D": ("1D", False),
}
FULL_FETCH = {"1m": 500, "15m": 2000, "4h": 500, "1D": 500}
CONFIRMATION_TYPES = {"liquidity_sweep", "bos", "choch", "fvg", "order_block"}
RECENT_CONFIRMATION_CANDLES = 20

try:
    from zoneinfo import ZoneInfo

    _ET = ZoneInfo("America/New_York")
except Exception:  # pragma: no cover
    _ET = timezone(timedelta(hours=-5))


# ---------------------------------------------------------------------------
# Timeframe derivation
# ---------------------------------------------------------------------------

def _bucket_start(moment: datetime, target_seconds: int,
                  asset_class: str) -> datetime:
    if asset_class == "stock":
        et = moment.astimezone(_ET)
        anchor = et.replace(hour=9, minute=30, second=0, microsecond=0)
        offset = (et - anchor).total_seconds()
        bucket_offset = int(offset // target_seconds) * target_seconds
        return (anchor + timedelta(seconds=bucket_offset)).astimezone(timezone.utc)
    epoch = int(moment.timestamp())
    return datetime.fromtimestamp(
        epoch - (epoch % target_seconds), tz=timezone.utc)


def _expected_slots(bucket_start: datetime, source_seconds: int,
                    target_seconds: int, asset_class: str) -> list[datetime]:
    """Source-candle open times a complete bucket must contain.

    For stocks the final regular-session bucket (e.g. 15:30 1h bar) only
    expects the slots that exist before the 16:00 ET close."""
    slots = []
    t = bucket_start
    end = bucket_start + timedelta(seconds=target_seconds)
    while t < end:
        if asset_class == "stock":
            et = t.astimezone(_ET)
            session_open = et.replace(hour=9, minute=30, second=0, microsecond=0)
            session_close = et.replace(hour=16, minute=0, second=0, microsecond=0)
            bucket_et = bucket_start.astimezone(_ET)
            bucket_in_session = session_open <= bucket_et < session_close
            if bucket_in_session and not (session_open <= et < session_close):
                t += timedelta(seconds=source_seconds)
                continue
        slots.append(t)
        t += timedelta(seconds=source_seconds)
    return slots


def derive_candles(candles: list[dict], source_interval: str,
                   target_interval: str, asset_class: str) -> dict:
    """Aggregate source candles into target-interval candles.

    Incomplete non-trailing buckets are excluded and counted; a trailing
    incomplete bucket is included with complete=False. `window_complete`
    is True only when no bucket had to be excluded."""
    source_seconds = INTERVAL_SECONDS[source_interval]
    target_seconds = INTERVAL_SECONDS[target_interval]
    if target_seconds <= source_seconds or target_seconds % source_seconds:
        raise ValueError(
            f"Cannot derive {target_interval} from {source_interval}")
    buckets: dict[datetime, list[dict]] = {}
    for candle in candles:
        start = _bucket_start(candle["datetime"], target_seconds, asset_class)
        buckets.setdefault(start, []).append(candle)

    derived: list[dict] = []
    incomplete_excluded = 0
    starts = sorted(buckets)
    for position, start in enumerate(starts):
        members = sorted(buckets[start], key=lambda c: c["datetime"])
        expected = _expected_slots(start, source_seconds, target_seconds,
                                   asset_class)
        present = [c["datetime"] for c in members]
        complete = (
            present == expected
            and all(c.get("complete", True) for c in members)
        )
        is_trailing = position == len(starts) - 1
        if not complete and not is_trailing:
            incomplete_excluded += 1
            continue
        volumes = [c.get("volume") for c in members]
        derived.append({
            "datetime": start,
            "open": members[0]["open"],
            "high": max(c["high"] for c in members),
            "low": min(c["low"] for c in members),
            "close": members[-1]["close"],
            "volume": (sum(volumes) if all(v is not None for v in volumes)
                       else None),
            "complete": complete,
        })
    return {
        "candles": derived,
        "derived": True,
        "source_interval": source_interval,
        "target_interval": target_interval,
        "complete_buckets": sum(1 for c in derived if c["complete"]),
        "incomplete_buckets_excluded": incomplete_excluded,
        "trailing_bucket_complete": bool(derived and derived[-1]["complete"]),
        "window_complete": incomplete_excluded == 0,
    }


# ---------------------------------------------------------------------------
# Per-timeframe analysis
# ---------------------------------------------------------------------------

def _bias_score(price: float, snapshot: dict, structure: dict) -> tuple[int, list[str]]:
    """Documented bias score in [-100, 100] from measurable components."""
    score = 0
    reasons = []
    alignment = snapshot.get("ema_alignment")
    if alignment == "bullish":
        score += 30
        reasons.append("EMA 20/50/100/200 aligned bullish (+30)")
    elif alignment == "bearish":
        score -= 30
        reasons.append("EMA 20/50/100/200 aligned bearish (-30)")
    for key, weight in (("ema_50", 15), ("ema_200", 15)):
        value = snapshot.get(key)
        if value is not None:
            if price > value:
                score += weight
                reasons.append(f"Price above {key.upper()} (+{weight})")
            elif price < value:
                score -= weight
                reasons.append(f"Price below {key.upper()} (-{weight})")
    trend = structure["summary"].get("trend")
    if trend == "bullish":
        score += 25
        reasons.append("Structure trend bullish (+25)")
    elif trend == "bearish":
        score -= 25
        reasons.append("Structure trend bearish (-25)")
    last_event = structure["summary"].get("last_event")
    if last_event and last_event["status"] == "active":
        delta = 15 if last_event["direction"] == "bullish" else -15
        score += delta
        reasons.append(
            f"Last {last_event['type'].upper()} {last_event['direction']} "
            f"still active ({delta:+d})")
    return max(-100, min(100, score)), reasons


def analyze_timeframe(interval: str, candles: list[dict], asset_class: str,
                      source: str, freshness: dict,
                      derived_info: dict | None = None) -> dict:
    bundle = indicator_bundle(candles, asset_class, interval)
    snapshot = bundle["snapshot"]
    structure = detect_structure(candles, interval)
    price = candles[-1]["close"] if candles else 0.0
    score, reasons = _bias_score(price, snapshot, structure)
    bias = "bullish" if score >= 20 else "bearish" if score <= -20 else "neutral"

    closed_count = structure.get("_closed_count", len(candles))
    confirmations = []
    for detection in structure["detections"]:
        if detection["type"] not in CONFIRMATION_TYPES:
            continue
        if detection["status"] not in ("active", "mitigated"):
            continue
        index = detection["evidence"].get("_index")
        if index is not None and index < closed_count - RECENT_CONFIRMATION_CANDLES:
            continue
        confirmations.append({
            "type": detection["type"], "direction": detection["direction"],
            "timeframe": interval, "detected_at": detection["detected_at"],
            "level": detection["level"], "status": detection["status"],
        })

    return {
        "interval": interval,
        "source": source,  # fetched | cached | derived | cached_stale
        "derived_from": (derived_info or {}).get("source_interval"),
        "derived_window_complete": (derived_info or {}).get("window_complete"),
        "candle_count": len(candles),
        "data_status": freshness.get("data_status"),
        "data_age_seconds": freshness.get("data_age_seconds"),
        "cache_hit": freshness.get("cache_hit", False),
        "last_candle_at": candles[-1]["datetime"] if candles else None,
        "price": price,
        "bias": bias,
        "bias_score": score,
        "bias_reasons": reasons,
        "trend": structure["summary"].get("trend"),
        "indicators": snapshot,
        "structure_summary": structure["summary"],
        "premium_discount": structure["premium_discount"],
        "key_levels": structure["key_levels"],
        "recent_confirmations": confirmations,
        # Internal payloads for decision logic / visible-TF rendering.
        "_candles": candles,
        "_bundle": bundle,
        "_structure": structure,
        "_freshness": freshness,
    }


def public_timeframe_summary(summary: dict) -> dict:
    return {k: v for k, v in summary.items() if not k.startswith("_")}


# ---------------------------------------------------------------------------
# Synthesis
# ---------------------------------------------------------------------------

def _group_bias(summaries: dict, intervals: list[str]) -> dict:
    available = [summaries[tf] for tf in intervals if tf in summaries]
    if not available:
        return {"bias": "missing", "score": None, "timeframes": []}
    score = sum(s["bias_score"] for s in available) / len(available)
    bias = "bullish" if score >= 15 else "bearish" if score <= -15 else "neutral"
    return {
        "bias": bias, "score": round(score, 1),
        "timeframes": [{"interval": s["interval"], "bias": s["bias"],
                        "bias_score": s["bias_score"]} for s in available],
    }


def synthesize(summaries: dict) -> dict:
    htf = _group_bias(summaries, HTF)
    intermediate = _group_bias(summaries, INTERMEDIATE)
    ltf = _group_bias(summaries, LTF)
    groups = {"htf": htf, "intermediate": intermediate, "ltf": ltf}

    conflicts = []
    named = [("HTF (1D/4h)", htf), ("intermediate (1h/30m)", intermediate),
             ("LTF (15m/5m/1m)", ltf)]
    for i in range(len(named)):
        for j in range(i + 1, len(named)):
            a, b = named[i][1]["bias"], named[j][1]["bias"]
            if {a, b} == {"bullish", "bearish"}:
                conflicts.append(
                    f"{named[i][0]} {a} vs {named[j][0]} {b}")
    if ("1D" in summaries and "4h" in summaries
            and {summaries["1D"]["bias"], summaries["4h"]["bias"]}
            == {"bullish", "bearish"}):
        conflicts.append(
            f"1D {summaries['1D']['bias']} vs 4h {summaries['4h']['bias']} "
            "inside HTF")

    weighted = [(htf, 0.5), (intermediate, 0.3), (ltf, 0.2)]
    present = [(g, w) for g, w in weighted if g["score"] is not None]
    overall_score = (sum(g["score"] * w for g, w in present)
                     / sum(w for _, w in present)) if present else 0.0
    overall_bias = ("bullish" if overall_score >= 15
                    else "bearish" if overall_score <= -15 else "neutral")

    confirmations = []
    for tf in LTF + INTERMEDIATE:
        if tf in summaries:
            confirmations.extend(summaries[tf]["recent_confirmations"])
    aligned_confirmations = [
        c for c in confirmations if c["direction"] == overall_bias]

    htf_bias, int_bias, ltf_bias = htf["bias"], intermediate["bias"], ltf["bias"]
    if htf_bias in ("bullish", "bearish") and int_bias not in (htf_bias, "neutral", "missing"):
        setup_state = "conflicting"
    elif (htf_bias in ("bullish", "bearish") and int_bias == htf_bias
          and ltf_bias in (htf_bias, "neutral")
          and aligned_confirmations):
        setup_state = "confirmed"
    elif overall_bias == "neutral":
        setup_state = "no_setup"
    else:
        setup_state = "developing"

    return {
        "htf": htf, "intermediate": intermediate, "ltf": ltf,
        "overall_bias": overall_bias,
        "overall_score": round(overall_score, 1),
        "conflicts": conflicts,
        "setup_state": setup_state,
        "recent_confirmations": confirmations,
        "aligned_confirmations": aligned_confirmations,
    }


# ---------------------------------------------------------------------------
# Orchestration (fetch plan + quota-aware degradation)
# ---------------------------------------------------------------------------

async def build_multi_timeframe(*, fetch_candles, cached_candles,
                                quota_snapshot, classify_freshness,
                                asset_class: str, visible_interval: str,
                                depth: str = "full",
                                priority: str = "interactive",
                                now: datetime) -> dict:
    """fetch_candles(interval, outputsize) -> market series dict (raises
    quota/provider errors). cached_candles(interval, outputsize,
    allow_stale) -> series dict | None, zero credits."""
    visible_source, _ = TF_SOURCE[visible_interval]
    if depth == "full":
        fetch_plan = dict(FULL_FETCH)
    else:
        fetch_plan = {visible_source: 500, "4h": 500, "1D": 500}
    # Priority order: visible source first, then HTF context, then rest.
    order = []
    for tf in [visible_source, "4h", "1D", "15m", "1m"]:
        if tf in fetch_plan and tf not in order:
            order.append(tf)

    reserve = BACKGROUND_RESERVE if priority == PRIORITY_BACKGROUND else 0
    snap = quota_snapshot()
    remaining_minute = snap["credits_remaining_minute"]
    remaining_day = snap["credits_remaining_day"]

    fetched: list[str] = []
    cached: list[str] = []
    derived: list[str] = []
    missing: list[dict] = []
    credits_spent = 0
    source_series: dict[str, dict] = {}   # fetched TF -> series dict
    stale_sources: set[str] = set()

    for tf in order:
        outputsize = fetch_plan[tf]
        is_visible_source = tf == visible_source
        if not is_visible_source:
            # Zero-cost fresh cache first; then quota gate for spending.
            hit = cached_candles(tf, outputsize, allow_stale=False)
            if hit is not None:
                source_series[tf] = hit
                cached.append(tf)
                continue
            if remaining_day <= 0 or remaining_minute <= reserve:
                stale = cached_candles(tf, outputsize, allow_stale=True)
                if stale is not None:
                    source_series[tf] = stale
                    stale_sources.add(tf)
                    cached.append(tf)
                else:
                    missing.append({"interval": tf, "reason": "quota"})
                continue
        try:
            series = await fetch_candles(tf, outputsize)
        except Exception as exc:  # quota/provider: degrade, don't fabricate
            stale = cached_candles(tf, outputsize, allow_stale=True)
            if stale is None:
                if is_visible_source:
                    raise
                missing.append({
                    "interval": tf,
                    "reason": getattr(exc, "code", "provider_error"),
                })
                continue
            series = stale
            stale_sources.add(tf)
            cached.append(tf)
        source_series[tf] = series
        if series.get("cache_hit"):
            if tf not in cached:
                cached.append(tf)
        else:
            fetched.append(tf)
            credits_spent += 1
            remaining_minute = max(0, remaining_minute - 1)
            remaining_day = max(0, remaining_day - 1)

    # Lite depth: include any other timeframe already fresh in cache for
    # free (never spend on it).
    if depth != "full":
        for tf in ALL_TIMEFRAMES:
            source_tf, is_derived = TF_SOURCE[tf]
            if is_derived or source_tf in source_series:
                continue
            hit = cached_candles(tf, 500, allow_stale=False)
            if hit is not None:
                source_series[tf] = hit
                cached.append(tf)

    summaries: dict[str, dict] = {}
    for tf in ALL_TIMEFRAMES:
        source_tf, is_derived = TF_SOURCE[tf]
        series = source_series.get(source_tf)
        if series is None:
            if not any(m["interval"] == tf for m in missing):
                missing.append({"interval": tf,
                                "reason": f"source {source_tf} unavailable"})
            continue
        if is_derived:
            info = derive_candles(series["candles"], source_tf, tf, asset_class)
            if not info["candles"]:
                missing.append({"interval": tf, "reason": "derivation_empty"})
                continue
            candles = info["candles"]
            freshness = classify_freshness(candles, tf, asset_class, now)
            freshness = {**freshness, "cache_hit": series.get("cache_hit", False),
                         "cache_age_seconds": series.get("cache_age_seconds")}
            if source_tf in stale_sources:
                freshness["data_status"] = "stale"
                freshness["freshness_note"] = (
                    f"Derived from stale cached {source_tf} series.")
            derived.append(tf)
            summaries[tf] = analyze_timeframe(
                tf, candles, asset_class, "derived", freshness, info)
        else:
            freshness = {
                "data_status": series.get("data_status"),
                "data_age_seconds": series.get("data_age_seconds"),
                "cache_hit": series.get("cache_hit", False),
                "cache_age_seconds": series.get("cache_age_seconds"),
                "freshness_note": series.get("freshness_note"),
                "last_updated_at": series.get("last_updated_at"),
                "expected_latest_candle_at":
                    series.get("expected_latest_candle_at"),
                "gaps": series.get("gaps", []),
                "duplicates_removed": series.get("duplicates_removed", 0),
                "skipped_rows": series.get("skipped_rows", 0),
            }
            if tf in stale_sources:
                freshness["data_status"] = "stale"
                freshness["freshness_note"] = (
                    "Quota/provider unavailable; showing last cached series, "
                    "labelled stale.")
                source_label = "cached_stale"
            elif series.get("cache_hit"):
                source_label = "cached"
            else:
                source_label = "fetched"
            summaries[tf] = analyze_timeframe(
                tf, series["candles"], asset_class, source_label, freshness)

    synthesis = synthesize(summaries)
    meta = {
        "depth": depth,
        "credits_spent": credits_spent,
        "credits_note": (
            "Cold full analysis = 4 credits (1m/15m/4h/1D fetched; "
            "5m/30m/1h derived). Repeat within cache TTL = 0. "
            "Counted from cache misses; provider 429 retries may add credits."
            if depth == "full" else
            "Lite analysis fetches visible source + 4h + 1D (max 3 cold); "
            "other timeframes only if already cached or derivable."),
        "fetched_timeframes": fetched,
        "cached_timeframes": cached,
        "derived_timeframes": derived,
        "missing_timeframes": missing,
        "quota_exhausted": remaining_day <= 0,
    }
    return {"timeframes": summaries, "synthesis": synthesis, "meta": meta,
            "visible": summaries.get(visible_interval)}
