"""Phase 3 tests: history store + seeding + analogs, decision tracker
+ performance, RSS news + gating. All data is synthetic TEST data;
provider and RSS transports are mocked — no network, no live calls."""

import math
from datetime import datetime, timedelta, timezone

import httpx
import pytest
from fastapi.testclient import TestClient

from app import main
from app.core.config import settings
from app.db import AtlasDB
from app.services.history import HistoryService, analog_report
from app.services.news import (
    NewsService, apply_news_gate, classify_item, manual_events,
    news_risk_for, parse_feed_config, parse_feed_xml,
)
from app.services.tracker import DecisionTracker
from conftest import FakeClock, candle_rows, make_service, time_series_handler

NOW = datetime(2026, 12, 14, 15, 0, tzinfo=timezone.utc)


def make_candles(closes, start, step=timedelta(days=1), spread=0.01):
    candles = []
    for i, close in enumerate(closes):
        candles.append({
            "datetime": start + step * i,
            "open": close, "high": close * (1 + spread),
            "low": close * (1 - spread), "close": close,
            "volume": 1000.0, "complete": True,
        })
    return candles


def decision_dict(**overrides):
    decision = {
        "decision": "BUY", "direction": "long",
        "directional_bias": "bullish", "setup_type": "bos_continuation",
        "setup_state": "confirmed", "market_regime": "trending_up",
        "entry_zone": {"low": 99.0, "high": 101.0,
                       "source": "test", "price_in_zone": True,
                       "distance_atr": 0.0},
        "entry_reference": 100.0, "stop_loss": 95.0,
        "take_profits": [{"price": 110.0}, {"price": 115.0},
                         {"price": 120.0}],
        "net_rr_tp1": 1.96, "evidence_score": 70,
        "evidence_for": ["test evidence"], "evidence_against": [],
        "reviewer": {"verdict": "approve"},
        "relevant_timeframes": ["15m", "1h", "4h", "1D"],
        "data_freshness": {"15m": {"data_status": "live"}},
        "wait_gates": [], "reason_codes": ["SETUP_CONFIRMED"],
        "confirmation_checklist": [], "confirmation_requirements": [],
        "explanation": "BUY test",
    }
    decision.update(overrides)
    return decision


# ---------------------------------------------------------------------------
# Candle store
# ---------------------------------------------------------------------------

def test_candle_store_upsert_dedupes_and_updates():
    db = AtlasDB(":memory:")
    start = NOW - timedelta(days=10)
    candles = make_candles([100 + i for i in range(10)], start)
    assert db.upsert_candles("BTC", "crypto", "1D", candles) == 10
    # Re-fetch same series with a revised last close: update, no dupes.
    candles[-1] = {**candles[-1], "close": 999.0}
    assert db.upsert_candles("BTC", "crypto", "1D", candles) == 10
    stored = db.get_candles("BTC", "crypto", "1D")
    assert len(stored) == 10
    assert stored[-1]["close"] == 999.0
    stats = db.candle_stats("BTC", "crypto", "1D")
    assert stats["count"] == 10
    assert db.stored_intervals("BTC", "crypto") == {"1D": 10}
    assert db.get_candles("BTC", "crypto", "1D", limit=3)[0]["close"] == 107


def test_db_unavailable_path_degrades_gracefully(tmp_path):
    blocker = tmp_path / "blocker"
    blocker.write_text("not a directory")
    db = AtlasDB(str(blocker / "atlas.db"))
    assert db.upsert_candles("BTC", "crypto", "1D",
                             make_candles([100], NOW)) == 0
    assert db.get_candles("BTC", "crypto", "1D") == []
    assert db.status()["available"] is False


# ---------------------------------------------------------------------------
# Seeding budget / idempotence (mock provider counts credits)
# ---------------------------------------------------------------------------

ROWS = candle_rows(NOW, 60, 86400)


async def test_seed_one_asset_one_credit_then_idempotent_skip():
    service, transport, _ = make_service(time_series_handler(ROWS))
    first = await service.get_history_patterns("BTC", "crypto", seed=True)
    assert first["credits_spent"] == 1
    assert len(transport.requests) == 1
    # outputsize=5000 large pull requested exactly once.
    assert "outputsize=5000" in str(transport.requests[0].url)
    assert first["daily"]["stored_candles"] == 60
    second = await service.get_history_patterns("BTC", "crypto", seed=True)
    assert second["credits_spent"] == 0
    assert second["seed"]["skipped"]
    assert len(transport.requests) == 1  # no extra credit
    forced = await service.get_history_patterns(
        "BTC", "crypto", seed=True, force=True)
    assert forced["credits_spent"] == 1
    assert len(transport.requests) == 2


async def test_seed_all_respects_run_and_daily_budgets():
    service, transport, _ = make_service(time_series_handler(ROWS))
    service.history = HistoryService(service.db, run_budget=2,
                                     daily_budget=3, clock=service._clock)
    first = await service.seed_history(["1D"])
    assert first["credits_spent"] == 2
    assert first["deferred_reason"] == "seed_run_budget_exhausted"
    second = await service.seed_history(["1D"])
    assert second["credits_spent"] == 1  # daily cap 3 total
    assert second["deferred_reason"] == "seed_daily_budget_exhausted"
    third = await service.seed_history(["1D"])
    assert third["credits_spent"] == 0
    assert len(transport.requests) == 3


async def test_seed_yields_minute_reserve():
    service, transport, _ = make_service(time_series_handler(ROWS))
    for _ in range(5):
        await service.quota.acquire("interactive")
    result = await service.seed_history(["1D"])
    assert result["credits_spent"] == 0
    assert result["deferred_reason"] == "quota_minute_reserve"
    assert transport.requests == []


async def test_history_patterns_store_only_zero_credits():
    service, transport, _ = make_service(time_series_handler(ROWS))
    result = await service.get_history_patterns("BTC", "crypto")
    assert result["credits_spent"] == 0
    assert transport.requests == []
    assert result["daily"]["status"] == "insufficient_history"
    assert result["daily"]["stored_candles"] == 0
    assert "Seed" in result["daily"]["note"]


# ---------------------------------------------------------------------------
# Analog matching on synthetic stored history
# ---------------------------------------------------------------------------

def planted_series():
    """400 daily candles; a distinctive 60-candle pattern planted at
    index 60..119 and repeated (scaled x2) as the current window.
    Forward path after the planted copy rises ~10% over 20 candles."""
    pattern = [100 + 8 * math.sin(i / 6.0) + i * 0.25 for i in range(60)]
    closes = [90 + 2 * math.sin(i / 9.0) for i in range(60)]
    closes += pattern                                   # 60..119 planted
    closes += [pattern[-1] * (1 + 0.005 * (i + 1))
               for i in range(20)]                      # +~10% forward
    closes += [130 + 3 * math.sin(i / 7.0) for i in range(200)]
    closes += [p * 2 for p in pattern]                  # current window
    assert len(closes) == 400
    start = NOW - timedelta(days=399)
    return make_candles(closes, start), start


def test_analog_finds_planted_match_and_outcomes():
    candles, start = planted_series()
    report = analog_report(candles, "1D", window=60)
    assert report["status"] == "ok"
    assert report["comparable_windows"] > 10
    top = report["matches"][0]
    assert top["window_end_at"] == start + timedelta(days=119)
    assert top["similarity"] > 0.85
    assert top["forward"]["20"]["return_pct"] == pytest.approx(
        10.0, abs=1.5)
    assert top["forward"]["5"]["mfe_pct"] >= \
        top["forward"]["5"]["return_pct"] - 0.01
    aggregate = report["aggregate"]["20"]
    assert aggregate["sample_size"] == len(report["matches"])
    assert aggregate["label"].startswith("observed sample")
    assert 0 <= aggregate["pct_positive"] <= 100
    assert "not a probability" in report["caveat"]


def test_analog_insufficient_history_state():
    candles = make_candles([100 + i * 0.1 for i in range(100)],
                           NOW - timedelta(days=99))
    report = analog_report(candles, "1D", window=60)
    assert report["status"] == "insufficient_history"
    assert report["stored_candles"] == 100
    assert report["matches"] == []
    # Window 20 needs only 60: same series is sufficient there.
    assert analog_report(candles, "1D", window=20)["status"] == "ok"


def test_analog_seasonal_prior_years():
    closes = [100 + 10 * math.sin(i / 30.0) + i * 0.01
              for i in range(365 * 3)]
    candles = make_candles(closes, NOW - timedelta(days=len(closes) - 1))
    report = analog_report(candles, "1D", window=60)
    years = [row["year"] for row in report["seasonal"]]
    assert NOW.year - 1 in years and NOW.year - 2 in years
    assert all(row["forward_20"] is not None
               for row in report["seasonal"])


# ---------------------------------------------------------------------------
# Decision tracker: dedupe + outcome scoring
# ---------------------------------------------------------------------------

def tracker_with_candles(closes_after, interval="15m",
                         step=timedelta(minutes=15)):
    db = AtlasDB(":memory:")
    clock = FakeClock(NOW)
    tracker = DecisionTracker(db, dedupe_window_hours=4, clock=clock.dt)
    candles = make_candles(closes_after, NOW + step, step=step,
                           spread=0.001)
    db.upsert_candles("BTC", "crypto", interval, candles)
    return db, tracker, clock


def test_tracker_dedupe_within_window_then_new_after():
    db, tracker, clock = tracker_with_candles([100.0] * 5)
    first = tracker.record(symbol="BTC", asset_class="crypto",
                           decision=decision_dict(), source="analysis",
                           primary_timeframe="15m", now=NOW)
    again = tracker.record(symbol="BTC", asset_class="crypto",
                           decision=decision_dict(), source="scanner",
                           primary_timeframe="15m",
                           now=NOW + timedelta(hours=1))
    assert again["id"] == first["id"] and again["deduplicated"] is True
    rows = db.list_decisions()
    assert len(rows) == 1 and rows[0]["seen_count"] == 2
    later = tracker.record(symbol="BTC", asset_class="crypto",
                           decision=decision_dict(), source="analysis",
                           primary_timeframe="15m",
                           now=NOW + timedelta(hours=5))
    assert later["deduplicated"] is False
    assert len(db.list_decisions()) == 2


def test_tracker_scores_target_with_mfe_mae_and_realized_r():
    # Activate in zone, dip to 98 (MAE), then run through TP1 110.
    closes = [100, 99, 98, 102, 106, 110.5] + [112] * 10
    db, tracker, _ = tracker_with_candles(closes)
    tracker.record(symbol="BTC", asset_class="crypto",
                   decision=decision_dict(), source="analysis",
                   primary_timeframe="15m", now=NOW)
    assert tracker.score_open() == 1
    row = db.list_decisions()[0]
    assert row["outcome"] == "target"
    assert row["tp1_hit"] is True and row["sl_hit"] is False
    assert row["realized_r"] == pytest.approx(1.96, abs=0.05)
    assert row["mfe_r"] >= 2.0
    assert row["mae_r"] < 0
    assert row["subsequent_return_pct"] == pytest.approx(10.0, abs=0.1)
    # Closed outcomes are never rewritten.
    assert tracker.score_open() == 0
    assert db.update_outcome(row["id"], {"outcome": "stop"}) is False
    assert db.list_decisions()[0]["outcome"] == "target"


def test_tracker_scores_stop_conservatively_same_candle():
    db, tracker, _ = tracker_with_candles([100, 100])
    # One candle spanning both SL and TP1: SL assumed first.
    db.upsert_candles("BTC", "crypto", "15m", [{
        "datetime": NOW + timedelta(minutes=45), "open": 100,
        "high": 115, "low": 90, "close": 100, "volume": 1,
        "complete": True}])
    tracker.record(symbol="BTC", asset_class="crypto",
                   decision=decision_dict(), source="analysis",
                   primary_timeframe="15m", now=NOW)
    tracker.score_open()
    row = db.list_decisions()[0]
    assert row["outcome"] == "stop"
    assert row["realized_r"] == pytest.approx(-1.02, abs=0.05)


def test_tracker_expiry_and_no_entry_and_open():
    # Horizon 15m = 96 candles, price stays in zone range, no TP/SL.
    db, tracker, _ = tracker_with_candles([101.0] * 96)
    tracker.record(symbol="BTC", asset_class="crypto",
                   decision=decision_dict(), source="analysis",
                   primary_timeframe="15m", now=NOW)
    tracker.score_open()
    row = db.list_decisions()[0]
    assert row["outcome"] == "expired"
    assert row["realized_r"] > 0  # exit 101 vs entry 100, after cost

    # Zone never touched within horizon.
    db2, tracker2, _ = tracker_with_candles([120.0] * 96)
    tracker2.record(symbol="BTC", asset_class="crypto",
                    decision=decision_dict(), source="analysis",
                    primary_timeframe="15m", now=NOW)
    tracker2.score_open()
    row2 = db2.list_decisions()[0]
    assert row2["outcome"] == "expired_no_entry"
    assert row2["realized_r"] is None

    # Horizon not reached: still open.
    db3, tracker3, _ = tracker_with_candles([100.0] * 10)
    tracker3.record(symbol="BTC", asset_class="crypto",
                    decision=decision_dict(), source="analysis",
                    primary_timeframe="15m", now=NOW)
    assert tracker3.score_open() == 0
    assert db3.list_decisions()[0]["outcome"] == "open"


def test_tracker_not_scored_neutral_wait():
    db, tracker, _ = tracker_with_candles([100.0] * 5)
    tracker.record(symbol="BTC", asset_class="crypto",
                   decision=decision_dict(
                       decision="WAIT", direction=None,
                       entry_zone=None, entry_reference=None,
                       stop_loss=None, take_profits=[],
                       setup_type="none"),
                   source="analysis", primary_timeframe="15m", now=NOW)
    row = db.list_decisions()[0]
    assert row["outcome"] == "not_scored"
    assert row["simulated"] is True
    assert row["actual_entry"] is None


# ---------------------------------------------------------------------------
# Performance aggregates + zero state
# ---------------------------------------------------------------------------

def test_performance_zero_state_is_honest():
    db = AtlasDB(":memory:")
    tracker = DecisionTracker(db, clock=lambda: NOW)
    report = tracker.performance()
    assert report["summary"]["total_recorded"] == 0
    assert report["summary"]["directional_accuracy_pct"] is None
    assert report["actual"]["recorded"] == 0
    assert any("starts at zero" in w for w in report["warnings"])
    assert report["credits_spent"] == 0


def test_performance_aggregates_and_breakdowns():
    # One target (BTC BUY), one stop (ETH SELL mirror), one open.
    db = AtlasDB(":memory:")
    tracker = DecisionTracker(db, clock=lambda: NOW)
    step = timedelta(minutes=15)
    db.upsert_candles("BTC", "crypto", "15m", make_candles(
        [100, 105, 111] + [112] * 5, NOW + step, step=step,
        spread=0.001))
    db.upsert_candles("ETH", "crypto", "15m", make_candles(
        [100, 104, 106] + [106] * 5, NOW + step, step=step,
        spread=0.001))
    tracker.record(symbol="BTC", asset_class="crypto",
                   decision=decision_dict(), source="analysis",
                   primary_timeframe="15m", now=NOW)
    tracker.record(
        symbol="ETH", asset_class="crypto",
        decision=decision_dict(
            decision="SELL", direction="short",
            directional_bias="bearish", stop_loss=105.0,
            take_profits=[{"price": 90.0}, {"price": 85.0},
                          {"price": 80.0}]),
        source="scanner", primary_timeframe="15m", now=NOW)
    report = tracker.performance()
    summary = report["summary"]
    assert summary["total_recorded"] == 2
    assert summary["closed"] == 2
    assert summary["target"] == 1 and summary["stop"] == 1
    assert summary["directional_accuracy_pct"] == 50.0
    assert summary["directional_sample"] == 2
    assert summary["tp1_hit_rate_pct"] == 50.0
    assert summary["sl_hit_rate_pct"] == 50.0
    assert summary["insufficient_sample"] is True
    by_decision = {r["decision"]: r for r in report["by_decision"]}
    assert by_decision["BUY"]["directional_accuracy_pct"] == 100.0
    assert by_decision["SELL"]["directional_accuracy_pct"] == 0.0
    assert {r["symbol"] for r in report["by_asset"]} == {"BTC", "ETH"}
    assert report["by_timeframe"][0]["primary_timeframe"] == "15m"
    assert report["recent_decisions"][0]["simulated"] is True


# ---------------------------------------------------------------------------
# News: parsing fixtures (synthetic), classification, mapping, gating
# ---------------------------------------------------------------------------

# SYNTHETIC test fixture — invented headlines for parser tests only.
RSS_FIXTURE = """<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0"><channel>
<title>Synthetic Test Feed</title>
<item><title>Federal Reserve FOMC interest rate decision</title>
<link>https://example.invalid/fomc</link>
<pubDate>Mon, 14 Dec 2026 14:30:00 GMT</pubDate>
<description>Synthetic fixture item.</description></item>
<item><title>NVIDIA earnings beat expectations</title>
<link>https://example.invalid/nvda</link>
<pubDate>Mon, 14 Dec 2026 13:00:00 GMT</pubDate>
<description>Synthetic fixture item about NVDA.</description></item>
</channel></rss>"""

ATOM_FIXTURE = """<?xml version="1.0" encoding="UTF-8"?>
<feed xmlns="http://www.w3.org/2005/Atom">
<entry><title>Bitcoin reportedly may rally, analysts say</title>
<link href="https://example.invalid/btc"/>
<published>2026-12-14T14:00:00Z</published>
<summary>Synthetic speculation fixture.</summary></entry>
</feed>"""


def test_rss_and_atom_parsing_fixtures():
    items = parse_feed_xml(RSS_FIXTURE, "Federal Reserve",
                           "https://www.federalreserve.gov/feeds/x.xml")
    assert len(items) == 2
    assert items[0]["published_at"] == datetime(
        2026, 12, 14, 14, 30, tzinfo=timezone.utc)
    atom = parse_feed_xml(ATOM_FIXTURE, "Example Blog",
                          "https://example.invalid/feed")
    assert atom[0]["url"] == "https://example.invalid/btc"
    with pytest.raises(ValueError):
        parse_feed_xml("<rss><unclosed>", "X", "https://example.invalid")


def test_news_classification_and_asset_mapping():
    fed = classify_item(parse_feed_xml(
        RSS_FIXTURE, "Federal Reserve",
        "https://www.federalreserve.gov/feeds/x.xml")[0])
    assert fed["classification"] == "confirmed"  # official source
    assert "central_bank" in fed["macro_tags"]
    assert fed["high_impact"] is True
    assert fed["relevance_score"] >= 50

    nvda = classify_item(parse_feed_xml(
        RSS_FIXTURE, "Example Wire", "https://example.invalid/rss")[1])
    assert nvda["affected_assets"] == ["NVDA"]
    assert nvda["classification"] == "unverified"

    btc = classify_item(parse_feed_xml(
        ATOM_FIXTURE, "Example Blog", "https://example.invalid/feed")[0])
    assert btc["affected_assets"] == ["BTC"]
    assert btc["classification"] == "speculation"


def test_news_keyword_word_boundaries():
    item = classify_item({
        "title": "Whether metadata standards change",
        "summary": None, "source": "Example",
        "source_url": "https://example.invalid/rss",
        "url": None, "published_at": NOW})
    assert item["affected_assets"] == []  # no ether/meta false hits


def test_news_gate_window_and_wait_forcing():
    items = [classify_item(parse_feed_xml(
        RSS_FIXTURE, "Federal Reserve",
        "https://www.federalreserve.gov/feeds/x.xml")[0])]
    # Published 14:30, now 15:00 -> inside 2h window, macro affects BTC.
    risk = news_risk_for("BTC", items, NOW, gate_window_hours=2.0)
    assert risk["level"] == "high"
    decision = apply_news_gate(decision_dict(), risk)
    assert decision["decision"] == "WAIT"
    assert "NEWS_RISK_HIGH" in decision["reason_codes"]
    assert decision["evidence_score"] == 70  # never tilted
    # Outside the window: no gate.
    later = NOW + timedelta(hours=3)
    assert news_risk_for("BTC", items, later)["level"] == "none"
    # Direct-asset item does not gate an unrelated asset.
    nvda = [classify_item(parse_feed_xml(
        RSS_FIXTURE, "Example Wire", "https://example.invalid/rss")[1])]
    assert news_risk_for("BTC", nvda, NOW)["level"] == "none"
    assert news_risk_for("NVDA", nvda, NOW)["level"] == "high"


async def test_news_service_cache_failure_and_stale_states():
    calls = {"n": 0}

    def handler(request):
        calls["n"] += 1
        if calls["n"] == 1:
            return httpx.Response(200, text=RSS_FIXTURE)
        return httpx.Response(503, text="down")

    clock = FakeClock(NOW)
    service = NewsService(
        feeds=[("Federal Reserve",
                "https://www.federalreserve.gov/feeds/x.xml")],
        ttl_seconds=2700, clock=clock.dt,
        transport=httpx.MockTransport(handler))
    first = await service.get_news()
    assert first["status"] == "ok" and len(first["items"]) == 2
    assert first["credits_spent"] == 0
    assert first["events"]["status"] == "unavailable"
    second = await service.get_news()  # cache hit, no refetch
    assert calls["n"] == 1 and second["feeds"][0]["cache_hit"] is True
    third = await service.get_news(refresh=True)  # feed down -> stale
    assert third["feeds"][0]["status"] == "stale"
    assert len(third["items"]) == 2  # last good items, labelled stale
    await service.aclose()

    down = NewsService(
        feeds=[("Example", "https://example.invalid/rss")],
        clock=clock.dt,
        transport=httpx.MockTransport(
            lambda request: httpx.Response(500, text="err")))
    payload = await down.get_news()
    assert payload["status"] == "unavailable"
    assert payload["items"] == []
    assert payload["feeds"][0]["status"] == "unavailable"
    await down.aclose()


def test_news_feed_config_and_manual_events():
    assert parse_feed_config("") is None       # defaults
    assert parse_feed_config("off") == []      # disabled
    feeds = parse_feed_config("Fed|https://example.invalid/a,"
                              "https://example.invalid/b")
    assert feeds[0] == ("Fed", "https://example.invalid/a")
    assert manual_events("")["status"] == "unavailable"
    manual = manual_events(
        '[{"title": "Operator-verified event", '
        '"starts_at": "2026-12-15T14:30:00Z", "assets": ["BTC", "XXX"],'
        ' "source": "operator"}]')
    assert manual["status"] == "manual"
    assert manual["items"][0]["affected_assets"] == ["BTC"]
    assert manual_events("not json")["status"] == "unavailable"


# ---------------------------------------------------------------------------
# Endpoints (mocked provider + disabled news in tests)
# ---------------------------------------------------------------------------

@pytest.fixture
def client(monkeypatch):
    service, transport, clock = make_service(time_series_handler(ROWS))
    monkeypatch.setattr(main.market_module, "service", service)
    main.rate_limiter.reset()
    monkeypatch.setattr(settings, "atlas_api_shared_secret", "")
    with TestClient(main.app) as test_client:
        yield test_client, transport, service, clock
    main.rate_limiter.reset()


def test_phase3_endpoints_zero_credit_states(client):
    test_client, transport, service, _ = client
    history = test_client.get(
        "/api/v1/assets/BTC/history-patterns",
        params={"asset_class": "crypto"})
    assert history.status_code == 200
    body = history.json()
    assert body["credits_spent"] == 0
    assert body["daily"]["status"] == "insufficient_history"

    performance = test_client.get("/api/v1/performance")
    assert performance.status_code == 200
    perf = performance.json()
    assert perf["summary"]["total_recorded"] == 0
    assert perf["actual"]["recorded"] == 0
    assert perf["warnings"]

    news = test_client.get("/api/v1/news")
    assert news.status_code == 200
    assert news.json()["status"] == "disabled"  # tests inject no feeds
    assert news.json()["credits_spent"] == 0
    assert transport.requests == []  # nothing spent provider credits


def test_analysis_records_decision_and_persists_candles(client):
    test_client, transport, service, _ = client
    response = test_client.get(
        "/api/v1/assets/BTC/analysis",
        params={"asset_class": "crypto", "interval": "15m"})
    assert response.status_code == 200
    assert response.json()["decision_report"]["news_risk"]["level"] \
        == "none"
    # Fetched candles persisted; decision recorded (simulated).
    assert service.db.stored_intervals("BTC", "crypto")
    decisions = service.db.list_decisions(symbol="BTC")
    assert len(decisions) == 1
    assert decisions[0]["source"] == "analysis"
    assert decisions[0]["simulated"] is True
    perf = test_client.get("/api/v1/performance").json()
    assert perf["summary"]["total_recorded"] == 1
