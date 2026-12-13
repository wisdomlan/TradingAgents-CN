"""
交易时间判断工具模块

提供统一的交易时间判断逻辑，用于判断当前是否在A股交易时间内。

休市判断优先使用交易日历（trade_calendar 集合）：
- 日历有数据时，节假日同样判定为休市；
- 日历缺失或数据库不可用时，回退为“周一至周五”，保证不阻塞既有功能。

交易日历由 TradingCalendarService 维护，本模块只做同步读取并缓存。
"""

from datetime import date, datetime, time as dtime
from typing import Optional, Set
from zoneinfo import ZoneInfo

from app.core.config import settings

# 交易日缓存: {"open_days": set[str], "loaded_at": datetime, "years": set[int]}
_CALENDAR_CACHE: dict = {}
_CACHE_TTL_SECONDS = 3600


def _load_open_days_sync(year: int) -> Optional[Set[str]]:
    """同步读取某年的开市日集合，失败返回 None（调用方回退工作日）。

    使用带 TTL 的进程内缓存，避免判断交易时间时频繁访问数据库。
    """
    now = datetime.now()
    cached = _CALENDAR_CACHE.get("open_days")
    loaded_at = _CALENDAR_CACHE.get("loaded_at")
    years = _CALENDAR_CACHE.get("years") or set()

    if (
        cached is not None
        and loaded_at is not None
        and year in years
        and (now - loaded_at).total_seconds() < _CACHE_TTL_SECONDS
    ):
        return cached

    try:
        from app.core.database import get_mongo_db_sync

        db = get_mongo_db_sync()
        docs = db.trade_calendar.find(
            {
                "exchange": "SSE",
                "cal_date": {"$gte": f"{year}-01-01", "$lte": f"{year}-12-31"},
                "is_open": True,
            },
            {"cal_date": 1, "_id": 0},
        )
        open_days = {d["cal_date"] for d in docs if d.get("cal_date")}
    except Exception:
        return None

    if not open_days:
        # 该年无数据：缓存空集合以回退工作日，但记录年份避免反复查询
        _CALENDAR_CACHE.update(
            {"open_days": set(), "loaded_at": now, "years": years | {year}}
        )
        return None

    _CALENDAR_CACHE.update({"open_days": open_days, "loaded_at": now, "years": years | {year}})
    return open_days


def refresh_trading_calendar_cache():
    """清空交易日缓存（日历同步后调用）。"""
    _CALENDAR_CACHE.clear()


def is_trading_day(day: Optional[date] = None) -> bool:
    """判断是否为 A 股交易日。

    优先使用交易日历；无日历数据时回退为工作日判断。
    """
    day = day or datetime.now(ZoneInfo(settings.TIMEZONE)).date()

    # 周末一定不是交易日（无需查库）
    if day.weekday() > 4:
        return False

    open_days = _load_open_days_sync(day.year)
    if open_days is None:
        # 回退：工作日即视为开市
        return True
    return day.strftime("%Y-%m-%d") in open_days


def is_trading_time(now: Optional[datetime] = None) -> bool:
    """
    判断是否在A股交易时间或收盘后缓冲期

    交易时间：
    - 上午：9:30-11:30
    - 下午：13:00-15:00
    - 收盘后缓冲期：15:00-15:30（确保获取到收盘价）

    收盘后缓冲期说明：
    - 交易时间结束后继续获取30分钟
    - 假设6分钟一次，可以增加5次同步机会
    - 大大降低错过收盘价的风险

    Args:
        now: 指定时间，默认为当前时间（使用配置的时区）

    Returns:
        bool: 是否在交易时间内
    """
    tz = ZoneInfo(settings.TIMEZONE)
    now = now or datetime.now(tz)

    # 交易日判断（周末 + 节假日）
    if not is_trading_day(now.date()):
        return False

    t = now.time()

    # 上交所/深交所常规交易时段
    morning = dtime(9, 30)
    noon = dtime(11, 30)
    afternoon_start = dtime(13, 0)
    # 收盘后缓冲期（延长30分钟到15:30）
    buffer_end = dtime(15, 30)

    return (morning <= t <= noon) or (afternoon_start <= t <= buffer_end)


def is_strict_trading_time(now: Optional[datetime] = None) -> bool:
    """
    判断是否在严格的A股交易时间内（不包含缓冲期）

    交易时间：
    - 上午：9:30-11:30
    - 下午：13:00-15:00

    Args:
        now: 指定时间，默认为当前时间（使用配置的时区）

    Returns:
        bool: 是否在严格交易时间内
    """
    tz = ZoneInfo(settings.TIMEZONE)
    now = now or datetime.now(tz)

    if not is_trading_day(now.date()):
        return False

    t = now.time()

    # 上交所/深交所常规交易时段
    morning = dtime(9, 30)
    noon = dtime(11, 30)
    afternoon_start = dtime(13, 0)
    afternoon_end = dtime(15, 0)

    return (morning <= t <= noon) or (afternoon_start <= t <= afternoon_end)


def is_pre_market_time(now: Optional[datetime] = None) -> bool:
    """
    判断是否在盘前时间（9:00-9:30）

    Args:
        now: 指定时间，默认为当前时间（使用配置的时区）

    Returns:
        bool: 是否在盘前时间
    """
    tz = ZoneInfo(settings.TIMEZONE)
    now = now or datetime.now(tz)

    if not is_trading_day(now.date()):
        return False

    t = now.time()
    pre_market_start = dtime(9, 0)
    pre_market_end = dtime(9, 30)

    return pre_market_start <= t < pre_market_end


def is_after_market_time(now: Optional[datetime] = None) -> bool:
    """
    判断是否在盘后时间（15:00-15:30）

    Args:
        now: 指定时间，默认为当前时间（使用配置的时区）

    Returns:
        bool: 是否在盘后时间
    """
    tz = ZoneInfo(settings.TIMEZONE)
    now = now or datetime.now(tz)

    if not is_trading_day(now.date()):
        return False

    t = now.time()
    after_market_start = dtime(15, 0)
    after_market_end = dtime(15, 30)

    return after_market_start <= t <= after_market_end


def get_trading_status(now: Optional[datetime] = None) -> str:
    """
    获取当前交易状态

    Args:
        now: 指定时间，默认为当前时间（使用配置的时区）

    Returns:
        str: 交易状态
            - "pre_market": 盘前
            - "morning_session": 上午交易时段
            - "noon_break": 午间休市
            - "afternoon_session": 下午交易时段
            - "after_market": 盘后缓冲期
            - "closed": 休市
    """
    tz = ZoneInfo(settings.TIMEZONE)
    now = now or datetime.now(tz)

    # 非交易日（周末/节假日）
    if not is_trading_day(now.date()):
        return "closed"

    t = now.time()

    # 定义时间点
    pre_market_start = dtime(9, 0)
    morning_start = dtime(9, 30)
    noon = dtime(11, 30)
    afternoon_start = dtime(13, 0)
    afternoon_end = dtime(15, 0)
    after_market_end = dtime(15, 30)

    # 判断状态
    if pre_market_start <= t < morning_start:
        return "pre_market"
    elif morning_start <= t <= noon:
        return "morning_session"
    elif noon < t < afternoon_start:
        return "noon_break"
    elif afternoon_start <= t <= afternoon_end:
        return "afternoon_session"
    elif afternoon_end < t <= after_market_end:
        return "after_market"
    else:
        return "closed"
