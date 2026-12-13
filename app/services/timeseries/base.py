"""
时序存储抽象

为 K 线（尤其是分钟线）提供统一的读写接口，底层可切换：

- MongoTimeSeriesStore  : 默认实现，复用现有 MongoDB，零额外依赖
- ClickHouseTimeSeriesStore : 通过 TIMESERIES_BACKEND=clickhouse 启用，
                              适合分钟级/逐笔等高频数据的列式压缩存储与聚合查询

两者遵循同一份文档结构（见 `BAR_FIELDS`），因此上层业务代码无需感知后端差异，
也便于后续做冷热分离（热数据 ClickHouse，冷数据归档 MongoDB/对象存储）。
"""
from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Any, Dict, List, Optional, Sequence

# 统一 K 线文档字段
BAR_FIELDS: Dict[str, type] = {
    "symbol": str,
    "trade_date": str,      # YYYY-MM-DD
    "bar_time": str,        # 分钟线为 YYYY-MM-DD HH:MM:SS，日线可为空
    "period": str,          # 1m/5m/15m/30m/60m/daily/weekly/monthly
    "data_source": str,     # tushare/akshare/baostock
    "market": str,          # CN/HK/US
    "open": float,
    "high": float,
    "low": float,
    "close": float,
    "pre_close": float,
    "volume": float,
    "amount": float,
}


class TimeSeriesStore(ABC):
    """K 线时序存储接口"""

    backend: str = "unknown"

    @abstractmethod
    async def initialize(self) -> None:
        """建立连接、创建表/索引"""

    @abstractmethod
    async def upsert_bars(self, bars: Sequence[Dict[str, Any]]) -> int:
        """写入或更新 K 线，返回受影响条数"""

    @abstractmethod
    async def query_bars(
        self,
        symbol: str,
        period: str,
        start_date: Optional[str] = None,
        end_date: Optional[str] = None,
        data_source: Optional[str] = None,
        limit: int = 5000,
        ascending: bool = True,
    ) -> List[Dict[str, Any]]:
        """按条件查询 K 线"""

    @abstractmethod
    async def latest_bar(
        self, symbol: str, period: str, data_source: Optional[str] = None
    ) -> Optional[Dict[str, Any]]:
        """取最新一条 K 线（增量同步用）"""

    @abstractmethod
    async def delete_bars(
        self,
        symbol: str,
        period: str,
        start_date: Optional[str] = None,
        end_date: Optional[str] = None,
    ) -> int:
        """删除 K 线（数据修复用）"""

    @abstractmethod
    async def stats(self) -> Dict[str, Any]:
        """存储统计信息"""

    @abstractmethod
    async def health_check(self) -> Dict[str, Any]:
        """健康检查"""

    # 聚合：默认实现基于 query_bars，ClickHouse 可覆写为下推查询
    async def aggregate(
        self,
        symbol: str,
        period: str,
        target_period: str,
        start_date: Optional[str] = None,
        end_date: Optional[str] = None,
        limit: int = 5000,
    ) -> List[Dict[str, Any]]:
        """把细周期 K 线聚合为粗周期（如 1m -> 5m/15m/30m/60m/daily）。"""
        bars = await self.query_bars(
            symbol=symbol,
            period=period,
            start_date=start_date,
            end_date=end_date,
            limit=limit,
            ascending=True,
        )
        return aggregate_bars(bars, target_period)


# ---------------------------------------------------------------------- #
# 周期聚合（后端无关）
# ---------------------------------------------------------------------- #
PERIOD_MINUTES = {"1m": 1, "5m": 5, "15m": 15, "30m": 30, "60m": 60}


def _bucket_key(bar: Dict[str, Any], target_period: str) -> Optional[str]:
    """计算聚合桶的 key"""
    if target_period in ("daily", "weekly", "monthly"):
        return bar.get("trade_date") or (bar.get("bar_time") or "")[:10]

    minutes = PERIOD_MINUTES.get(target_period)
    if minutes is None:
        return None
    bar_time = bar.get("bar_time") or ""
    if len(bar_time) < 16:
        return None
    # A 股交易时段: 09:30-11:30, 13:00-15:00
    hour = int(bar_time[11:13])
    minute = int(bar_time[14:16])
    total = hour * 60 + minute
    # 以 9:30 为起点的上午桶，以 13:00 为起点的下午桶
    if total <= 11 * 60 + 30:
        offset = total - (9 * 60 + 30)
        bucket = (9 * 60 + 30) + (offset // minutes) * minutes if offset >= 0 else total
    else:
        offset = total - 13 * 60
        bucket = 13 * 60 + (offset // minutes) * minutes if offset >= 0 else total
    return f"{bar_time[:10]} {bucket // 60:02d}:{bucket % 60:02d}:00"


def aggregate_bars(bars: Sequence[Dict[str, Any]], target_period: str) -> List[Dict[str, Any]]:
    """把 K 线聚合到目标周期。

    聚合规则：open 取首条、high 取最大、low 取最小、close 取末条、
    volume/amount 求和。
    """
    if not bars:
        return []

    buckets: Dict[str, Dict[str, Any]] = {}
    order: List[str] = []
    for bar in bars:
        key = _bucket_key(bar, target_period)
        if key is None:
            continue
        if key not in buckets:
            buckets[key] = {
                "symbol": bar.get("symbol"),
                "period": target_period,
                "bar_time": key if target_period not in ("daily", "weekly", "monthly") else None,
                "trade_date": key[:10],
                "open": bar.get("open"),
                "high": bar.get("high"),
                "low": bar.get("low"),
                "close": bar.get("close"),
                "pre_close": bar.get("pre_close"),
                "volume": 0.0,
                "amount": 0.0,
                "data_source": bar.get("data_source"),
                "market": bar.get("market"),
                "bar_count": 0,
            }
            order.append(key)
        bucket = buckets[key]
        high = bar.get("high")
        low = bar.get("low")
        if high is not None:
            bucket["high"] = high if bucket["high"] is None else max(bucket["high"], high)
        if low is not None:
            bucket["low"] = low if bucket["low"] is None else min(bucket["low"], low)
        if bar.get("close") is not None:
            bucket["close"] = bar.get("close")
        bucket["volume"] = (bucket["volume"] or 0) + (bar.get("volume") or 0)
        bucket["amount"] = (bucket["amount"] or 0) + (bar.get("amount") or 0)
        bucket["bar_count"] += 1

    result = [buckets[k] for k in order]
    # 日线及以上补算涨跌幅所需的前收：取上一根聚合 bar 的 close
    if target_period in ("daily", "weekly", "monthly"):
        for i, bar in enumerate(result):
            if i > 0:
                bar["pre_close"] = result[i - 1]["close"]
    return result
