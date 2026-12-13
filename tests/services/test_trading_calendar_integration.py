"""
交易日历接入与 PIT 自动登记测试

覆盖：
- trading_time 优先使用交易日历（节假日休市），日历缺失时回退工作日
- 缓存 TTL 与手动刷新
- PIT register_version_safely 在失败时不抛异常
"""
from __future__ import annotations

from datetime import datetime
from zoneinfo import ZoneInfo

import pytest

import app.utils.trading_time as trading_time


# --------------------------------------------------------------------- #
# 交易日历接入
# --------------------------------------------------------------------- #
@pytest.fixture(autouse=True)
def _reset_cache():
    trading_time.refresh_trading_calendar_cache()
    yield
    trading_time.refresh_trading_calendar_cache()


def _now_at(hour: int, minute: int = 0, weekday_date=(2024, 1, 3)):
    tz = ZoneInfo("Asia/Shanghai")
    return datetime(*weekday_date, hour, minute, tzinfo=tz)


def test_holiday_is_closed_when_calendar_has_data(monkeypatch):
    """2024-02-12 是春节假期（周三），日历有数据时应判为休市。"""
    open_days = {"2024-01-02", "2024-01-03", "2024-02-19"}
    monkeypatch.setattr(trading_time, "_load_open_days_sync", lambda year: open_days)

    now = _now_at(10, 0, weekday_date=(2024, 2, 12))
    assert trading_time.is_trading_day(now.date()) is False
    assert trading_time.is_trading_time(now) is False
    assert trading_time.get_trading_status(now) == "closed"

    # 正常交易日仍为交易时段
    normal = _now_at(10, 0, weekday_date=(2024, 1, 3))
    assert trading_time.is_trading_time(normal) is True


def test_weekend_is_closed_without_querying(monkeypatch):
    called = {"n": 0}

    def _fail(year):
        called["n"] += 1
        raise AssertionError("周末不应查询交易日历")

    monkeypatch.setattr(trading_time, "_load_open_days_sync", _fail)
    now = _now_at(10, 0, weekday_date=(2024, 1, 6))  # 周六
    assert trading_time.is_trading_day(now.date()) is False
    assert called["n"] == 0


def test_fallback_to_weekday_when_calendar_empty(monkeypatch):
    """日历无数据（返回 None）时回退为工作日判断。"""
    monkeypatch.setattr(trading_time, "_load_open_days_sync", lambda year: None)

    wednesday = _now_at(10, 0, weekday_date=(2024, 1, 3))
    assert trading_time.is_trading_day(wednesday.date()) is True
    assert trading_time.is_trading_time(wednesday) is True

    saturday = _now_at(10, 0, weekday_date=(2024, 1, 6))
    assert trading_time.is_trading_day(saturday.date()) is False


def test_time_window_boundaries(monkeypatch):
    monkeypatch.setattr(trading_time, "_load_open_days_sync", lambda year: {"2024-01-03"})

    assert trading_time.is_trading_time(_now_at(9, 29)) is False
    assert trading_time.is_trading_time(_now_at(9, 30)) is True
    assert trading_time.is_trading_time(_now_at(11, 30)) is True
    assert trading_time.is_trading_time(_now_at(12, 0)) is False
    assert trading_time.is_trading_time(_now_at(15, 30)) is True  # 收盘缓冲期
    assert trading_time.is_trading_time(_now_at(15, 31)) is False

    assert trading_time.is_strict_trading_time(_now_at(15, 10)) is False
    assert trading_time.is_after_market_time(_now_at(15, 10)) is True
    assert trading_time.is_pre_market_time(_now_at(9, 10)) is True


def test_status_states(monkeypatch):
    monkeypatch.setattr(trading_time, "_load_open_days_sync", lambda year: {"2024-01-03"})
    assert trading_time.get_trading_status(_now_at(9, 10)) == "pre_market"
    assert trading_time.get_trading_status(_now_at(10, 0)) == "morning_session"
    assert trading_time.get_trading_status(_now_at(12, 0)) == "noon_break"
    assert trading_time.get_trading_status(_now_at(14, 0)) == "afternoon_session"
    assert trading_time.get_trading_status(_now_at(15, 10)) == "after_market"
    assert trading_time.get_trading_status(_now_at(16, 0)) == "closed"


def test_cache_refresh_clears_state(monkeypatch):
    calls = {"n": 0}

    def _loader(year):
        calls["n"] += 1
        return {"2024-01-03"}

    monkeypatch.setattr(trading_time, "_load_open_days_sync", _loader)
    # 直接调用 is_trading_day 会走缓存层，这里验证 refresh 会清空缓存结构
    trading_time.is_trading_day(datetime(2024, 1, 3).date())
    trading_time.refresh_trading_calendar_cache()
    assert trading_time._CALENDAR_CACHE == {}


# --------------------------------------------------------------------- #
# PIT 安全登记
# --------------------------------------------------------------------- #
@pytest.mark.asyncio
async def test_register_version_safely_swallows_errors(monkeypatch):
    import app.services.pit_service as pit

    async def _boom():
        raise RuntimeError("db down")

    monkeypatch.setattr(pit, "get_pit_service", _boom)
    result = await pit.register_version_safely("stock_daily_quotes")
    assert result is None


@pytest.mark.asyncio
async def test_register_version_safely_success(monkeypatch):
    import app.services.pit_service as pit

    captured = {}

    class _FakeService:
        async def register_version(self, **kwargs):
            captured.update(kwargs)
            return {"dataset": kwargs["dataset"], "version": 1}

    async def _fake_get():
        return _FakeService()

    monkeypatch.setattr(pit, "get_pit_service", _fake_get)
    result = await pit.register_version_safely(
        "stock_financial_data", metadata={"source": "test"}, note="unit"
    )
    assert result == {"dataset": "stock_financial_data", "version": 1}
    assert captured["note"] == "unit"
    assert captured["metadata"] == {"source": "test"}
