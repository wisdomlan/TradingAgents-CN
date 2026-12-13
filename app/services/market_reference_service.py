#!/usr/bin/env python3
"""
市场参考数据服务

补齐选股与可交易性判断所需的三类基础数据：

1. 指数成分股与权重（stock_index_members）
       - 决定股票池，且必须按日期保存，避免“用今天的成分股回测过去”（幸存者偏差）
2. 停复牌日历（stock_suspensions）
       - 决定某只股票某日是否可交易
3. 限售解禁（stock_share_floats）
       - 影响供给与流动性，常作为风险因子

所有数据均带日期字段，可配合 PIT 版本做 as-of 查询。
"""
from __future__ import annotations

import asyncio
import logging
from typing import Any, Dict, List, Optional, Sequence

from app.core.database import get_mongo_db
from app.utils.market_time import normalize_trade_date, to_compact_date, to_ts_code
from app.utils.timezone import now_tz

logger = logging.getLogger(__name__)

INDEX_MEMBERS = "stock_index_members"
SUSPENSIONS = "stock_suspensions"
SHARE_FLOATS = "stock_share_floats"

# 常用 A 股指数（Tushare index_basic 的 ts_code）
COMMON_INDEXES = {
    "000001.SH": "上证指数",
    "399001.SZ": "深证成指",
    "399006.SZ": "创业板指",
    "000300.SH": "沪深300",
    "000905.SH": "中证500",
    "000852.SH": "中证1000",
    "000016.SH": "上证50",
    "000688.SH": "科创50",
}


class MarketReferenceDataService:
    """指数成分 / 停复牌 / 解禁 的同步与查询"""

    def __init__(self):
        self.db = None
        self.index_members = None
        self.suspensions = None
        self.share_floats = None

    async def initialize(self):
        try:
            self.db = get_mongo_db()
            self.index_members = self.db[INDEX_MEMBERS]
            self.suspensions = self.db[SUSPENSIONS]
            self.share_floats = self.db[SHARE_FLOATS]
            await self._ensure_indexes()
            logger.info("✅ 市场参考数据服务初始化成功")
        except Exception as e:
            logger.error(f"❌ 市场参考数据服务初始化失败: {e}")
            raise

    async def _ensure_indexes(self):
        try:
            # 指数成分：同一指数同一股票同一天唯一
            await self.index_members.create_index(
                [("index_code", 1), ("symbol", 1), ("trade_date", 1)],
                unique=True,
                name="index_symbol_date_unique",
                background=True,
            )
            await self.index_members.create_index(
                [("symbol", 1), ("trade_date", -1)], name="symbol_date_index", background=True
            )
            await self.index_members.create_index(
                [("index_code", 1), ("trade_date", -1)], name="index_date_index", background=True
            )
            # 停复牌：同一股票同一日期唯一
            await self.suspensions.create_index(
                [("symbol", 1), ("trade_date", 1)],
                unique=True,
                name="symbol_date_unique",
                background=True,
            )
            await self.suspensions.create_index(
                [("suspend_date", 1), ("resume_date", 1)], name="range_index", background=True
            )
            # 解禁：同一股票同一解禁日唯一
            await self.share_floats.create_index(
                [("symbol", 1), ("float_date", 1)],
                unique=True,
                name="symbol_date_unique",
                background=True,
            )
        except Exception as e:
            logger.warning(f"⚠️ 参考数据索引创建告警（可能已存在）: {e}")

    # ------------------------------------------------------------------ #
    # 指数成分股
    # ------------------------------------------------------------------ #
    async def sync_index_members(
        self,
        index_codes: Optional[Sequence[str]] = None,
        trade_date=None,
    ) -> Dict[str, Any]:
        """同步指数成分股及权重。

        Tushare 的 index_weight 需要按月查询，因此这里以 trade_date 所在月份拉取，
        并把权重记录在该月的每个交易日的行里？——不，保持“有数据的日期”原样存储，
        查询时按 as-of 取最近一期，语义更清晰。
        """
        try:
            from tradingagents.dataflows.providers.china.tushare import get_tushare_provider

            provider = get_tushare_provider()
            if provider is None or getattr(provider, "api", None) is None:
                return {"success": False, "message": "Tushare 未配置或不可用"}
            api = provider.api
        except Exception as e:
            return {"success": False, "message": f"Tushare 初始化失败: {e}"}

        index_codes = list(index_codes or COMMON_INDEXES.keys())
        target = normalize_trade_date(trade_date) or now_tz().strftime("%Y-%m-%d")
        start = target[:8] + "01"
        end = target

        total = 0
        failed: List[str] = []
        for index_code in index_codes:
            try:
                df = await asyncio.to_thread(
                    api.index_weight,
                    index_code=index_code,
                    start_date=to_compact_date(start),
                    end_date=to_compact_date(end),
                )
                total += await self._save_index_members_df(df, index_code)
            except Exception as e:
                logger.warning(f"⚠️ 获取指数 {index_code} 成分失败: {e}")
                failed.append(index_code)

        logger.info(f"📑 指数成分同步完成: {total} 条，失败 {len(failed)} 个指数")
        return {
            "success": True,
            "source": "tushare",
            "month": start[:7],
            "upserted": total,
            "failed_count": len(failed),
            "failed": failed,
        }

    async def _save_index_members_df(self, df, index_code: str) -> int:
        if df is None or getattr(df, "empty", True):
            return 0
        from pymongo import UpdateOne

        now = now_tz()
        operations = []
        for _, row in df.iterrows():
            ts_code = row.get("con_code") or row.get("ts_code")
            if not ts_code:
                continue
            symbol = str(ts_code).split(".")[0]
            trade_date = normalize_trade_date(row.get("trade_date"))
            if not trade_date:
                continue
            operations.append(
                UpdateOne(
                    {"index_code": index_code, "symbol": symbol, "trade_date": trade_date},
                    {
                        "$set": {
                            "index_code": index_code,
                            "index_name": COMMON_INDEXES.get(index_code),
                            "symbol": symbol,
                            "full_symbol": str(ts_code),
                            "trade_date": trade_date,
                            "weight": _num(row.get("weight")),
                            "source": "tushare",
                            "updated_at": now,
                        }
                    },
                    upsert=True,
                )
            )
        if not operations:
            return 0
        result = await self.index_members.bulk_write(operations, ordered=False)
        return result.upserted_count + result.modified_count

    async def get_index_members(
        self, index_code: str, trade_date=None, limit: int = 5000
    ) -> List[Dict[str, Any]]:
        """按 as-of 取最近一期的成分股（绝不返回 trade_date 之后的数据）。"""
        if self.index_members is None:
            await self.initialize()
        as_of = normalize_trade_date(trade_date) or now_tz().strftime("%Y-%m-%d")
        latest = await self.index_members.find_one(
            {"index_code": index_code, "trade_date": {"$lte": as_of}},
            sort=[("trade_date", -1)],
        )
        if not latest:
            return []
        latest_date = latest["trade_date"]
        cursor = (
            self.index_members.find(
                {"index_code": index_code, "trade_date": latest_date}, {"_id": 0}
            )
            .sort("weight", -1)
            .limit(limit)
        )
        return await cursor.to_list(length=limit)

    async def get_index_constituents(self, symbol: str, trade_date=None) -> List[str]:
        """某只股票在某日属于哪些指数。"""
        if self.index_members is None:
            await self.initialize()
        as_of = normalize_trade_date(trade_date) or now_tz().strftime("%Y-%m-%d")
        cursor = self.index_members.find(
            {"symbol": str(symbol).zfill(6), "trade_date": {"$lte": as_of}},
            {"index_code": 1, "trade_date": 1, "_id": 0},
        ).sort("trade_date", -1)
        return sorted({doc["index_code"] async for doc in cursor})

    # ------------------------------------------------------------------ #
    # 停复牌
    # ------------------------------------------------------------------ #
    async def sync_suspensions(
        self,
        start_date=None,
        end_date=None,
        suspend_type: str = "S",
    ) -> Dict[str, Any]:
        """同步停复牌记录。

        Tushare susp_d：suspend_type='S' 停牌，'R' 复牌。
        """
        try:
            from tradingagents.dataflows.providers.china.tushare import get_tushare_provider

            provider = get_tushare_provider()
            if provider is None or getattr(provider, "api", None) is None:
                return {"success": False, "message": "Tushare 未配置或不可用"}
            api = provider.api
        except Exception as e:
            return {"success": False, "message": f"Tushare 初始化失败: {e}"}

        today = now_tz().date()
        start = normalize_trade_date(start_date) or f"{today.year}-01-01"
        end = normalize_trade_date(end_date) or today.strftime("%Y-%m-%d")

        try:
            df = await asyncio.to_thread(
                api.suspend_d,
                start_date=to_compact_date(start),
                end_date=to_compact_date(end),
                suspend_type=suspend_type,
            )
            saved = await self._save_suspension_df(df, suspend_type)
        except Exception as e:
            logger.error(f"❌ 同步停复牌失败: {e}")
            return {"success": False, "message": str(e)}

        logger.info(f"⏸️ 停复牌同步完成: {saved} 条 [{start} ~ {end}]")
        return {
            "success": True,
            "source": "tushare",
            "start_date": start,
            "end_date": end,
            "suspend_type": suspend_type,
            "upserted": saved,
        }

    async def _save_suspension_df(self, df, suspend_type: str) -> int:
        if df is None or getattr(df, "empty", True):
            return 0
        from pymongo import UpdateOne

        now = now_tz()
        operations = []
        for _, row in df.iterrows():
            ts_code = row.get("ts_code")
            if not ts_code:
                continue
            symbol = str(ts_code).split(".")[0]
            trade_date = normalize_trade_date(row.get("trade_date"))
            if not trade_date:
                continue
            operations.append(
                UpdateOne(
                    {"symbol": symbol, "trade_date": trade_date},
                    {
                        "$set": {
                            "symbol": symbol,
                            "full_symbol": str(ts_code),
                            "trade_date": trade_date,
                            "suspend_timing": row.get("suspend_timing"),
                            "suspend_type": suspend_type,  # S=停牌 R=复牌
                            "source": "tushare",
                            "updated_at": now,
                        }
                    },
                    upsert=True,
                )
            )
        if not operations:
            return 0
        result = await self.suspensions.bulk_write(operations, ordered=False)
        return result.upserted_count + result.modified_count

    async def is_suspended(self, symbol: str, trade_date=None) -> bool:
        """某只股票某日是否停牌。"""
        if self.suspensions is None:
            await self.initialize()
        d = normalize_trade_date(trade_date) or now_tz().strftime("%Y-%m-%d")
        doc = await self.suspensions.find_one(
            {"symbol": str(symbol).zfill(6), "trade_date": d, "suspend_type": "S"}
        )
        return doc is not None

    async def get_suspended_symbols(self, trade_date=None) -> List[str]:
        """某日全体停牌股票。"""
        if self.suspensions is None:
            await self.initialize()
        d = normalize_trade_date(trade_date) or now_tz().strftime("%Y-%m-%d")
        cursor = self.suspensions.find(
            {"trade_date": d, "suspend_type": "S"}, {"symbol": 1, "_id": 0}
        )
        return [doc["symbol"] async for doc in cursor]

    async def get_suspension_history(
        self, symbol: str, start_date=None, end_date=None, limit: int = 500
    ) -> List[Dict[str, Any]]:
        if self.suspensions is None:
            await self.initialize()
        query: Dict[str, Any] = {"symbol": str(symbol).zfill(6)}
        start = normalize_trade_date(start_date)
        end = normalize_trade_date(end_date)
        if start or end:
            query["trade_date"] = {}
            if start:
                query["trade_date"]["$gte"] = start
            if end:
                query["trade_date"]["$lte"] = end
        cursor = (
            self.suspensions.find(query, {"_id": 0}).sort("trade_date", -1).limit(limit)
        )
        return await cursor.to_list(length=limit)

    # ------------------------------------------------------------------ #
    # 限售解禁
    # ------------------------------------------------------------------ #
    async def sync_share_floats(
        self, symbols: Optional[Sequence[str]] = None, limit_symbols: int = 500
    ) -> Dict[str, Any]:
        """同步限售股解禁数据（Tushare share_float）。"""
        try:
            from tradingagents.dataflows.providers.china.tushare import get_tushare_provider

            provider = get_tushare_provider()
            if provider is None or getattr(provider, "api", None) is None:
                return {"success": False, "message": "Tushare 未配置或不可用"}
            api = provider.api
        except Exception as e:
            return {"success": False, "message": f"Tushare 初始化失败: {e}"}

        targets = list(symbols or [])
        if not targets:
            if self.db is None:
                await self.initialize()
            cursor = self.db.stock_basic_info.find({"market": "CN"}, {"symbol": 1, "_id": 0})
            async for doc in cursor.limit(limit_symbols):
                if doc.get("symbol"):
                    targets.append(doc["symbol"])

        total = 0
        failed: List[str] = []
        for symbol in targets:
            try:
                df = await asyncio.to_thread(api.share_float, ts_code=to_ts_code(symbol))
                total += await self._save_share_float_df(df, symbol)
            except Exception as e:
                logger.warning(f"⚠️ 获取 {symbol} 解禁数据失败: {e}")
                failed.append(symbol)

        logger.info(f"🔓 解禁数据同步完成: {total} 条，失败 {len(failed)} 只")
        return {
            "success": True,
            "source": "tushare",
            "symbols": len(targets),
            "upserted": total,
            "failed_count": len(failed),
            "failed": failed[:50],
        }

    async def _save_share_float_df(self, df, symbol: str) -> int:
        if df is None or getattr(df, "empty", True):
            return 0
        from pymongo import UpdateOne

        now = now_tz()
        operations = []
        for _, row in df.iterrows():
            float_date = normalize_trade_date(row.get("float_date"))
            if not float_date:
                continue
            operations.append(
                UpdateOne(
                    {"symbol": symbol, "float_date": float_date},
                    {
                        "$set": {
                            "symbol": symbol,
                            "float_date": float_date,
                            "ann_date": normalize_trade_date(row.get("ann_date")),
                            "float_share": _num(row.get("float_share")),
                            "float_ratio": _num(row.get("float_ratio")),
                            "holder_name": row.get("holder_name"),
                            "share_type": row.get("share_type"),
                            "source": "tushare",
                            "updated_at": now,
                        }
                    },
                    upsert=True,
                )
            )
        if not operations:
            return 0
        result = await self.share_floats.bulk_write(operations, ordered=False)
        return result.upserted_count + result.modified_count

    async def get_upcoming_floats(
        self, start_date=None, end_date=None, limit: int = 200
    ) -> List[Dict[str, Any]]:
        """查询区间内的解禁安排（可用于风险提示）。"""
        if self.share_floats is None:
            await self.initialize()
        start = normalize_trade_date(start_date) or now_tz().strftime("%Y-%m-%d")
        end = normalize_trade_date(end_date) or "2099-12-31"
        cursor = (
            self.share_floats.find(
                {"float_date": {"$gte": start, "$lte": end}}, {"_id": 0}
            )
            .sort("float_date", 1)
            .limit(limit)
        )
        return await cursor.to_list(length=limit)

    # ------------------------------------------------------------------ #
    # 状态
    # ------------------------------------------------------------------ #
    async def get_status(self) -> Dict[str, Any]:
        if self.db is None:
            await self.initialize()
        index_count = await self.index_members.count_documents({})
        suspend_count = await self.suspensions.count_documents({})
        float_count = await self.share_floats.count_documents({})
        indexes = await self.index_members.distinct("index_code")
        return {
            "index_member_records": index_count,
            "indexes": sorted(indexes),
            "suspension_records": suspend_count,
            "share_float_records": float_count,
        }


def _num(value) -> Optional[float]:
    if value is None:
        return None
    try:
        result = float(value)
        if result != result:
            return None
        return result
    except (TypeError, ValueError):
        return None


_service: Optional[MarketReferenceDataService] = None


async def get_market_reference_service() -> MarketReferenceDataService:
    global _service
    if _service is None:
        _service = MarketReferenceDataService()
        await _service.initialize()
    return _service
