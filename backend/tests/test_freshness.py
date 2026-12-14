"""Freshness judged against expected interval close, per asset class."""

from datetime import datetime, timedelta, timezone

from app.services.market import (
    classify_candle_freshness,
    classify_quote_freshness,
    expected_latest_candle_open,
)

UTC = timezone.utc
MON_1500 = datetime(2026, 12, 14, 15, 0, tzinfo=UTC)  # Mon 10:00 EST


def series(latest_open: datetime):
    return [{"datetime": latest_open - timedelta(minutes=15)},
            {"datetime": latest_open}]


def test_crypto_15m_current_candle_is_live():
    # Now 15:00, newest candle opened 15:00 (in progress) -> live.
    result = classify_candle_freshness(series(MON_1500), "15m", "crypto", MON_1500)
    assert result["data_status"] == "live"
    assert result["data_age_seconds"] == 0


def test_crypto_15m_one_interval_behind_is_delayed_not_stale():
    latest = MON_1500 - timedelta(minutes=15)
    result = classify_candle_freshness(series(latest), "15m", "crypto", MON_1500)
    assert result["data_status"] == "delayed"


def test_crypto_15m_hours_behind_is_stale():
    latest = MON_1500 - timedelta(hours=3)
    result = classify_candle_freshness(series(latest), "15m", "crypto", MON_1500)
    assert result["data_status"] == "stale"
    assert result["data_age_seconds"] == 3 * 3600


def test_crypto_daily_today_is_live():
    latest = datetime(2026, 12, 14, tzinfo=UTC)
    result = classify_candle_freshness(series(latest), "1D", "crypto", MON_1500)
    assert result["data_status"] == "live"


def test_stock_intraday_during_session_live():
    # 15m candles from 9:30 ET = 14:30 UTC; at 15:00 UTC expected open 15:00.
    expected, is_open = expected_latest_candle_open(MON_1500, "15m", "stock")
    assert is_open is True
    assert expected == MON_1500
    result = classify_candle_freshness(series(MON_1500), "15m", "stock", MON_1500)
    assert result["data_status"] == "live"


def test_stock_after_close_latest_session_is_delayed_not_stale():
    # Monday 23:00 UTC (18:00 EST, market closed). Last 15m candle 20:45 UTC
    # (15:45 ET). Old logic called this stale; it is latest-available.
    now = datetime(2026, 12, 14, 23, 0, tzinfo=UTC)
    latest = datetime(2026, 12, 14, 20, 45, tzinfo=UTC)
    result = classify_candle_freshness(series(latest), "15m", "stock", now)
    assert result["data_status"] == "delayed"
    assert "Market closed" in result["freshness_note"]


def test_stock_weekend_friday_data_is_delayed():
    saturday = datetime(2026, 12, 12, 15, 0, tzinfo=UTC)
    friday_last = datetime(2026, 12, 11, 20, 45, tzinfo=UTC)
    result = classify_candle_freshness(series(friday_last), "15m", "stock", saturday)
    assert result["data_status"] == "delayed"


def test_stock_missing_todays_session_is_stale():
    # Monday mid-session but newest candle is Friday's close.
    friday_last = datetime(2026, 12, 11, 20, 45, tzinfo=UTC)
    result = classify_candle_freshness(series(friday_last), "15m", "stock", MON_1500)
    assert result["data_status"] == "stale"


def test_stock_daily_yesterday_during_session_is_delayed():
    latest = datetime(2026, 12, 11, tzinfo=UTC)  # Friday daily
    result = classify_candle_freshness(series(latest), "1D", "stock", MON_1500)
    assert result["data_status"] == "delayed"


def test_empty_series_unavailable():
    result = classify_candle_freshness([], "15m", "crypto", MON_1500)
    assert result["data_status"] == "unavailable"


def test_quote_freshness_thresholds():
    assert classify_quote_freshness(MON_1500, "crypto", MON_1500)["data_status"] == "live"
    old = MON_1500 - timedelta(minutes=20)
    assert classify_quote_freshness(old, "crypto", MON_1500)["data_status"] == "delayed"
    older = MON_1500 - timedelta(hours=5)
    assert classify_quote_freshness(older, "crypto", MON_1500)["data_status"] == "stale"
