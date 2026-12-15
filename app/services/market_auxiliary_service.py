#!/usr/bin/env python3
"""
辅助行情数据服务

补齐量化研究常用的“非个股行情”数据，全部来自 Tushare，统一落 MongoDB：

    数据集                集合                          Tushare 接口
    指数行情              stock_index_quotes            index_daily
    概念板块列表          stock_concepts                concept / ths_index
    概念成分股            stock_concept_members         concept_detail / ths_member
    两融余额              stock_margin_summary          margin
    两融标的明细          stock_margin_detail           margin_detail
    北向资金              stock_northbound_flow         moneyflow_hsgt
    ETF 基础信息          etf_basics                    fund_basic
    ETF 行情              etf_quotes                    fund_daily
    可转债基础信息        convertible_basics            cb_basic
    可转债行情            convertible_quotes            cb_daily
    国债逆回购行情        repo_quotes                   repo_daily

设计要点：
- 每个数据集都带 trade_date / date 字段，可配合 PIT 版本做 as-of 查询。
- 同步失败不影响其他数据集，返回结构统一为 {success, dataset, upserted, failed}。
- 所有写入使用 UpdateOne(upsert=True)，重复同步幂等。
"""
from __future__ import annotations

import asyncio
import logging
import os
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

from app.core.database import get_mongo_db
from app.services import auxiliary_akshare_source
from app.services.auxiliary_akshare_source import SourceResult
from app.utils.market_time import normalize_trade_date, to_compact_date
from app.utils.timezone import now_tz

logger = logging.getLogger(__name__)

# 集合名
INDEX_QUOTES = "stock_index_quotes"
CONCEPTS = "stock_concepts"
CONCEPT_MEMBERS = "stock_concept_members"
MARGIN_SUMMARY = "stock_margin_summary"
MARGIN_DETAIL = "stock_margin_detail"
NORTHBOUND = "stock_northbound_flow"
ETF_BASICS = "etf_basics"
ETF_QUOTES = "etf_quotes"
CB_BASICS = "convertible_basics"
CB_QUOTES = "convertible_quotes"
REPO_QUOTES = "repo_quotes"

# 常用 ETF / 可转债代码前缀，用于过滤 fund_basic 的 fund_type
DATASET_LABELS = {
    "index_quotes": "指数行情",
    "concepts": "概念板块",
    "concept_members": "概念成分股",
    "margin_summary": "两融余额",
    "margin_detail": "两融标的明细",
    "northbound": "北向资金",
    "etf_basics": "ETF 基础信息",
    "etf_quotes": "ETF 行情",
    "convertible_basics": "可转债基础信息",
    "convertible_quotes": "可转债行情",
    "repo_quotes": "国债逆回购",
}

# 数据源优先级：可用环境变量 AUXILIARY_SOURCE_PRIORITY 覆盖，
# 例如 "akshare,tushare"（默认）或 "tushare"（只用 Tushare）。
# AKShare 免费无需 token；Tushare 需要有效 token 与接口权限。
DEFAULT_SOURCE_PRIORITY = ("akshare", "tushare")
SUPPORTED_SOURCES = ("akshare", "tushare")


def _source_priority() -> Tuple[str, ...]:
    raw = os.getenv("AUXILIARY_SOURCE_PRIORITY", "")
    if not raw.strip():
        return DEFAULT_SOURCE_PRIORITY
    items = tuple(
        item.strip().lower() for item in raw.split(",") if item.strip().lower() in SUPPORTED_SOURCES
    )
    return items or DEFAULT_SOURCE_PRIORITY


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


def _symbol_of(ts_code) -> Optional[str]:
    if not ts_code:
        return None
    return str(ts_code).split(".")[0].zfill(6)


class MarketAuxiliaryDataService:
    """指数 / 概念 / 两融 / 北向 / ETF / 可转债 / 逆回购"""

    def __init__(self):
        self.db = None
        self._collections: Dict[str, Any] = {}

    # ------------------------------------------------------------------ #
    # 初始化
    # ------------------------------------------------------------------ #
    async def initialize(self):
        try:
            self.db = get_mongo_db()
            for key, name in {
                "index_quotes": INDEX_QUOTES,
                "concepts": CONCEPTS,
                "concept_members": CONCEPT_MEMBERS,
                "margin_summary": MARGIN_SUMMARY,
                "margin_detail": MARGIN_DETAIL,
                "northbound": NORTHBOUND,
                "etf_basics": ETF_BASICS,
                "etf_quotes": ETF_QUOTES,
                "cb_basics": CB_BASICS,
                "cb_quotes": CB_QUOTES,
                "repo_quotes": REPO_QUOTES,
            }.items():
                self._collections[key] = self.db[name]
            await self._ensure_indexes()
            logger.info("✅ 辅助行情数据服务初始化成功")
        except Exception as e:
            logger.error(f"❌ 辅助行情数据服务初始化失败: {e}")
            raise

    async def _ensure_indexes(self):
        specs = [
            ("index_quotes", [("symbol", 1), ("trade_date", 1)], "idx_symbol_date", True),
            ("index_quotes", [("trade_date", -1)], "idx_date", False),
            ("concepts", [("concept_code", 1)], "concept_code_unique", True),
            ("concept_members", [("concept_code", 1), ("symbol", 1), ("trade_date", 1)], "member_unique", True),
            ("margin_summary", [("trade_date", 1)], "margin_date_unique", True),
            ("margin_detail", [("symbol", 1), ("trade_date", 1)], "margin_detail_unique", True),
            ("northbound", [("trade_date", 1)], "northbound_date_unique", True),
            ("etf_basics", [("symbol", 1)], "etf_symbol_unique", True),
            ("etf_quotes", [("symbol", 1), ("trade_date", 1)], "etf_quote_unique", True),
            ("cb_basics", [("symbol", 1)], "cb_symbol_unique", True),
            ("cb_quotes", [("symbol", 1), ("trade_date", 1)], "cb_quote_unique", True),
            ("repo_quotes", [("symbol", 1), ("trade_date", 1)], "repo_quote_unique", True),
        ]
        for key, fields, name, unique in specs:
            try:
                await self._collections[key].create_index(
                    fields, name=name, unique=unique, background=True
                )
            except Exception as e:
                logger.warning(f"⚠️ 索引 {name} 创建告警: {e}")

    async def _api(self):
        """获取 Tushare api，失败返回 None"""
        try:
            from tradingagents.dataflows.providers.china.tushare import get_tushare_provider

            provider = get_tushare_provider()
            if provider is None or getattr(provider, "api", None) is None:
                return None
            return provider.api
        except Exception as e:
            logger.warning(f"Tushare 不可用: {e}")
            return None

    # ------------------------------------------------------------------ #
    # 通用批量写入
    # ------------------------------------------------------------------ #
    async def _bulk_upsert(
        self,
        collection_key: str,
        operations_builder: Callable[[Any], Optional[Dict[str, Any]]],
        df,
    ) -> int:
        """把 DataFrame 逐行转换为 UpdateOne 并批量写入"""
        if df is None or getattr(df, "empty", True):
            return 0
        from pymongo import UpdateOne

        collection = self._collections[collection_key]
        operations = []
        now = now_tz()
        for _, row in df.iterrows():
            try:
                built = operations_builder(row)
            except Exception as e:
                logger.debug(f"跳过异常行: {e}")
                continue
            if not built:
                continue
            filter_doc, set_doc = built
            set_doc.setdefault("updated_at", now)
            operations.append(UpdateOne(filter_doc, {"$set": set_doc}, upsert=True))

        if not operations:
            return 0
        result = await collection.bulk_write(operations, ordered=False)
        return result.upserted_count + result.modified_count

    # ------------------------------------------------------------------ #
    # 数据源调度
    # ------------------------------------------------------------------ #
    async def _sync_with_sources(
        self,
        dataset: str,
        handlers: Dict[str, Callable[[], Any]],
    ) -> Dict[str, Any]:
        """按 AUXILIARY_SOURCE_PRIORITY 依次尝试各数据源，成功即返回。

        handlers: {"akshare": async () -> result, "tushare": async () -> result}
        返回的 result 会附加 source / attempts 字段，便于前端与日志定位。
        """
        attempts: List[Dict[str, Any]] = []
        clean_fallback: Optional[Dict[str, Any]] = None

        for source in _source_priority():
            handler = handlers.get(source)
            if handler is None:
                continue
            try:
                result = await handler()
            except Exception as e:  # noqa: BLE001
                logger.warning(f"⚠️ [{dataset}] 数据源 {source} 同步异常: {e}")
                attempts.append({"source": source, "success": False, "message": str(e)})
                continue

            upserted = int(result.get("upserted") or 0) + int(result.get("detail_upserted") or 0)
            failed = result.get("failed") or []
            attempts.append(
                {
                    "source": source,
                    "success": bool(result.get("success")),
                    "upserted": upserted,
                    "failed_count": len(failed),
                    "message": result.get("message"),
                }
            )

            if result.get("success") and upserted > 0:
                result["source"] = source
                result["attempts"] = attempts
                return result

            # 没有写入但也没有失败：可能是非交易日，先留着作为兜底，继续尝试下一个源
            if result.get("success") and not failed and clean_fallback is None:
                clean_fallback = {**result, "source": source}

        # 只有当没有任何数据源报错时，才把「成功但没有数据」当作非交易日一类的正常空结果
        has_failure = any(a.get("success") is False for a in attempts)
        if clean_fallback is not None and not has_failure:
            clean_fallback["attempts"] = attempts
            return clean_fallback

        messages = "；".join(
            f"{a['source']}: {a.get('message') or a.get('failed_count', 0)} 个标的失败"
            for a in attempts
        )
        return {
            "success": False,
            "dataset": dataset,
            "message": messages or "所有数据源均不可用",
            "attempts": attempts,
        }

    # ------------------------------------------------------------------ #
    # 指数行情
    # ------------------------------------------------------------------ #
    async def sync_index_quotes(
        self,
        index_codes: Optional[Sequence[str]] = None,
        start_date=None,
        end_date=None,
    ) -> Dict[str, Any]:
        """同步指数日线（默认上证/深证/创业板/沪深300 等）。

        数据源按 AUXILIARY_SOURCE_PRIORITY 依次尝试（默认 akshare → tushare）。
        """
        return await self._sync_with_sources(
            "index_quotes",
            {
                "akshare": lambda: self._akshare_index_quotes(index_codes, start_date, end_date),
                "tushare": lambda: self._tushare_index_quotes(index_codes, start_date, end_date),
            },
        )

    async def _akshare_index_quotes(
        self, index_codes: Optional[Sequence[str]], start_date, end_date
    ) -> Dict[str, Any]:
        from app.services.market_reference_service import COMMON_INDEXES

        if self.db is None:
            await self.initialize()

        codes = list(index_codes or COMMON_INDEXES.keys())
        start = to_compact_date(normalize_trade_date(start_date) or "2005-01-01")
        end = to_compact_date(normalize_trade_date(end_date) or now_tz().strftime("%Y-%m-%d"))

        res: SourceResult = await auxiliary_akshare_source.index_quotes(codes, start, end)
        total = await self._bulk_upsert("index_quotes", self._index_quote_doc, res.df)

        if total == 0 and res.failed:
            return {
                "success": False,
                "dataset": "index_quotes",
                "message": f"AKShare 指数行情全部失败: {res.errors[:3]}",
                "failed": res.failed,
            }
        return {
            "success": True, "dataset": "index_quotes", "provider": "akshare",
            "indexes": len(codes), "upserted": total, "failed": res.failed,
            "start_date": start, "end_date": end,
        }

    async def _tushare_index_quotes(
        self, index_codes: Optional[Sequence[str]], start_date, end_date
    ) -> Dict[str, Any]:
        from app.services.market_reference_service import COMMON_INDEXES

        api = await self._api()
        if api is None:
            return {"success": False, "dataset": "index_quotes", "message": "Tushare 未配置或不可用"}

        codes = list(index_codes or COMMON_INDEXES.keys())
        start = to_compact_date(normalize_trade_date(start_date) or "2005-01-01")
        end = to_compact_date(normalize_trade_date(end_date) or now_tz().strftime("%Y-%m-%d"))

        total, failed = 0, []
        for code in codes:
            try:
                df = await asyncio.to_thread(api.index_daily, ts_code=code, start_date=start, end_date=end)
                total += await self._bulk_upsert("index_quotes", self._index_quote_doc, df)
            except Exception as e:
                logger.warning(f"⚠️ 指数 {code} 行情同步失败: {e}")
                failed.append(code)

        return {
            "success": True, "dataset": "index_quotes", "provider": "tushare",
            "indexes": len(codes), "upserted": total, "failed": failed,
            "start_date": start, "end_date": end,
        }

    def _index_quote_doc(self, row) -> Optional[Dict[str, Any]]:
        ts_code = row.get("ts_code")
        trade_date = normalize_trade_date(row.get("trade_date"))
        if not ts_code or not trade_date:
            return None
        return (
            {"index_code": str(ts_code), "trade_date": trade_date},
            {
                "index_code": str(ts_code),
                "symbol": _symbol_of(ts_code),
                "trade_date": trade_date,
                "open": _num(row.get("open")),
                "high": _num(row.get("high")),
                "low": _num(row.get("low")),
                "close": _num(row.get("close")),
                "pre_close": _num(row.get("pre_close")),
                "change": _num(row.get("change")),
                "pct_chg": _num(row.get("pct_chg")),
                "volume": _num(row.get("vol")),
                "amount": _num(row.get("amount")),
                "source": row.get("source") or "tushare",
            },
        )

    # ------------------------------------------------------------------ #
    # 概念板块
    # ------------------------------------------------------------------ #
    async def sync_concepts(self, use_ths: bool = True) -> Dict[str, Any]:
        """同步概念板块列表（按数据源优先级，AKShare 用同花顺板块名，Tushare 用 ths_index/concept）。"""
        return await self._sync_with_sources(
            "concepts",
            {
                "akshare": self._akshare_concepts,
                "tushare": lambda: self._tushare_concepts(use_ths),
            },
        )

    async def _akshare_concepts(self) -> Dict[str, Any]:
        if self.db is None:
            await self.initialize()

        res: SourceResult = await auxiliary_akshare_source.concepts()

        def builder(row):
            code = row.get("code")
            name = row.get("name")
            if not code or not name:
                return None
            return (
                {"concept_code": str(code)},
                {"concept_code": str(code), "name": name, "source": "akshare.ths_index"},
            )

        saved = await self._bulk_upsert("concepts", builder, res.df)
        return {"success": True, "dataset": "concepts", "provider": "akshare",
                "source": "akshare.ths_index", "upserted": saved}

    async def _tushare_concepts(self, use_ths: bool = True) -> Dict[str, Any]:
        api = await self._api()
        if api is None:
            return {"success": False, "dataset": "concepts", "message": "Tushare 未配置或不可用"}

        df, source = None, None
        if use_ths and hasattr(api, "ths_index"):
            try:
                df = await asyncio.to_thread(api.ths_index, exchange="A", type="N")
                source = "tushare.ths_index"
            except Exception as e:
                logger.warning(f"ths_index 失败，回退 concept: {e}")
        if df is None or getattr(df, "empty", True):
            if hasattr(api, "concept"):
                df = await asyncio.to_thread(api.concept)
                source = "tushare.concept"

        def builder(row):
            code = row.get("ts_code") or row.get("code")
            name = row.get("name")
            if not code or not name:
                return None
            return (
                {"concept_code": str(code)},
                {
                    "concept_code": str(code),
                    "name": name,
                    "source": source,
                    "member_count": _num(row.get("count")),
                },
            )

        saved = await self._bulk_upsert("concepts", builder, df)
        return {"success": True, "dataset": "concepts", "provider": "tushare",
                "source": source, "upserted": saved}

    async def sync_concept_members(
        self, concept_codes: Optional[Sequence[str]] = None, limit_concepts: int = 200
    ) -> Dict[str, Any]:
        """同步概念成分股（按数据源优先级）。"""
        return await self._sync_with_sources(
            "concept_members",
            {
                "akshare": lambda: self._akshare_concept_members(concept_codes, limit_concepts),
                "tushare": lambda: self._tushare_concept_members(concept_codes, limit_concepts),
            },
        )

    async def _concept_docs(self, concept_codes: Optional[Sequence[str]], limit: int) -> List[Dict[str, Any]]:
        if self.db is None:
            await self.initialize()
        projection = {"concept_code": 1, "name": 1, "_id": 0}
        if concept_codes:
            cursor = self._collections["concepts"].find(
                {"concept_code": {"$in": list(concept_codes)}}, projection
            ).limit(limit)
        else:
            cursor = self._collections["concepts"].find({}, projection).limit(limit)
        return [doc async for doc in cursor]

    async def _akshare_concept_members(
        self, concept_codes: Optional[Sequence[str]], limit_concepts: int
    ) -> Dict[str, Any]:
        docs = await self._concept_docs(concept_codes, limit_concepts)
        trade_date = now_tz().strftime("%Y-%m-%d")
        res: SourceResult = await auxiliary_akshare_source.concept_members(
            docs, trade_date, limit_concepts
        )

        def builder(row):
            symbol = _symbol_of(row.get("con_code"))
            if not symbol:
                return None
            return (
                {"concept_code": row.get("concept_code"), "symbol": symbol, "trade_date": trade_date},
                {
                    "concept_code": row.get("concept_code"),
                    "symbol": symbol,
                    "stock_name": row.get("name"),
                    "trade_date": trade_date,
                    "source": "akshare",
                },
            )

        total = await self._bulk_upsert("concept_members", builder, res.df)
        if total == 0 and res.failed:
            return {
                "success": False, "dataset": "concept_members",
                "message": f"AKShare 概念成分全部失败: {res.errors[:3]}",
                "failed": res.failed[:50],
            }
        return {
            "success": True, "dataset": "concept_members", "provider": "akshare",
            "concepts": len(docs), "upserted": total,
            "failed_count": len(res.failed), "failed": res.failed[:50],
        }

    async def _tushare_concept_members(
        self, concept_codes: Optional[Sequence[str]], limit_concepts: int
    ) -> Dict[str, Any]:
        api = await self._api()
        if api is None:
            return {"success": False, "dataset": "concept_members", "message": "Tushare 未配置或不可用"}
        if self.db is None:
            await self.initialize()

        codes = list(concept_codes or [])
        if not codes:
            cursor = self._collections["concepts"].find({}, {"concept_code": 1, "_id": 0}).limit(limit_concepts)
            codes = [doc["concept_code"] async for doc in cursor]

        trade_date = now_tz().strftime("%Y-%m-%d")
        total, failed = 0, []
        for code in codes:
            try:
                if hasattr(api, "ths_member"):
                    df = await asyncio.to_thread(api.ths_member, ts_code=code)
                else:
                    df = await asyncio.to_thread(api.concept_detail, id=code)

                def builder(row, _code=code):
                    ts_code = row.get("con_code") or row.get("ts_code")
                    symbol = _symbol_of(ts_code)
                    if not symbol:
                        return None
                    return (
                        {"concept_code": _code, "symbol": symbol, "trade_date": trade_date},
                        {
                            "concept_code": _code,
                            "symbol": symbol,
                            "stock_name": row.get("name") or row.get("con_name"),
                            "trade_date": trade_date,
                            "source": "tushare",
                        },
                    )

                total += await self._bulk_upsert("concept_members", builder, df)
            except Exception as e:
                logger.warning(f"⚠️ 概念 {code} 成分同步失败: {e}")
                failed.append(code)

        return {
            "success": True, "dataset": "concept_members", "provider": "tushare",
            "concepts": len(codes), "upserted": total,
            "failed_count": len(failed), "failed": failed[:50],
        }

    # ------------------------------------------------------------------ #
    # 两融 / 北向
    # ------------------------------------------------------------------ #
    async def sync_margin(self, start_date=None, end_date=None, detail: bool = False) -> Dict[str, Any]:
        """同步两融余额（margin）与可选的标的明细（margin_detail），按数据源优先级。"""
        return await self._sync_with_sources(
            "margin_summary",
            {
                "akshare": lambda: self._akshare_margin(start_date, end_date, detail),
                "tushare": lambda: self._tushare_margin(start_date, end_date, detail),
            },
        )

    async def _akshare_margin(self, start_date, end_date, detail: bool) -> Dict[str, Any]:
        if self.db is None:
            await self.initialize()
        start = to_compact_date(normalize_trade_date(start_date) or "2010-03-31")
        end = to_compact_date(normalize_trade_date(end_date) or now_tz().strftime("%Y-%m-%d"))

        res: SourceResult = await auxiliary_akshare_source.margin(start, end)
        saved = await self._bulk_upsert("margin_summary", self._margin_doc, res.df)

        detail_saved = 0
        if detail:
            detail_res = await auxiliary_akshare_source.margin_detail(start, end)
            detail_saved = await self._bulk_upsert("margin_detail", self._margin_detail_doc, detail_res.df)

        if saved == 0 and res.errors:
            return {
                "success": False, "dataset": "margin_summary",
                "message": f"AKShare 两融全部失败: {res.errors[:3]}",
            }
        return {
            "success": True, "dataset": "margin_summary", "provider": "akshare",
            "upserted": saved, "detail_upserted": detail_saved,
            "start_date": start, "end_date": end,
        }

    async def _tushare_margin(self, start_date, end_date, detail: bool) -> Dict[str, Any]:
        api = await self._api()
        if api is None:
            return {"success": False, "dataset": "margin_summary", "message": "Tushare 未配置或不可用"}

        start = to_compact_date(normalize_trade_date(start_date) or "2010-03-31")
        end = to_compact_date(normalize_trade_date(end_date) or now_tz().strftime("%Y-%m-%d"))

        df = await asyncio.to_thread(api.margin, start_date=start, end_date=end)
        saved = await self._bulk_upsert("margin_summary", self._margin_doc, df)

        detail_saved = 0
        if detail:
            df_detail = await asyncio.to_thread(api.margin_detail, start_date=start, end_date=end)
            detail_saved = await self._bulk_upsert("margin_detail", self._margin_detail_doc, df_detail)

        return {
            "success": True, "dataset": "margin_summary", "provider": "tushare",
            "upserted": saved, "detail_upserted": detail_saved,
            "start_date": start, "end_date": end,
        }

    def _margin_doc(self, row) -> Optional[Dict[str, Any]]:
        trade_date = normalize_trade_date(row.get("trade_date"))
        if not trade_date:
            return None
        exchange_id = str(row.get("exchange_id") or "SSE")
        return (
            {"exchange_id": exchange_id, "trade_date": trade_date},
            {
                "exchange_id": exchange_id,
                "trade_date": trade_date,
                "rzye": _num(row.get("rzye")),
                "rzmre": _num(row.get("rzmre")),
                "rzche": _num(row.get("rzche")),
                "rqye": _num(row.get("rqye")),
                "rqmcl": _num(row.get("rqmcl")),
                "rzrqye": _num(row.get("rzrqye")),
                "source": row.get("source") or "tushare",
            },
        )

    def _margin_detail_doc(self, row) -> Optional[Dict[str, Any]]:
        symbol = _symbol_of(row.get("ts_code"))
        trade_date = normalize_trade_date(row.get("trade_date"))
        if not symbol or not trade_date:
            return None
        return (
            {"symbol": symbol, "trade_date": trade_date},
            {
                "symbol": symbol,
                "trade_date": trade_date,
                "name": row.get("name"),
                "rzye": _num(row.get("rzye")),
                "rqye": _num(row.get("rqye")),
                "rzrqye": _num(row.get("rzrqye")),
                "rzmre": _num(row.get("rzmre")),
                "source": row.get("source") or "tushare",
            },
        )

    async def sync_northbound(self, start_date=None, end_date=None) -> Dict[str, Any]:
        """同步北向资金（沪深股通成交净流入），按数据源优先级。"""
        return await self._sync_with_sources(
            "northbound",
            {
                "akshare": lambda: self._akshare_northbound(start_date, end_date),
                "tushare": lambda: self._tushare_northbound(start_date, end_date),
            },
        )

    def _northbound_doc(self, row, source: str):
        trade_date = normalize_trade_date(row.get("trade_date"))
        if not trade_date:
            return None
        return (
            {"trade_date": trade_date},
            {
                "trade_date": trade_date,
                "ggt_ss": _num(row.get("ggt_ss")),
                "ggt_sz": _num(row.get("ggt_sz")),
                "hgt": _num(row.get("hgt")),
                "sgt": _num(row.get("sgt")),
                "north_money": _num(row.get("north_money")),
                "south_money": _num(row.get("south_money")),
                "source": source,
            },
        )

    async def _akshare_northbound(self, start_date, end_date) -> Dict[str, Any]:
        if self.db is None:
            await self.initialize()
        start = normalize_trade_date(start_date) or "2014-11-17"
        end = normalize_trade_date(end_date) or now_tz().strftime("%Y-%m-%d")

        res: SourceResult = await auxiliary_akshare_source.northbound(start, end)
        saved = await self._bulk_upsert(
            "northbound", lambda row: self._northbound_doc(row, "akshare"), res.df
        )
        if saved == 0 and res.errors:
            return {
                "success": False, "dataset": "northbound",
                "message": f"AKShare 北向资金全部失败: {res.errors[:3]}",
            }
        return {
            "success": True, "dataset": "northbound", "provider": "akshare",
            "upserted": saved, "start_date": start, "end_date": end,
        }

    async def _tushare_northbound(self, start_date, end_date) -> Dict[str, Any]:
        api = await self._api()
        if api is None:
            return {"success": False, "dataset": "northbound", "message": "Tushare 未配置或不可用"}

        start = to_compact_date(normalize_trade_date(start_date) or "2014-11-17")
        end = to_compact_date(normalize_trade_date(end_date) or now_tz().strftime("%Y-%m-%d"))
        df = await asyncio.to_thread(api.moneyflow_hsgt, start_date=start, end_date=end)

        saved = await self._bulk_upsert(
            "northbound", lambda row: self._northbound_doc(row, "tushare"), df
        )
        return {"success": True, "dataset": "northbound", "provider": "tushare",
                "upserted": saved, "start_date": start, "end_date": end}

    # ------------------------------------------------------------------ #
    # ETF / 可转债 / 逆回购
    # ------------------------------------------------------------------ #
    async def sync_etf(self, start_date=None, end_date=None, quote: bool = True) -> Dict[str, Any]:
        """同步 ETF 基础信息与行情（按数据源优先级）。"""
        return await self._sync_with_sources(
            "etf_basics",
            {
                "akshare": lambda: self._akshare_etf(start_date, end_date, quote),
                "tushare": lambda: self._tushare_etf(start_date, end_date, quote),
            },
        )

    def _etf_basics_doc(self, row, source: str):
        ts_code = row.get("ts_code")
        symbol = _symbol_of(ts_code)
        if not symbol:
            return None
        return (
            {"symbol": symbol},
            {
                "symbol": symbol,
                "ts_code": str(ts_code),
                "name": row.get("name"),
                "management": row.get("management"),
                "fund_type": row.get("fund_type"),
                "found_date": normalize_trade_date(row.get("found_date")),
                "list_date": normalize_trade_date(row.get("list_date")),
                "delist_date": normalize_trade_date(row.get("delist_date")),
                "status": row.get("status"),
                "source": source,
            },
        )

    async def _codes_from(self, collection_key: str, limit: int = 50) -> List[str]:
        if self.db is None:
            return []
        cursor = self._collections[collection_key].find({}, {"ts_code": 1, "_id": 0}).limit(limit)
        return [doc["ts_code"] async for doc in cursor if doc.get("ts_code")]

    async def _akshare_etf(self, start_date, end_date, quote: bool) -> Dict[str, Any]:
        if self.db is None:
            await self.initialize()

        res: SourceResult = await auxiliary_akshare_source.etf_basics()
        basics = await self._bulk_upsert(
            "etf_basics", lambda row: self._etf_basics_doc(row, "akshare"), res.df
        )

        quotes = 0
        if quote:
            start = normalize_trade_date(start_date) or now_tz().strftime("%Y-%m-%d")
            end = normalize_trade_date(end_date) or now_tz().strftime("%Y-%m-%d")
            codes = await self._codes_from("etf_basics")
            qres: SourceResult = await auxiliary_akshare_source.etf_quotes(codes, start, end)
            quotes = await self._bulk_upsert("etf_quotes", self._quote_doc_builder("etf_quotes"), qres.df)

        if basics == 0 and res.empty:
            return {"success": False, "dataset": "etf_basics", "message": "AKShare ETF 列表为空"}
        return {"success": True, "dataset": "etf_basics", "provider": "akshare",
                "upserted": basics, "quote_upserted": quotes}

    async def _tushare_etf(self, start_date, end_date, quote: bool) -> Dict[str, Any]:
        api = await self._api()
        if api is None:
            return {"success": False, "dataset": "etf_basics", "message": "Tushare 未配置或不可用"}

        df = await asyncio.to_thread(api.fund_basic, market="E")
        basics = await self._bulk_upsert(
            "etf_basics", lambda row: self._etf_basics_doc(row, "tushare"), df
        )

        quotes = 0
        if quote:
            start = to_compact_date(normalize_trade_date(start_date) or now_tz().strftime("%Y-%m-%d"))
            end = to_compact_date(normalize_trade_date(end_date) or now_tz().strftime("%Y-%m-%d"))
            for code in await self._codes_from("etf_basics"):
                try:
                    df_q = await asyncio.to_thread(api.fund_daily, ts_code=code, start_date=start, end_date=end)
                    quotes += await self._bulk_upsert("etf_quotes", self._quote_doc_builder("etf_quotes"), df_q)
                except Exception as e:
                    logger.debug(f"ETF {code} 行情失败: {e}")

        return {"success": True, "dataset": "etf_basics", "provider": "tushare",
                "upserted": basics, "quote_upserted": quotes}

    async def sync_convertible(self, start_date=None, end_date=None, quote: bool = True) -> Dict[str, Any]:
        """同步可转债基础信息与行情（按数据源优先级）。"""
        return await self._sync_with_sources(
            "convertible_basics",
            {
                "akshare": lambda: self._akshare_convertible(start_date, end_date, quote),
                "tushare": lambda: self._tushare_convertible(start_date, end_date, quote),
            },
        )

    def _cb_basics_doc(self, row, source: str):
        ts_code = row.get("ts_code")
        symbol = _symbol_of(ts_code)
        if not symbol:
            return None
        return (
            {"symbol": symbol},
            {
                "symbol": symbol,
                "ts_code": str(ts_code),
                "bond_short_name": row.get("bond_short_name"),
                "stock_code": _symbol_of(row.get("stk_code")),
                "stock_name": row.get("stk_name"),
                "list_date": normalize_trade_date(row.get("list_date")),
                "delist_date": normalize_trade_date(row.get("delist_date")),
                "maturity_date": normalize_trade_date(row.get("maturity_date")),
                "par": _num(row.get("par")),
                "issue_size": _num(row.get("issue_size")),
                "value_date": normalize_trade_date(row.get("value_date")),
                "source": source,
            },
        )

    async def _akshare_convertible(self, start_date, end_date, quote: bool) -> Dict[str, Any]:
        if self.db is None:
            await self.initialize()

        res: SourceResult = await auxiliary_akshare_source.convertible_basics()
        basics = await self._bulk_upsert(
            "cb_basics", lambda row: self._cb_basics_doc(row, "akshare"), res.df
        )

        quotes = 0
        if quote:
            start = normalize_trade_date(start_date) or now_tz().strftime("%Y-%m-%d")
            end = normalize_trade_date(end_date) or now_tz().strftime("%Y-%m-%d")
            codes = await self._codes_from("cb_basics")
            qres: SourceResult = await auxiliary_akshare_source.convertible_quotes(codes, start, end)
            quotes = await self._bulk_upsert("cb_quotes", self._quote_doc_builder("cb_quotes"), qres.df)

        if basics == 0 and res.empty:
            return {"success": False, "dataset": "convertible_basics", "message": "AKShare 可转债列表为空"}
        return {"success": True, "dataset": "convertible_basics", "provider": "akshare",
                "upserted": basics, "quote_upserted": quotes}

    async def _tushare_convertible(self, start_date, end_date, quote: bool) -> Dict[str, Any]:
        api = await self._api()
        if api is None:
            return {"success": False, "dataset": "convertible_basics", "message": "Tushare 未配置或不可用"}

        df = await asyncio.to_thread(api.cb_basic)
        basics = await self._bulk_upsert(
            "cb_basics", lambda row: self._cb_basics_doc(row, "tushare"), df
        )

        quotes = 0
        if quote:
            start = to_compact_date(normalize_trade_date(start_date) or now_tz().strftime("%Y-%m-%d"))
            end = to_compact_date(normalize_trade_date(end_date) or now_tz().strftime("%Y-%m-%d"))
            for code in await self._codes_from("cb_basics"):
                try:
                    df_q = await asyncio.to_thread(api.cb_daily, ts_code=code, start_date=start, end_date=end)
                    quotes += await self._bulk_upsert("cb_quotes", self._quote_doc_builder("cb_quotes"), df_q)
                except Exception as e:
                    logger.debug(f"可转债 {code} 行情失败: {e}")

        return {"success": True, "dataset": "convertible_basics", "provider": "tushare",
                "upserted": basics, "quote_upserted": quotes}

    async def sync_repo(self, trade_date=None) -> Dict[str, Any]:
        """同步国债逆回购行情（按数据源优先级）。"""
        return await self._sync_with_sources(
            "repo_quotes",
            {
                "akshare": lambda: self._akshare_repo(trade_date),
                "tushare": lambda: self._tushare_repo(trade_date),
            },
        )

    async def _akshare_repo(self, trade_date) -> Dict[str, Any]:
        if self.db is None:
            await self.initialize()
        target = normalize_trade_date(trade_date) or now_tz().strftime("%Y-%m-%d")
        res: SourceResult = await auxiliary_akshare_source.repo(target)
        saved = await self._bulk_upsert("repo_quotes", self._quote_doc_builder("repo_quotes"), res.df)
        if saved == 0 and res.errors:
            return {
                "success": False, "dataset": "repo_quotes",
                "message": f"AKShare 逆回购全部失败: {res.errors[:3]}",
            }
        return {"success": True, "dataset": "repo_quotes", "provider": "akshare",
                "upserted": saved, "trade_date": target}

    async def _tushare_repo(self, trade_date) -> Dict[str, Any]:
        api = await self._api()
        if api is None:
            return {"success": False, "dataset": "repo_quotes", "message": "Tushare 未配置或不可用"}

        d = to_compact_date(normalize_trade_date(trade_date) or now_tz().strftime("%Y-%m-%d"))
        df = await asyncio.to_thread(api.repo_daily, trade_date=d)
        saved = await self._bulk_upsert("repo_quotes", self._quote_doc_builder("repo_quotes"), df)
        return {"success": True, "dataset": "repo_quotes", "provider": "tushare",
                "upserted": saved, "trade_date": d}

    def _quote_doc_builder(self, collection_key: str):
        """通用 OHLCV 行情文档构造器（ETF / 可转债 / 逆回购）"""

        def builder(row):
            ts_code = row.get("ts_code")
            symbol = _symbol_of(ts_code)
            trade_date = normalize_trade_date(row.get("trade_date"))
            if not symbol or not trade_date:
                return None
            return (
                {"symbol": symbol, "trade_date": trade_date},
                {
                    "symbol": symbol,
                    "ts_code": str(ts_code),
                    "trade_date": trade_date,
                    "open": _num(row.get("open")),
                    "high": _num(row.get("high")),
                    "low": _num(row.get("low")),
                    "close": _num(row.get("close")),
                    "pre_close": _num(row.get("pre_close")),
                    "change": _num(row.get("change")),
                    "pct_chg": _num(row.get("pct_chg")),
                    "volume": _num(row.get("vol")),
                    "amount": _num(row.get("amount")),
                    "source": row.get("source") or "tushare",
                },
            )

        return builder

    # ------------------------------------------------------------------ #
    # 查询
    # ------------------------------------------------------------------ #
    async def query(
        self,
        dataset: str,
        symbol: Optional[str] = None,
        start_date=None,
        end_date=None,
        limit: int = 500,
    ) -> List[Dict[str, Any]]:
        """统一查询入口；dataset 取 DATASET_LABELS 的键。"""
        if self.db is None:
            await self.initialize()
        collection = self._collections.get(dataset)
        if collection is None:
            raise ValueError(f"未知数据集: {dataset}")

        query: Dict[str, Any] = {}
        if symbol:
            query["$or"] = [{"symbol": symbol}, {"concept_code": symbol}, {"index_code": symbol}]
        start = normalize_trade_date(start_date)
        end = normalize_trade_date(end_date)
        if start or end:
            rng: Dict[str, Any] = {}
            if start:
                rng["$gte"] = start
            if end:
                rng["$lte"] = end
            query["$and"] = [{"$or": [{"trade_date": rng}, {"date": rng}]}]

        cursor = collection.find(query, {"_id": 0}).sort("trade_date", -1).limit(limit)
        return await cursor.to_list(length=limit)

    async def get_status(self) -> Dict[str, Any]:
        """各数据集记录数（附当前数据源优先级）"""
        if self.db is None:
            await self.initialize()
        priority = list(_source_priority())
        status: Dict[str, Any] = {}
        for key in DATASET_LABELS:
            try:
                status[key] = {
                    "label": DATASET_LABELS[key],
                    "records": await self._collections[key].count_documents({}),
                    "source_priority": priority,
                }
            except Exception as e:
                status[key] = {
                    "label": DATASET_LABELS[key], "records": 0, "error": str(e),
                    "source_priority": priority,
                }
        return status


_service: Optional[MarketAuxiliaryDataService] = None


async def get_market_auxiliary_service() -> MarketAuxiliaryDataService:
    global _service
    if _service is None:
        _service = MarketAuxiliaryDataService()
        await _service.initialize()
    return _service
