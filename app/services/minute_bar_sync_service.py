#!/usr/bin/env python3
"""
分钟线同步服务

把 1m/5m/15m/30m/60m K 线同步到时序存储（默认 MongoDB 的 kline_bars 集合，
可切换 ClickHouse），并支持在此基础上聚合出更大周期。

流程:
    数据源适配器 get_kline(period=...) -> 标准化为 BAR_FIELDS -> TimeSeriesStore.upsert_bars
"""
from __future__ import annotations

import logging
from datetime import datetime
from typing import Any, Dict, List, Optional, Sequence

from app.services.data_sources.manager import DataSourceManager
from app.services.timeseries import get_time_series_store
from app.utils.market_time import normalize_trade_date
from app.utils.timezone import now_tz

logger = logging.getLogger(__name__)

MINUTE_PERIODS = ("1m", "5m", "15m", "30m", "60m")


class MinuteBarSyncService:
    """分钟线同步"""

    def __init__(self):
        self.store = None
        self.data_source_manager = None

    async def initialize(self):
        if self.store is None:
            self.store = await get_time_series_store()
        if self.data_source_manager is None:
            self.data_source_manager = DataSourceManager()

    async def sync_minute_bars(
        self,
        symbols: Sequence[str],
        periods: Optional[Sequence[str]] = None,
        limit: int = 480,
        adj: Optional[str] = None,
        data_source: Optional[str] = None,
    ) -> Dict[str, Any]:
        """同步分钟线。

        Args:
            symbols: 股票代码列表
            periods: 周期列表，默认 ("1m",)
            limit: 每只股票每周期最多取多少根
            adj: 复权方式 None/qfq/hfq
            data_source: 指定数据源，None 表示按优先级自动选择

        Returns:
            {"success", "periods", "symbols", "saved", "failed", "details"}
        """
        await self.initialize()
        periods = list(periods or ["1m"])
        invalid = [p for p in periods if p not in MINUTE_PERIODS]
        if invalid:
            return {"success": False, "message": f"不支持的分钟周期: {invalid}"}

        saved = 0
        failed: List[Dict[str, str]] = []
        details: Dict[str, int] = {}

        for symbol in symbols:
            for period in periods:
                try:
                    items = await self._fetch_kline(symbol, period, limit, adj, data_source)
                    if not items:
                        failed.append({"symbol": symbol, "period": period, "reason": "无数据"})
                        continue
                    bars = [self._to_bar(symbol, period, item, data_source) for item in items]
                    bars = [b for b in bars if b]
                    count = await self.store.upsert_bars(bars)
                    saved += count
                    details[f"{symbol}:{period}"] = count
                except Exception as e:
                    logger.warning(f"⚠️ 同步分钟线失败 {symbol} {period}: {e}")
                    failed.append({"symbol": symbol, "period": period, "reason": str(e)})

        logger.info(
            f"⏱️ 分钟线同步完成: 保存 {saved} 条, 失败 {len(failed)} 个 (周期={periods})"
        )
        return {
            "success": True,
            "periods": periods,
            "symbols": len(symbols),
            "saved": saved,
            "failed_count": len(failed),
            "failed": failed[:50],
            "details": details,
        }

    async def _fetch_kline(
        self,
        symbol: str,
        period: str,
        limit: int,
        adj: Optional[str],
        data_source: Optional[str],
    ) -> Optional[List[Dict[str, Any]]]:
        """按优先级从适配器取 K 线。"""
        adapters = self.data_source_manager.adapters
        if data_source:
            adapters = [a for a in adapters if a.name == data_source]
        for adapter in adapters:
            try:
                if not adapter.is_available():
                    continue
                items = adapter.get_kline(symbol, period=period, limit=limit, adj=adj)
                if items:
                    return items
            except Exception as e:
                logger.debug(f"数据源 {adapter.name} 获取 {symbol} {period} 失败: {e}")
                continue
        return None

    def _to_bar(
        self,
        symbol: str,
        period: str,
        item: Dict[str, Any],
        data_source: Optional[str],
    ) -> Optional[Dict[str, Any]]:
        """把适配器返回的 {time, open, high, low, close, volume, amount} 标准化。"""
        raw_time = item.get("time")
        trade_date = normalize_trade_date(raw_time)
        if not trade_date:
            return None
        bar_time = str(raw_time)
        # 分钟线需要精确到时分，日线只有日期
        if period in MINUTE_PERIODS and len(bar_time) <= 10:
            return None
        if len(bar_time) == 10:
            bar_time = f"{bar_time} 00:00:00"

        return {
            "symbol": str(symbol).zfill(6),
            "period": period,
            "trade_date": trade_date,
            "bar_time": bar_time,
            "data_source": data_source or "auto",
            "market": "CN",
            "open": item.get("open"),
            "high": item.get("high"),
            "low": item.get("low"),
            "close": item.get("close"),
            "pre_close": item.get("pre_close"),
            "volume": item.get("volume"),
            "amount": item.get("amount"),
        }

    # ------------------------------------------------------------------ #
    # 聚合与查询
    # ------------------------------------------------------------------ #
    async def aggregate_to(
        self,
        symbol: str,
        from_period: str,
        to_period: str,
        start_date: Optional[str] = None,
        end_date: Optional[str] = None,
        limit: int = 20000,
        persist: bool = False,
    ) -> Dict[str, Any]:
        """把细周期聚合成粗周期；persist=True 时同时写回存储。"""
        await self.initialize()
        bars = await self.store.aggregate(
            symbol=symbol,
            period=from_period,
            target_period=to_period,
            start_date=start_date,
            end_date=end_date,
            limit=limit,
        )
        saved = 0
        if persist and bars:
            saved = await self.store.upsert_bars(bars)
        return {
            "symbol": symbol,
            "from_period": from_period,
            "to_period": to_period,
            "count": len(bars),
            "persisted": saved,
            "bars": bars[:500],
        }

    async def query(
        self,
        symbol: str,
        period: str,
        start_date: Optional[str] = None,
        end_date: Optional[str] = None,
        limit: int = 5000,
        ascending: bool = True,
    ) -> List[Dict[str, Any]]:
        await self.initialize()
        return await self.store.query_bars(
            symbol=symbol,
            period=period,
            start_date=start_date,
            end_date=end_date,
            limit=limit,
            ascending=ascending,
        )

    async def status(self) -> Dict[str, Any]:
        await self.initialize()
        store_stats = await self.store.stats()
        health = await self.store.health_check()
        return {"store": store_stats, "health": health, "minute_periods": list(MINUTE_PERIODS)}


_service: Optional[MinuteBarSyncService] = None


async def get_minute_bar_sync_service() -> MinuteBarSyncService:
    global _service
    if _service is None:
        _service = MinuteBarSyncService()
        await _service.initialize()
    return _service
