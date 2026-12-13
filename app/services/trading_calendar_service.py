#!/usr/bin/env python3
"""
交易日历服务

提供统一的 A 股交易日历：同步、查询、偏移计算。

集合 trade_calendar 文档结构::

    {
        "exchange": "SSE",           # SSE/SZSE/BSE
        "cal_date": "2024-01-05",     # YYYY-MM-DD
        "is_open": True,             # 是否开市
        "pretrade_date": "2024-01-04",
        "source": "tushare",
        "updated_at": datetime
    }

设计要点：
- 日历按年懒加载进内存，避免每次判断都打数据库。
- 数据库缺数据时回退到“工作日”判断并记录告警，保证模拟盘等既有功能不被阻塞。
- 支持 Tushare（首选）与 AKShare（备选）两种来源。
"""
from __future__ import annotations

import asyncio
import logging
from datetime import date, datetime, timedelta
from typing import Any, Dict, List, Optional, Set, Tuple

from app.core.database import get_mongo_db
from app.utils.market_time import normalize_trade_date, to_compact_date
from app.utils.timezone import now_tz

logger = logging.getLogger(__name__)


class TradingCalendarService:
    """交易日历服务"""

    def __init__(self, exchange: str = "SSE"):
        self.collection_name = "trade_calendar"
        self.exchange = exchange
        self.db = None
        self.collection = None

        # year -> 开市日期集合
        self._open_cache: Dict[Tuple[str, int], Set[str]] = {}
        # year -> 是否已从数据库加载过
        self._loaded_years: Set[Tuple[str, int]] = set()
        # 已经告警过的回退年份，避免刷日志
        self._fallback_warned: Set[int] = set()

    # ------------------------------------------------------------------ #
    # 初始化
    # ------------------------------------------------------------------ #
    async def initialize(self):
        """初始化数据库连接"""
        try:
            self.db = get_mongo_db()
            self.collection = self.db[self.collection_name]
            await self._ensure_indexes()
            logger.info("✅ 交易日历服务初始化成功")
        except Exception as e:
            logger.error(f"❌ 交易日历服务初始化失败: {e}")
            raise

    async def _ensure_indexes(self):
        """确保必要的索引存在"""
        try:
            await self.collection.create_index(
                [("exchange", 1), ("cal_date", 1)],
                unique=True,
                name="exchange_date_unique",
                background=True,
            )
            await self.collection.create_index(
                [("cal_date", 1), ("is_open", 1)],
                name="date_open_index",
                background=True,
            )
            await self.collection.create_index(
                [("is_open", 1), ("cal_date", 1)],
                name="open_date_index",
                background=True,
            )
        except Exception as e:
            logger.warning(f"⚠️ 交易日历索引创建告警（可能已存在）: {e}")

    # ------------------------------------------------------------------ #
    # 同步
    # ------------------------------------------------------------------ #
    async def sync_from_tushare(
        self,
        start_date: Optional[str] = None,
        end_date: Optional[str] = None,
        exchange: Optional[str] = None,
    ) -> Dict[str, Any]:
        """从 Tushare 同步交易日历。

        Args:
            start_date: 开始日期，默认当年 1 月 1 日
            end_date: 结束日期，默认次年 12 月 31 日
            exchange: 交易所，默认使用实例的 exchange

        Returns:
            统计字典 {"success", "source", "upserted", "total", "skipped"}
        """
        exchange = exchange or self.exchange
        today = now_tz().date()
        start_date = start_date or f"{today.year}-01-01"
        end_date = end_date or f"{today.year + 1}-12-31"

        try:
            from tradingagents.dataflows.providers.china.tushare import get_tushare_provider

            provider = get_tushare_provider()
            if provider is None or getattr(provider, "api", None) is None:
                return {
                    "success": False,
                    "source": "tushare",
                    "message": "Tushare 未配置或不可用",
                }

            df = await asyncio.to_thread(
                provider.api.trade_cal,
                exchange=exchange,
                start_date=to_compact_date(start_date),
                end_date=to_compact_date(end_date),
            )
            if df is None or getattr(df, "empty", True):
                return {"success": False, "source": "tushare", "message": "Tushare 返回空数据"}

            records = []
            for _, row in df.iterrows():
                cal_date = normalize_trade_date(row.get("cal_date"))
                if not cal_date:
                    continue
                records.append(
                    {
                        "exchange": exchange,
                        "cal_date": cal_date,
                        "is_open": str(row.get("is_open")) == "1",
                        "pretrade_date": normalize_trade_date(row.get("pretrade_date")),
                        "source": "tushare",
                        "updated_at": now_tz(),
                    }
                )

            saved = await self._bulk_upsert(records)
            self.clear_cache()
            logger.info(f"📅 交易日历同步完成（Tushare）: {saved} 条 [{start_date} ~ {end_date}]")
            return {
                "success": True,
                "source": "tushare",
                "exchange": exchange,
                "start_date": start_date,
                "end_date": end_date,
                "upserted": saved,
                "total": len(records),
            }

        except Exception as e:
            logger.error(f"❌ 从 Tushare 同步交易日历失败: {e}")
            return {"success": False, "source": "tushare", "message": str(e)}

    async def sync_from_akshare(
        self,
        start_date: Optional[str] = None,
        end_date: Optional[str] = None,
    ) -> Dict[str, Any]:
        """从 AKShare 同步交易日历（备选来源）。

        AKShare 的 tool_trade_date_hist_sina 只返回“开市日”列表，
        因此据此在日期区间内标记 is_open。
        """
        today = now_tz().date()
        start_date = start_date or f"{today.year - 1}-01-01"
        end_date = end_date or f"{today.year + 1}-12-31"
        start = datetime.strptime(normalize_trade_date(start_date), "%Y-%m-%d").date()
        end = datetime.strptime(normalize_trade_date(end_date), "%Y-%m-%d").date()

        try:
            import akshare as ak

            df = await asyncio.to_thread(ak.tool_trade_date_hist_sina)
            if df is None or getattr(df, "empty", True):
                return {"success": False, "source": "akshare", "message": "AKShare 返回空数据"}

            open_dates = set()
            for value in df["trade_date"]:
                normalized = normalize_trade_date(value)
                if normalized:
                    open_dates.add(normalized)

            records = []
            cursor = start
            pretrade = None
            while cursor <= end:
                cal_date = cursor.strftime("%Y-%m-%d")
                is_open = cal_date in open_dates
                records.append(
                    {
                        "exchange": self.exchange,
                        "cal_date": cal_date,
                        "is_open": is_open,
                        "pretrade_date": pretrade,
                        "source": "akshare",
                        "updated_at": now_tz(),
                    }
                )
                if is_open:
                    pretrade = cal_date
                cursor += timedelta(days=1)

            saved = await self._bulk_upsert(records)
            self.clear_cache()
            logger.info(f"📅 交易日历同步完成（AKShare）: {saved} 条 [{start_date} ~ {end_date}]")
            return {
                "success": True,
                "source": "akshare",
                "exchange": self.exchange,
                "start_date": start_date,
                "end_date": end_date,
                "upserted": saved,
                "total": len(records),
            }

        except Exception as e:
            logger.error(f"❌ 从 AKShare 同步交易日历失败: {e}")
            return {"success": False, "source": "akshare", "message": str(e)}

    async def sync(
        self,
        start_date: Optional[str] = None,
        end_date: Optional[str] = None,
        source: str = "auto",
    ) -> Dict[str, Any]:
        """同步交易日历，auto 模式下 Tushare 失败则降级 AKShare。"""
        if self.collection is None:
            await self.initialize()

        if source in ("tushare", "auto"):
            result = await self.sync_from_tushare(start_date, end_date)
            if result.get("success") or source == "tushare":
                return result
            logger.warning("⚠️ Tushare 交易日历同步失败，尝试 AKShare 备用源")

        return await self.sync_from_akshare(start_date, end_date)

    async def _bulk_upsert(self, records: List[Dict[str, Any]]) -> int:
        """批量 upsert 日历记录"""
        if not records:
            return 0
        from pymongo import UpdateOne

        operations = [
            UpdateOne(
                {"exchange": r["exchange"], "cal_date": r["cal_date"]},
                {"$set": r},
                upsert=True,
            )
            for r in records
        ]
        result = await self.collection.bulk_write(operations, ordered=False)
        return result.upserted_count + result.modified_count

    # ------------------------------------------------------------------ #
    # 内存缓存
    # ------------------------------------------------------------------ #
    def clear_cache(self):
        """清空内存缓存（同步后调用）"""
        self._open_cache.clear()
        self._loaded_years.clear()
        self._fallback_warned.clear()

    async def _load_year(self, year: int):
        """加载某年的开市日期到缓存"""
        key = (self.exchange, year)
        if key in self._loaded_years:
            return

        open_dates: Set[str] = set()
        try:
            cursor = self.collection.find(
                {
                    "exchange": self.exchange,
                    "cal_date": {"$gte": f"{year}-01-01", "$lte": f"{year}-12-31"},
                    "is_open": True,
                },
                {"cal_date": 1, "_id": 0},
            )
            async for doc in cursor:
                open_dates.add(doc["cal_date"])
        except Exception as e:
            logger.warning(f"⚠️ 读取 {year} 年交易日历失败，使用工作日回退: {e}")

        if not open_dates and year not in self._fallback_warned:
            # 该年无数据：回退为工作日，保证调用方可用
            self._fallback_warned.add(year)
            logger.warning(f"⚠️ {year} 年交易日历为空，暂按工作日判断（请先同步交易日历）")

        self._open_cache[key] = open_dates
        self._loaded_years.add(key)

    async def _open_dates_of_year(self, year: int) -> Set[str]:
        key = (self.exchange, year)
        if key not in self._loaded_years:
            if self.collection is None:
                await self.initialize()
            await self._load_year(year)
        cached = self._open_cache.get(key)
        if cached:
            return cached
        # 空数据回退：当年所有工作日
        cursor = date(year, 1, 1)
        result = set()
        while cursor.year == year:
            if cursor.weekday() < 5:
                result.add(cursor.strftime("%Y-%m-%d"))
            cursor += timedelta(days=1)
        return result

    # ------------------------------------------------------------------ #
    # 查询
    # ------------------------------------------------------------------ #
    async def is_trading_day(self, value) -> bool:
        """判断是否为交易日（周末/节假日均为 False）"""
        normalized = normalize_trade_date(value)
        if not normalized:
            return False
        year = int(normalized[:4])
        return normalized in await self._open_dates_of_year(year)

    async def get_trading_days(
        self, start_date, end_date, limit: Optional[int] = None
    ) -> List[str]:
        """返回区间内的交易日列表（升序）"""
        start = normalize_trade_date(start_date)
        end = normalize_trade_date(end_date)
        if not start or not end or start > end:
            return []

        days: List[str] = []
        for year in range(int(start[:4]), int(end[:4]) + 1):
            for d in sorted(await self._open_dates_of_year(year)):
                if start <= d <= end:
                    days.append(d)
                    if limit and len(days) >= limit:
                        return days
        return days

    async def get_non_trading_days(self, start_date, end_date) -> List[str]:
        """返回区间内的非交易日（周末 + 节假日）"""
        start = normalize_trade_date(start_date)
        end = normalize_trade_date(end_date)
        if not start or not end or start > end:
            return []
        trading = set(await self.get_trading_days(start, end))
        cursor = datetime.strptime(start, "%Y-%m-%d").date()
        end_dt = datetime.strptime(end, "%Y-%m-%d").date()
        result = []
        while cursor <= end_dt:
            d = cursor.strftime("%Y-%m-%d")
            if d not in trading:
                result.append(d)
            cursor += timedelta(days=1)
        return result

    async def offset_trading_day(self, value, n: int = 1) -> Optional[str]:
        """按交易日偏移：n>0 向后，n<0 向前，n=0 返回当日（若非交易日则取下一个交易日）。"""
        normalized = normalize_trade_date(value)
        if not normalized:
            return None
        if n == 0:
            if await self.is_trading_day(normalized):
                return normalized
            n = 1

        step = 1 if n > 0 else -1
        remaining = abs(n)
        cursor = datetime.strptime(normalized, "%Y-%m-%d").date()

        # 先移动到方向上的第一个交易日（不含起始日，除非起始日本身是交易日且 n 表示“第 n 个”）
        while remaining > 0:
            cursor += timedelta(days=step)
            if await self.is_trading_day(cursor):
                remaining -= 1
            # 安全上限：防止日历完全缺失时死循环
            if abs((cursor - datetime.strptime(normalized, "%Y-%m-%d").date()).days) > 3660:
                logger.warning("⚠️ 交易日偏移超出 10 年范围，返回 None")
                return None
        return cursor.strftime("%Y-%m-%d")

    async def next_trading_day(self, value, n: int = 1) -> Optional[str]:
        return await self.offset_trading_day(value, abs(n))

    async def prev_trading_day(self, value, n: int = 1) -> Optional[str]:
        return await self.offset_trading_day(value, -abs(n))

    async def count_trading_days(self, start_date, end_date) -> int:
        """区间内交易日数量"""
        return len(await self.get_trading_days(start_date, end_date))

    async def get_latest_trading_day(self, before=None) -> Optional[str]:
        """获取 before（含）之前最近的交易日；before 默认今天。"""
        normalized = normalize_trade_date(before) or now_tz().strftime("%Y-%m-%d")
        if await self.is_trading_day(normalized):
            return normalized
        return await self.prev_trading_day(normalized, 1)

    async def get_calendar(
        self,
        start_date,
        end_date,
        only_open: Optional[bool] = None,
        limit: int = 1000,
    ) -> List[Dict[str, Any]]:
        """从数据库读取日历明细"""
        if self.collection is None:
            await self.initialize()
        start = normalize_trade_date(start_date)
        end = normalize_trade_date(end_date)
        query: Dict[str, Any] = {"exchange": self.exchange}
        if start and end:
            query["cal_date"] = {"$gte": start, "$lte": end}
        if only_open is not None:
            query["is_open"] = only_open

        cursor = (
            self.collection.find(query, {"_id": 0})
            .sort("cal_date", 1)
            .limit(max(1, min(int(limit), 10000)))
        )
        return await cursor.to_list(length=limit)

    async def get_status(self) -> Dict[str, Any]:
        """日历覆盖情况统计"""
        if self.collection is None:
            await self.initialize()
        total = await self.collection.count_documents({"exchange": self.exchange})
        open_count = await self.collection.count_documents(
            {"exchange": self.exchange, "is_open": True}
        )
        first = await self.collection.find_one(
            {"exchange": self.exchange}, sort=[("cal_date", 1)]
        )
        last = await self.collection.find_one(
            {"exchange": self.exchange}, sort=[("cal_date", -1)]
        )
        return {
            "exchange": self.exchange,
            "total_days": total,
            "open_days": open_count,
            "first_date": first.get("cal_date") if first else None,
            "last_date": last.get("cal_date") if last else None,
            "has_data": total > 0,
        }


# ---------------------------------------------------------------------- #
# 全局实例
# ---------------------------------------------------------------------- #
_trading_calendar_service: Optional[TradingCalendarService] = None


async def get_trading_calendar_service() -> TradingCalendarService:
    """获取交易日历服务单例"""
    global _trading_calendar_service
    if _trading_calendar_service is None:
        _trading_calendar_service = TradingCalendarService()
        await _trading_calendar_service.initialize()
    return _trading_calendar_service


async def run_trade_calendar_sync() -> Dict[str, Any]:
    """定时任务入口：同步交易日历并登记 PIT 版本。"""
    service = await get_trading_calendar_service()
    result = await service.sync()

    # 同步后刷新 trading_time 的进程内缓存，使节假日判断立即生效
    try:
        from app.utils.trading_time import refresh_trading_calendar_cache

        refresh_trading_calendar_cache()
    except Exception as e:
        logger.warning(f"⚠️ 刷新交易日缓存失败（忽略）: {e}")

    try:
        from app.services.pit_service import get_pit_service

        pit = await get_pit_service()
        await pit.register_version(
            dataset="trade_calendar",
            metadata={"source": result.get("source"), "upserted": result.get("upserted")},
            note="scheduled trade calendar sync",
        )
    except Exception as e:
        logger.warning(f"⚠️ 交易日历版本登记失败（忽略）: {e}")
    return result
