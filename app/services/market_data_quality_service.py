#!/usr/bin/env python3
"""
行情数据质量校验服务

对已入库的 K 线数据做系统性体检，输出结构化的问题清单，供回测前把关。

校验项:
    1. missing_value    - 关键字段缺失（open/high/low/close/volume）
    2. ohlc_logic       - OHLC 逻辑矛盾（high < max(open,close)、low > min(open,close)、high < low）
    3. non_positive     - 价格/成交量非正数
    4. negative_volume  - 成交量或成交额为负
    5. duplicate        - 业务主键重复（symbol + trade_date + data_source + period）
    6. future_date      - 交易日期晚于今天
    7. trading_day_gap  - 所查区间内缺交易日（基于交易日历）
    8. price_limit      - 涨跌幅超出板块涨跌停限制
    9. zero_amount      - 成交量为 0 但成交额不为 0

问题写入 market_data_quality_issues 集合（可选），并可通过 API 查询。

集合::

    market_data_quality_issues:
        {
            "check_id": "uuid",       # 单次校验批次
            "symbol": "000001",
            "trade_date": "2024-01-05",
            "issue_type": "ohlc_logic",
            "severity": "error",      # error / warning
            "message": "high(9.8) < max(open, close)(10.2)",
            "field": "high",
            "data_source": "tushare",
            "period": "daily",
            "checked_at": datetime
        }
"""
from __future__ import annotations

import logging
import uuid
from datetime import datetime
from typing import Any, Dict, Iterable, List, Optional, Sequence

from app.core.database import get_mongo_db
from app.utils.market_time import normalize_trade_date
from app.utils.timezone import now_tz

logger = logging.getLogger(__name__)

ISSUES = "market_data_quality_issues"

# 各板块涨跌停幅度（百分比）
PRICE_LIMITS = {
    "main": 10.0,
    "st": 5.0,
    "chinext": 20.0,  # 创业板
    "star": 20.0,     # 科创板
    "bse": 30.0,      # 北交所
}
# 涨跌停价常有分位取整，留出容差（百分点）
LIMIT_TOLERANCE = 0.5

SEVERITY = {
    "missing_value": "error",
    "ohlc_logic": "error",
    "non_positive": "error",
    "negative_volume": "error",
    "duplicate": "error",
    "future_date": "error",
    "trading_day_gap": "warning",
    "price_limit": "warning",
    "zero_amount": "warning",
}

REQUIRED_FIELDS = ("open", "high", "low", "close", "volume")


def board_of(symbol: str) -> str:
    """根据代码判断板块（用于涨跌停规则）"""
    code = str(symbol).zfill(6)
    if code.startswith(("300", "301")):
        return "chinext"
    if code.startswith(("688", "689")):
        return "star"
    if code.startswith(("4", "8", "9")):
        return "bse"
    return "main"


def price_limit_of(symbol: str, is_st: bool = False) -> float:
    """返回该股票的涨跌停幅度（百分比）"""
    if is_st:
        return PRICE_LIMITS["st"]
    return PRICE_LIMITS[board_of(symbol)]


class MarketDataQualityService:
    """行情数据质量校验"""

    def __init__(self):
        self.db = None
        self.quotes = None
        self.issues = None

    async def initialize(self):
        try:
            self.db = get_mongo_db()
            self.quotes = self.db.stock_daily_quotes
            self.issues = self.db[ISSUES]
            await self._ensure_indexes()
            logger.info("✅ 行情数据质量服务初始化成功")
        except Exception as e:
            logger.error(f"❌ 行情数据质量服务初始化失败: {e}")
            raise

    async def _ensure_indexes(self):
        try:
            await self.issues.create_index(
                [("check_id", 1), ("symbol", 1)], name="check_symbol_index", background=True
            )
            await self.issues.create_index(
                [("issue_type", 1), ("severity", 1)], name="type_severity_index", background=True
            )
            await self.issues.create_index(
                [("symbol", 1), ("trade_date", -1)], name="symbol_date_index", background=True
            )
            await self.issues.create_index(
                [("checked_at", -1)], name="checked_at_index", background=True
            )
        except Exception as e:
            logger.warning(f"⚠️ 质量校验索引创建告警（可能已存在）: {e}")

    # ------------------------------------------------------------------ #
    # 主入口
    # ------------------------------------------------------------------ #
    async def check(
        self,
        symbols: Optional[Sequence[str]] = None,
        start_date=None,
        end_date=None,
        period: str = "daily",
        data_source: Optional[str] = None,
        issue_types: Optional[Sequence[str]] = None,
        limit: int = 20000,
        persist: bool = True,
        check_gaps: bool = True,
    ) -> Dict[str, Any]:
        """执行质量校验。

        Args:
            symbols: 股票列表，None 表示全部
            start_date/end_date: 日期区间（YYYY-MM-DD）
            period: 周期（daily/weekly/monthly）
            data_source: 数据源筛选
            issue_types: 只保留指定问题类型
            limit: 单次最多扫描多少条行情
            persist: 是否把问题写入数据库
            check_gaps: 是否基于交易日历检查缺口

        Returns:
            {"check_id", "scanned", "symbols", "total_issues", "by_type", "by_severity",
             "samples", "range", "duration_seconds"}
        """
        if self.quotes is None:
            await self.initialize()

        started = datetime.now()
        check_id = uuid.uuid4().hex[:16]
        start = normalize_trade_date(start_date)
        end = normalize_trade_date(end_date)

        query: Dict[str, Any] = {}
        if symbols:
            query["symbol"] = {"$in": [str(s).zfill(6) for s in symbols]}
        if period:
            query["period"] = period
        if data_source:
            query["data_source"] = data_source
        if start or end:
            query["trade_date"] = {}
            if start:
                query["trade_date"]["$gte"] = start
            if end:
                query["trade_date"]["$lte"] = end

        cursor = (
            self.quotes.find(
                query,
                {
                    "_id": 0,
                    "symbol": 1,
                    "trade_date": 1,
                    "period": 1,
                    "data_source": 1,
                    "open": 1,
                    "high": 1,
                    "low": 1,
                    "close": 1,
                    "pre_close": 1,
                    "volume": 1,
                    "amount": 1,
                    "pct_chg": 1,
                    "isST": 1,
                },
            )
            .sort("trade_date", 1)
            .limit(max(1, min(int(limit), 200000)))
        )
        records = await cursor.to_list(length=limit)

        issues: List[Dict[str, Any]] = []
        by_symbol: Dict[str, List[Dict[str, Any]]] = {}
        seen_keys: Dict[tuple, Dict[str, Any]] = {}

        for record in records:
            symbol = record.get("symbol") or ""
            by_symbol.setdefault(symbol, []).append(record)
            issues.extend(self._check_record(check_id, record, seen_keys))

        if check_gaps:
            for symbol, rows in by_symbol.items():
                issues.extend(await self._check_gaps(check_id, symbol, rows, start, end))

        if issue_types:
            allowed = set(issue_types)
            issues = [i for i in issues if i["issue_type"] in allowed]

        if persist and issues:
            await self._persist(issues)

        by_type: Dict[str, int] = {}
        by_severity: Dict[str, int] = {}
        for issue in issues:
            by_type[issue["issue_type"]] = by_type.get(issue["issue_type"], 0) + 1
            by_severity[issue["severity"]] = by_severity.get(issue["severity"], 0) + 1

        duration = (datetime.now() - started).total_seconds()
        logger.info(
            f"🔍 行情质量校验完成 {check_id}: 扫描 {len(records)} 条, 问题 {len(issues)} 个, 耗时 {duration:.2f}s"
        )

        return {
            "check_id": check_id,
            "scanned": len(records),
            "symbols": len(by_symbol),
            "total_issues": len(issues),
            "by_type": by_type,
            "by_severity": by_severity,
            "samples": issues[:50],
            "range": {"start_date": start, "end_date": end, "period": period},
            "duration_seconds": round(duration, 3),
        }

    # ------------------------------------------------------------------ #
    # 单条记录校验
    # ------------------------------------------------------------------ #
    def _check_record(
        self, check_id: str, record: Dict[str, Any], seen_keys: Dict[tuple, Dict[str, Any]]
    ) -> List[Dict[str, Any]]:
        issues: List[Dict[str, Any]] = []
        symbol = record.get("symbol") or ""
        trade_date = record.get("trade_date")
        base = {
            "check_id": check_id,
            "symbol": symbol,
            "trade_date": trade_date,
            "data_source": record.get("data_source"),
            "period": record.get("period"),
        }

        def add(issue_type: str, message: str, field: Optional[str] = None):
            issues.append(
                {
                    **base,
                    "issue_type": issue_type,
                    "severity": SEVERITY.get(issue_type, "warning"),
                    "message": message,
                    "field": field,
                }
            )

        # 1. 关键字段缺失
        for field in REQUIRED_FIELDS:
            if record.get(field) is None:
                add("missing_value", f"字段 {field} 为空", field)

        open_ = _num(record.get("open"))
        high = _num(record.get("high"))
        low = _num(record.get("low"))
        close = _num(record.get("close"))
        volume = _num(record.get("volume"))
        amount = _num(record.get("amount"))
        pre_close = _num(record.get("pre_close"))

        # 2. 非正数
        for name, value in (("open", open_), ("high", high), ("low", low), ("close", close)):
            if value is not None and value <= 0:
                add("non_positive", f"{name}={value} 非正数", name)

        # 3. 负成交量/成交额
        if volume is not None and volume < 0:
            add("negative_volume", f"volume={volume} 为负", "volume")
        if amount is not None and amount < 0:
            add("negative_volume", f"amount={amount} 为负", "amount")

        # 4. OHLC 逻辑
        prices = {"open": open_, "high": high, "low": low, "close": close}
        if all(v is not None for v in prices.values()):
            if high < low:
                add("ohlc_logic", f"high({high}) < low({low})", "high")
            upper = max(open_, close)
            lower = min(open_, close)
            if high < upper:
                add("ohlc_logic", f"high({high}) < max(open, close)({upper})", "high")
            if low > lower:
                add("ohlc_logic", f"low({low}) > min(open, close)({lower})", "low")

        # 5. 零成交额
        if volume == 0 and amount not in (None, 0):
            add("zero_amount", f"volume=0 但 amount={amount}", "amount")

        # 6. 未来日期
        if trade_date and normalize_trade_date(trade_date) and normalize_trade_date(trade_date) > now_tz().strftime("%Y-%m-%d"):
            add("future_date", f"trade_date={trade_date} 晚于今天", "trade_date")

        # 7. 涨跌停越界（用 pre_close 计算真实涨跌幅，避免 pct_chg 字段缺失）
        if close is not None and pre_close and pre_close > 0:
            pct = (close - pre_close) / pre_close * 100
            limit_pct = price_limit_of(symbol, is_st=bool(record.get("isST")))
            if abs(pct) > limit_pct + LIMIT_TOLERANCE:
                add(
                    "price_limit",
                    f"涨跌幅 {pct:.2f}% 超出 {board_of(symbol)} 限制 ±{limit_pct}%",
                    "close",
                )

        # 8. 重复主键
        key = (
            symbol,
            trade_date,
            record.get("data_source"),
            record.get("period"),
        )
        if key in seen_keys:
            add(
                "duplicate",
                f"重复记录 ({symbol}, {trade_date}, {record.get('data_source')}, {record.get('period')})",
            )
        else:
            seen_keys[key] = record

        return issues

    # ------------------------------------------------------------------ #
    # 交易日缺口
    # ------------------------------------------------------------------ #
    async def _check_gaps(
        self,
        check_id: str,
        symbol: str,
        rows: List[Dict[str, Any]],
        start: Optional[str],
        end: Optional[str],
    ) -> List[Dict[str, Any]]:
        """基于交易日历检查区间内缺失的交易日。"""
        dates = sorted(
            {normalize_trade_date(r.get("trade_date")) for r in rows if r.get("trade_date")}
        )
        dates = [d for d in dates if d]
        if len(dates) < 2 and not (start and end):
            return []

        range_start = start or dates[0]
        range_end = end or dates[-1]
        if not range_start or not range_end or range_start > range_end:
            return []

        try:
            from app.services.trading_calendar_service import get_trading_calendar_service

            calendar = await get_trading_calendar_service()
            expected = await calendar.get_trading_days(range_start, range_end)
        except Exception as e:
            logger.debug(f"交易日历不可用，跳过缺口检查 {symbol}: {e}")
            return []

        if not expected:
            return []

        existing = set(dates)
        missing = [d for d in expected if d not in existing]
        if not missing:
            return []

        return [
            {
                "check_id": check_id,
                "symbol": symbol,
                "trade_date": None,
                "issue_type": "trading_day_gap",
                "severity": SEVERITY["trading_day_gap"],
                "message": f"缺 {len(missing)} 个交易日数据（{missing[0]} ~ {missing[-1]}）",
                "field": "trade_date",
                "missing_dates": missing[:200],
                "missing_count": len(missing),
                "data_source": rows[0].get("data_source") if rows else None,
                "period": rows[0].get("period") if rows else None,
            }
        ]

    # ------------------------------------------------------------------ #
    # 持久化与查询
    # ------------------------------------------------------------------ #
    async def _persist(self, issues: List[Dict[str, Any]]) -> int:
        now = now_tz()
        for issue in issues:
            issue["checked_at"] = now
        # 分批写入，避免单次请求过大
        # 注意：insert_many 会就地向文档写入 _id(ObjectId)，而 issues 同时也是
        # 返回给前端的 samples，直接在原对象上写入会导致 JSON 序列化失败，故写入副本。
        batch_size = 500
        total = 0
        for i in range(0, len(issues), batch_size):
            batch = [dict(issue) for issue in issues[i : i + batch_size]]
            result = await self.issues.insert_many(batch)
            total += len(result.inserted_ids)
        return total

    async def get_issues(
        self,
        symbol: Optional[str] = None,
        issue_type: Optional[str] = None,
        severity: Optional[str] = None,
        check_id: Optional[str] = None,
        start_date=None,
        end_date=None,
        limit: int = 200,
        skip: int = 0,
    ) -> Dict[str, Any]:
        """查询已记录的问题"""
        if self.issues is None:
            await self.initialize()
        query: Dict[str, Any] = {}
        if symbol:
            query["symbol"] = str(symbol).zfill(6)
        if issue_type:
            query["issue_type"] = issue_type
        if severity:
            query["severity"] = severity
        if check_id:
            query["check_id"] = check_id
        start = normalize_trade_date(start_date)
        end = normalize_trade_date(end_date)
        if start or end:
            query["trade_date"] = {}
            if start:
                query["trade_date"]["$gte"] = start
            if end:
                query["trade_date"]["$lte"] = end
        limit = max(1, min(int(limit), 1000))
        cursor = (
            self.issues.find(query, {"_id": 0})
            .sort("checked_at", -1)
            .skip(max(0, int(skip)))
            .limit(limit)
        )
        items = await cursor.to_list(length=limit)
        total = await self.issues.count_documents(query)
        return {"total": total, "limit": limit, "skip": skip, "items": items}

    async def get_report(self, check_id: Optional[str] = None) -> Dict[str, Any]:
        """汇总报告：按类型/严重级别/股票聚合；不传 check_id 时用最近一次批次。"""
        if self.issues is None:
            await self.initialize()

        if not check_id:
            latest = await self.issues.find_one({}, sort=[("checked_at", -1)])
            check_id = latest.get("check_id") if latest else None
        if not check_id:
            return {"check_id": None, "total": 0, "by_type": {}, "by_severity": {}, "top_symbols": []}

        match = {"$match": {"check_id": check_id}}
        by_type = await self._aggregate(match, "$issue_type")
        by_severity = await self._aggregate(match, "$severity")
        top_symbols = await self._aggregate(match, "$symbol", limit=20)
        total = await self.issues.count_documents({"check_id": check_id})
        return {
            "check_id": check_id,
            "total": total,
            "by_type": by_type,
            "by_severity": by_severity,
            "top_symbols": top_symbols,
        }

    async def _aggregate(self, match, field: str, limit: int = 50) -> Dict[str, int]:
        pipeline = [
            match,
            {"$group": {"_id": field, "count": {"$sum": 1}}},
            {"$sort": {"count": -1}},
            {"$limit": limit},
        ]
        result = {}
        async for doc in self.issues.aggregate(pipeline):
            result[str(doc["_id"])] = doc["count"]
        return result

    async def clear_issues(self, check_id: Optional[str] = None) -> int:
        """清理问题记录（按批次或全部）"""
        if self.issues is None:
            await self.initialize()
        query = {"check_id": check_id} if check_id else {}
        result = await self.issues.delete_many(query)
        return result.deleted_count


def _num(value) -> Optional[float]:
    if value is None:
        return None
    try:
        result = float(value)
        if result != result:  # NaN
            return None
        return result
    except (TypeError, ValueError):
        return None


_service: Optional[MarketDataQualityService] = None


async def get_market_data_quality_service() -> MarketDataQualityService:
    global _service
    if _service is None:
        _service = MarketDataQualityService()
        await _service.initialize()
    return _service
