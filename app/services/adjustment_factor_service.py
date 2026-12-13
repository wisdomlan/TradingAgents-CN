#!/usr/bin/env python3
"""
复权因子服务

解决“回测与实盘复权口径不一致”的问题：统一维护累积复权因子与除权除息事件，
并在读取时按同一套因子计算前复权（qfq）/后复权（hfq）价格，而不是依赖各数据源
各自返回的复权价。

集合:
    stock_adj_factors      (symbol, trade_date) -> adj_factor
    stock_dividend_events  (symbol, ex_date, record_date) -> 分红送配明细

复权公式（与 Tushare adj_factor 的累积因子口径一致）::

    后复权 hfq: price * factor / factor_base_first
    前复权 qfq: price * factor / factor_base_latest

其中 factor 为该日累积复权因子，基准因子取区间首/末值，因此同一份原始行情
+ 同一份因子表，任意时点重算都得到一致结果。
"""
from __future__ import annotations

import asyncio
import logging
from datetime import datetime
from typing import Any, Dict, Iterable, List, Optional, Sequence

from app.core.database import get_mongo_db
from app.utils.market_time import normalize_trade_date, to_compact_date, to_ts_code
from app.utils.timezone import now_tz

logger = logging.getLogger(__name__)

ADJ_FACTORS = "stock_adj_factors"
DIVIDEND_EVENTS = "stock_dividend_events"


class AdjustmentFactorService:
    """复权因子与除权除息事件管理"""

    def __init__(self):
        self.db = None
        self.factors = None
        self.events = None

    # ------------------------------------------------------------------ #
    # 初始化
    # ------------------------------------------------------------------ #
    async def initialize(self):
        try:
            self.db = get_mongo_db()
            self.factors = self.db[ADJ_FACTORS]
            self.events = self.db[DIVIDEND_EVENTS]
            await self._ensure_indexes()
            logger.info("✅ 复权因子服务初始化成功")
        except Exception as e:
            logger.error(f"❌ 复权因子服务初始化失败: {e}")
            raise

    async def _ensure_indexes(self):
        try:
            await self.factors.create_index(
                [("symbol", 1), ("trade_date", 1)],
                unique=True,
                name="symbol_date_unique",
                background=True,
            )
            await self.factors.create_index(
                [("trade_date", -1)], name="date_index", background=True
            )
            await self.events.create_index(
                [("symbol", 1), ("ex_date", -1)],
                name="symbol_exdate_index",
                background=True,
            )
            await self.events.create_index(
                [("symbol", 1), ("record_date", -1)],
                name="symbol_recorddate_index",
                background=True,
            )
        except Exception as e:
            logger.warning(f"⚠️ 复权因子索引创建告警（可能已存在）: {e}")

    # ------------------------------------------------------------------ #
    # 同步：复权因子
    # ------------------------------------------------------------------ #
    async def sync_adj_factors(
        self,
        start_date,
        end_date,
        symbols: Optional[Sequence[str]] = None,
    ) -> Dict[str, Any]:
        """从 Tushare 同步累积复权因子。

        按交易日循环调用 adj_factor(trade_date=...)（单次可覆盖全市场，
        比逐只股票调用更省额度）；传入 symbols 时改为按股票循环。
        """
        start = normalize_trade_date(start_date)
        end = normalize_trade_date(end_date)
        if not start or not end or start > end:
            return {"success": False, "message": "日期区间无效"}

        try:
            from tradingagents.dataflows.providers.china.tushare import get_tushare_provider

            provider = get_tushare_provider()
            if provider is None or getattr(provider, "api", None) is None:
                return {"success": False, "message": "Tushare 未配置或不可用"}
            api = provider.api
        except Exception as e:
            return {"success": False, "message": f"Tushare 初始化失败: {e}"}

        # 依赖交易日历生成日期序列；日历缺失时按工作日回退
        from app.services.trading_calendar_service import get_trading_calendar_service

        calendar = await get_trading_calendar_service()
        trade_days = await calendar.get_trading_days(start, end)
        if not trade_days:
            return {"success": False, "message": "区间内无交易日"}

        total = 0
        failed: List[str] = []

        if symbols:
            for symbol in symbols:
                ts_code = to_ts_code(symbol)
                try:
                    df = await asyncio.to_thread(api.adj_factor, ts_code=ts_code)
                    total += await self._save_factor_df(df, symbol)
                except Exception as e:
                    logger.warning(f"⚠️ 获取 {symbol} 复权因子失败: {e}")
                    failed.append(symbol)
        else:
            for trade_day in trade_days:
                try:
                    df = await asyncio.to_thread(
                        api.adj_factor, trade_date=to_compact_date(trade_day)
                    )
                    total += await self._save_factor_df(df, None)
                except Exception as e:
                    logger.warning(f"⚠️ 获取 {trade_day} 复权因子失败: {e}")
                    failed.append(trade_day)

        logger.info(f"📈 复权因子同步完成: {total} 条，失败 {len(failed)} 个批次")
        return {
            "success": True,
            "source": "tushare",
            "start_date": start,
            "end_date": end,
            "upserted": total,
            "failed": failed[:50],
            "failed_count": len(failed),
        }

    async def _save_factor_df(self, df, symbol: Optional[str]) -> int:
        if df is None or getattr(df, "empty", True):
            return 0
        from pymongo import UpdateOne

        now = now_tz()
        operations = []
        for _, row in df.iterrows():
            ts_code = row.get("ts_code")
            code = symbol or str(ts_code).split(".")[0]
            trade_date = normalize_trade_date(row.get("trade_date"))
            factor = _safe_float(row.get("adj_factor"))
            if not code or not trade_date or factor is None:
                continue
            operations.append(
                UpdateOne(
                    {"symbol": code, "trade_date": trade_date},
                    {
                        "$set": {
                            "symbol": code,
                            "trade_date": trade_date,
                            "adj_factor": factor,
                            "source": "tushare",
                            "updated_at": now,
                        }
                    },
                    upsert=True,
                )
            )
        if not operations:
            return 0
        result = await self.factors.bulk_write(operations, ordered=False)
        return result.upserted_count + result.modified_count

    # ------------------------------------------------------------------ #
    # 同步：除权除息事件
    # ------------------------------------------------------------------ #
    async def sync_dividends(
        self, symbols: Optional[Sequence[str]] = None, limit_symbols: int = 500
    ) -> Dict[str, Any]:
        """从 Tushare 同步分红送配事件。

        symbols 为空时取 stock_basic_info 中的股票（受 limit_symbols 限制）。
        """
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
                df = await asyncio.to_thread(api.dividend, ts_code=to_ts_code(symbol))
                total += await self._save_dividend_df(df, symbol)
            except Exception as e:
                logger.warning(f"⚠️ 获取 {symbol} 分红数据失败: {e}")
                failed.append(symbol)

        logger.info(f"💰 分红事件同步完成: {total} 条，失败 {len(failed)} 只")
        return {
            "success": True,
            "source": "tushare",
            "symbols": len(targets),
            "upserted": total,
            "failed_count": len(failed),
            "failed": failed[:50],
        }

    async def _save_dividend_df(self, df, symbol: str) -> int:
        if df is None or getattr(df, "empty", True):
            return 0
        from pymongo import UpdateOne

        now = now_tz()
        operations = []
        for _, row in df.iterrows():
            ex_date = normalize_trade_date(row.get("ex_date"))
            record_date = normalize_trade_date(row.get("record_date"))
            ann_date = normalize_trade_date(row.get("ann_date"))
            end_date = normalize_trade_date(row.get("end_date"))
            # 没有除权日的记录（仅预案）也保留，按公告日去重
            key_date = ex_date or record_date or ann_date or end_date
            if not key_date:
                continue
            doc = {
                "symbol": symbol,
                "ann_date": ann_date,
                "end_date": end_date,
                "record_date": record_date,
                "ex_date": ex_date,
                "pay_date": normalize_trade_date(row.get("pay_date")),
                "div_proc": row.get("div_proc"),
                "cash_div_tax": _safe_float(row.get("cash_div_tax")),
                "stk_div": _safe_float(row.get("stk_div")),
                "stk_bo_rate": _safe_float(row.get("stk_bo_rate")),
                "stk_co_rate": _safe_float(row.get("stk_co_rate")),
                "source": "tushare",
                "updated_at": now,
            }
            operations.append(
                UpdateOne(
                    {"symbol": symbol, "ex_date": ex_date, "ann_date": ann_date},
                    {"$set": doc},
                    upsert=True,
                )
            )
        if not operations:
            return 0
        result = await self.events.bulk_write(operations, ordered=False)
        return result.upserted_count + result.modified_count

    # ------------------------------------------------------------------ #
    # 查询
    # ------------------------------------------------------------------ #
    async def get_factors(
        self, symbol: str, start_date=None, end_date=None, limit: int = 5000
    ) -> List[Dict[str, Any]]:
        """按日期区间返回因子序列（升序）"""
        if self.factors is None:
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
            self.factors.find(query, {"_id": 0, "symbol": 1, "trade_date": 1, "adj_factor": 1})
            .sort("trade_date", 1)
            .limit(limit)
        )
        return await cursor.to_list(length=limit)

    async def get_factor_on(self, symbol: str, trade_date, direction: str = "le") -> Optional[float]:
        """获取指定日期的因子。

        direction:
            "le" - 不晚于该日的最近因子（默认，回测使用的安全取值）
            "ge" - 不早于该日的最近因子
            "exact" - 必须精确匹配
        """
        if self.factors is None:
            await self.initialize()
        normalized = normalize_trade_date(trade_date)
        if not normalized:
            return None
        base = {"symbol": str(symbol).zfill(6)}
        if direction == "exact":
            doc = await self.factors.find_one({**base, "trade_date": normalized})
            return doc.get("adj_factor") if doc else None
        if direction == "ge":
            doc = await self.factors.find_one(
                {**base, "trade_date": {"$gte": normalized}}, sort=[("trade_date", 1)]
            )
        else:
            doc = await self.factors.find_one(
                {**base, "trade_date": {"$lte": normalized}}, sort=[("trade_date", -1)]
            )
        return doc.get("adj_factor") if doc else None

    async def get_dividends(self, symbol: str, limit: int = 200) -> List[Dict[str, Any]]:
        """返回某只股票的除权除息事件（按除权日倒序）"""
        if self.events is None:
            await self.initialize()
        cursor = (
            self.events.find({"symbol": str(symbol).zfill(6)}, {"_id": 0})
            .sort("ex_date", -1)
            .limit(limit)
        )
        return await cursor.to_list(length=limit)

    # ------------------------------------------------------------------ #
    # 复权计算
    # ------------------------------------------------------------------ #
    async def adjust_bars(
        self,
        symbol: str,
        bars: Iterable[Dict[str, Any]],
        mode: str = "hfq",
        base_date=None,
    ) -> List[Dict[str, Any]]:
        """对原始行情做复权。

        Args:
            symbol: 股票代码
            bars: 原始行情，元素需含 trade_date/time 与 open/high/low/close/pre_close
            mode: "qfq" | "hfq" | "none"
            base_date: 复权基准日。qfq 默认取区间最后一日，hfq 默认取区间首日。

        Returns:
            复权后的行情列表，附加 adj_factor 字段，并保留 raw_close。
        """
        bars = list(bars)
        if not bars or mode not in ("qfq", "hfq"):
            return bars

        # 统一日期字段
        def _bar_date(bar):
            return normalize_trade_date(
                bar.get("trade_date") or bar.get("time") or bar.get("date")
            )

        dated = [(d, b) for b in bars if (d := _bar_date(b))]
        if not dated:
            return bars
        dated.sort(key=lambda x: x[0])

        first_date, last_date = dated[0][0], dated[-1][0]
        base_date = normalize_trade_date(base_date) or (
            last_date if mode == "qfq" else first_date
        )
        base_factor = await self.get_factor_on(symbol, base_date) or 1.0

        factors = await self.get_factors(symbol, first_date, last_date)
        factor_map = {f["trade_date"]: f["adj_factor"] for f in factors}

        last_known = None
        adjusted = []
        for d, bar in dated:
            factor = factor_map.get(d)
            if factor is None:
                # 该日无因子：沿用最近已知因子（停牌/数据缺失）
                factor = last_known
            if factor is None:
                adjusted.append(bar)
                continue
            last_known = factor
            ratio = factor / base_factor if base_factor else 1.0
            new_bar = dict(bar)
            new_bar["raw_close"] = bar.get("close")
            for field in ("open", "high", "low", "close", "pre_close"):
                value = bar.get(field)
                if value is not None:
                    try:
                        new_bar[field] = round(float(value) * ratio, 4)
                    except (TypeError, ValueError):
                        pass
            new_bar["adj_factor"] = factor
            new_bar["adj_mode"] = mode
            adjusted.append(new_bar)
        return adjusted

    # ------------------------------------------------------------------ #
    # 状态
    # ------------------------------------------------------------------ #
    async def get_status(self) -> Dict[str, Any]:
        if self.factors is None:
            await self.initialize()
        factor_count = await self.factors.count_documents({})
        event_count = await self.events.count_documents({})
        first = await self.factors.find_one({}, sort=[("trade_date", 1)])
        last = await self.factors.find_one({}, sort=[("trade_date", -1)])
        symbols = await self.factors.distinct("symbol")
        return {
            "factor_records": factor_count,
            "dividend_events": event_count,
            "symbols": len(symbols),
            "first_date": first.get("trade_date") if first else None,
            "last_date": last.get("trade_date") if last else None,
            "has_data": factor_count > 0,
        }


def _safe_float(value) -> Optional[float]:
    if value is None:
        return None
    try:
        result = float(value)
        if result != result:  # NaN
            return None
        return result
    except (TypeError, ValueError):
        return None


_adj_service: Optional[AdjustmentFactorService] = None


async def get_adjustment_factor_service() -> AdjustmentFactorService:
    global _adj_service
    if _adj_service is None:
        _adj_service = AdjustmentFactorService()
        await _adj_service.initialize()
    return _adj_service
