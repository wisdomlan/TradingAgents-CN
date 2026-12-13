"""
MongoDB 时序存储实现（默认后端）

复用现有的 MongoDB 连接，把 K 线写入独立集合 `kline_bars`，
以 (symbol, period, bar_time, data_source) 作为唯一键，支持幂等 upsert。
"""
from __future__ import annotations

import logging
from typing import Any, Dict, List, Optional, Sequence

from app.core.database import get_mongo_db
from app.utils.market_time import normalize_trade_date
from app.utils.timezone import now_tz

from .base import TimeSeriesStore

logger = logging.getLogger(__name__)

COLLECTION = "kline_bars"


class MongoTimeSeriesStore(TimeSeriesStore):
    """基于 MongoDB 的 K 线存储"""

    backend = "mongodb"

    def __init__(self, collection_name: str = COLLECTION):
        self.collection_name = collection_name
        self.db = None
        self.collection = None

    async def initialize(self) -> None:
        if self.collection is not None:
            return
        self.db = get_mongo_db()
        self.collection = self.db[self.collection_name]
        try:
            await self.collection.create_index(
                [("symbol", 1), ("period", 1), ("bar_time", 1), ("data_source", 1)],
                unique=True,
                name="symbol_period_time_source_unique",
                background=True,
            )
            await self.collection.create_index(
                [("symbol", 1), ("period", 1), ("trade_date", -1)],
                name="symbol_period_date_index",
                background=True,
            )
            await self.collection.create_index(
                [("period", 1), ("trade_date", -1)], name="period_date_index", background=True
            )
        except Exception as e:
            logger.warning(f"⚠️ K 线索引创建告警（可能已存在）: {e}")

    async def upsert_bars(self, bars: Sequence[Dict[str, Any]]) -> int:
        from pymongo import UpdateOne

        if self.collection is None:
            await self.initialize()
        if not bars:
            return 0

        now = now_tz()
        operations = []
        for bar in bars:
            symbol = str(bar.get("symbol") or "").zfill(6)
            period = bar.get("period") or "daily"
            trade_date = normalize_trade_date(bar.get("trade_date") or bar.get("bar_time"))
            bar_time = bar.get("bar_time") or f"{trade_date} 00:00:00"
            data_source = bar.get("data_source") or "unknown"
            if not symbol or not trade_date:
                continue
            doc = {
                "symbol": symbol,
                "period": period,
                "trade_date": trade_date,
                "bar_time": bar_time,
                "data_source": data_source,
                "market": bar.get("market") or "CN",
                "open": _num(bar.get("open")),
                "high": _num(bar.get("high")),
                "low": _num(bar.get("low")),
                "close": _num(bar.get("close")),
                "pre_close": _num(bar.get("pre_close")),
                "volume": _num(bar.get("volume")),
                "amount": _num(bar.get("amount")),
                "updated_at": now,
            }
            operations.append(
                UpdateOne(
                    {
                        "symbol": symbol,
                        "period": period,
                        "bar_time": bar_time,
                        "data_source": data_source,
                    },
                    {"$set": doc},
                    upsert=True,
                )
            )

        if not operations:
            return 0
        result = await self.collection.bulk_write(operations, ordered=False)
        return result.upserted_count + result.modified_count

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
        if self.collection is None:
            await self.initialize()
        query: Dict[str, Any] = {"symbol": str(symbol).zfill(6), "period": period}
        start = normalize_trade_date(start_date)
        end = normalize_trade_date(end_date)
        if start or end:
            query["trade_date"] = {}
            if start:
                query["trade_date"]["$gte"] = start
            if end:
                query["trade_date"]["$lte"] = end
        if data_source:
            query["data_source"] = data_source
        cursor = (
            self.collection.find(query, {"_id": 0})
            .sort("bar_time", 1 if ascending else -1)
            .limit(max(1, min(int(limit), 200000)))
        )
        bars = await cursor.to_list(length=limit)
        # 需要升序时若按 bar_time 倒序取到了最新数据，这里再翻回来保持时间正序
        if ascending:
            bars.sort(key=lambda b: b.get("bar_time") or "")
        return bars

    async def latest_bar(
        self, symbol: str, period: str, data_source: Optional[str] = None
    ) -> Optional[Dict[str, Any]]:
        if self.collection is None:
            await self.initialize()
        query: Dict[str, Any] = {"symbol": str(symbol).zfill(6), "period": period}
        if data_source:
            query["data_source"] = data_source
        return await self.collection.find_one(query, {"_id": 0}, sort=[("bar_time", -1)])

    async def delete_bars(
        self,
        symbol: str,
        period: str,
        start_date: Optional[str] = None,
        end_date: Optional[str] = None,
    ) -> int:
        if self.collection is None:
            await self.initialize()
        query: Dict[str, Any] = {"symbol": str(symbol).zfill(6), "period": period}
        start = normalize_trade_date(start_date)
        end = normalize_trade_date(end_date)
        if start or end:
            query["trade_date"] = {}
            if start:
                query["trade_date"]["$gte"] = start
            if end:
                query["trade_date"]["$lte"] = end
        result = await self.collection.delete_many(query)
        return result.deleted_count

    async def stats(self) -> Dict[str, Any]:
        if self.collection is None:
            await self.initialize()
        total = await self.collection.count_documents({})
        by_period = {}
        async for doc in self.collection.aggregate(
            [{"$group": {"_id": "$period", "count": {"$sum": 1}}}]
        ):
            by_period[str(doc["_id"])] = doc["count"]
        symbols = len(await self.collection.distinct("symbol"))
        first = await self.collection.find_one({}, sort=[("bar_time", 1)])
        last = await self.collection.find_one({}, sort=[("bar_time", -1)])
        return {
            "backend": self.backend,
            "collection": self.collection_name,
            "total_bars": total,
            "symbols": symbols,
            "by_period": by_period,
            "first_bar_time": first.get("bar_time") if first else None,
            "last_bar_time": last.get("bar_time") if last else None,
        }

    async def health_check(self) -> Dict[str, Any]:
        try:
            if self.collection is None:
                await self.initialize()
            await self.collection.database.command("ping")
            return {"backend": self.backend, "healthy": True}
        except Exception as e:
            return {"backend": self.backend, "healthy": False, "error": str(e)}


def _num(value) -> Optional[float]:
    if value is None:
        return None
    try:
        result = float(value)
        return None if result != result else result
    except (TypeError, ValueError):
        return None
