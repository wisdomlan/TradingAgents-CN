#!/usr/bin/env python3
"""
PIT（Point-in-Time）数据版本服务

目的：让回测与实盘使用“同一时刻可见”的同一套数据，避免未来函数。

两条防线：
1. 数据集版本（快照）：每次同步完成后登记一个版本，记录 as_of 时间与记录数，
   回测可以钉住某个版本号，复现当时的数据视图。
2. 可用时间过滤（as-of 查询）：财务数据必须按公告日 ann_date（而不是报告期）
   过滤；行情按 trade_date 过滤。任何 as_of 查询都不会看到 as_of 之后才公开的数据。

集合::

    dataset_versions:
        {
            "dataset": "stock_financial_data",
            "version": 3,
            "as_of": datetime,          # 该版本可见的时间点（UTC）
            "record_count": 12345,
            "checksum": "…",            # 轻量指纹，用于发现数据漂移
            "status": "ready",          # building/ready/failed
            "metadata": {...},
            "note": "manual snapshot",
            "created_at": datetime
        }
"""
from __future__ import annotations

import hashlib
import logging
from datetime import datetime, timezone
from typing import Any, Dict, Iterable, List, Optional

from app.core.database import get_mongo_db
from app.utils.market_time import normalize_trade_date
from app.utils.timezone import now_tz

logger = logging.getLogger(__name__)

VERSIONS = "dataset_versions"

# 数据集 -> PIT 配置
#   date_field: 判断“何时可见”的字段（必须是公开披露时间，而非报告期）
#   key_fields: 业务主键（用于统计与去重）
DATASET_REGISTRY: Dict[str, Dict[str, Any]] = {
    "stock_daily_quotes": {"date_field": "trade_date", "key_fields": ["symbol", "trade_date"]},
    "stock_financial_data": {
        "date_field": "ann_date",
        "fallback_date_field": "report_period",
        "key_fields": ["symbol", "report_period", "data_source"],
    },
    "stock_basic_info": {"date_field": "list_date", "key_fields": ["symbol"]},
    "stock_adj_factors": {"date_field": "trade_date", "key_fields": ["symbol", "trade_date"]},
    "stock_dividend_events": {"date_field": "ex_date", "key_fields": ["symbol", "ex_date"]},
    "trade_calendar": {"date_field": "cal_date", "key_fields": ["exchange", "cal_date"]},
    "market_quotes": {"date_field": "trade_date", "key_fields": ["symbol"]},
}


class PITService:
    """数据集版本与 as-of 查询"""

    def __init__(self):
        self.db = None
        self.versions = None

    async def initialize(self):
        try:
            self.db = get_mongo_db()
            self.versions = self.db[VERSIONS]
            await self._ensure_indexes()
            logger.info("✅ PIT 数据版本服务初始化成功")
        except Exception as e:
            logger.error(f"❌ PIT 数据版本服务初始化失败: {e}")
            raise

    async def _ensure_indexes(self):
        try:
            await self.versions.create_index(
                [("dataset", 1), ("version", -1)],
                unique=True,
                name="dataset_version_unique",
                background=True,
            )
            await self.versions.create_index(
                [("dataset", 1), ("as_of", -1)], name="dataset_asof_index", background=True
            )
        except Exception as e:
            logger.warning(f"⚠️ PIT 索引创建告警（可能已存在）: {e}")

    # ------------------------------------------------------------------ #
    # 版本管理
    # ------------------------------------------------------------------ #
    async def register_version(
        self,
        dataset: str,
        as_of: Optional[datetime] = None,
        metadata: Optional[Dict[str, Any]] = None,
        note: str = "",
        status: str = "ready",
        compute_checksum: bool = True,
    ) -> Dict[str, Any]:
        """登记一个数据版本。

        as_of 表示“这个版本的数据在什么时刻对使用者可见”，默认当前时间。
        对财务数据，建议传入同步完成时间；回测时用 as_of 过滤 ann_date。
        """
        if self.versions is None:
            await self.initialize()

        as_of = as_of or datetime.now(timezone.utc)
        collection = self.db[dataset]
        record_count = await collection.count_documents({})
        checksum = await self._compute_checksum(dataset) if compute_checksum else None

        last = await self.versions.find_one(
            {"dataset": dataset}, sort=[("version", -1)], projection={"version": 1}
        )
        next_version = (last.get("version", 0) + 1) if last else 1

        doc = {
            "dataset": dataset,
            "version": next_version,
            "as_of": as_of,
            "record_count": record_count,
            "checksum": checksum,
            "status": status,
            "metadata": metadata or {},
            "note": note,
            "created_at": now_tz(),
        }
        await self.versions.insert_one(dict(doc))
        doc.pop("_id", None)
        logger.info(
            f"🏷️ 已登记数据版本 {dataset} v{next_version} (as_of={as_of}, {record_count} 条)"
        )
        return _serialize(doc)

    async def _compute_checksum(self, dataset: str) -> str:
        """轻量指纹：集合内 (数量, 最大更新时间/日期) 的摘要，用于发现数据漂移。"""
        collection = self.db[dataset]
        config = DATASET_REGISTRY.get(dataset, {})
        date_field = config.get("date_field")
        latest = None
        if date_field:
            doc = await collection.find_one({}, sort=[(date_field, -1)], projection={date_field: 1})
            latest = str(doc.get(date_field)) if doc else None
        count = await collection.count_documents({})
        raw = f"{dataset}:{count}:{latest}".encode("utf-8")
        return hashlib.sha1(raw).hexdigest()[:16]

    async def list_versions(self, dataset: str, limit: int = 50) -> List[Dict[str, Any]]:
        if self.versions is None:
            await self.initialize()
        cursor = (
            self.versions.find({"dataset": dataset}, {"_id": 0})
            .sort("version", -1)
            .limit(limit)
        )
        return [_serialize(d) for d in await cursor.to_list(length=limit)]

    async def get_version(self, dataset: str, version: int) -> Optional[Dict[str, Any]]:
        if self.versions is None:
            await self.initialize()
        doc = await self.versions.find_one(
            {"dataset": dataset, "version": int(version)}, {"_id": 0}
        )
        return _serialize(doc) if doc else None

    async def latest_version(
        self, dataset: str, as_of: Optional[datetime] = None
    ) -> Optional[Dict[str, Any]]:
        """获取 as_of（含）之前最新的版本；as_of 为空取最新。"""
        if self.versions is None:
            await self.initialize()
        query: Dict[str, Any] = {"dataset": dataset, "status": "ready"}
        if as_of is not None:
            query["as_of"] = {"$lte": _to_utc(as_of)}
        doc = await self.versions.find_one(query, {"_id": 0}, sort=[("as_of", -1), ("version", -1)])
        return _serialize(doc) if doc else None

    async def list_datasets(self) -> List[Dict[str, Any]]:
        """列出已登记版本的数据集及最新状态"""
        if self.versions is None:
            await self.initialize()
        pipeline = [
            {"$sort": {"dataset": 1, "version": -1}},
            {
                "$group": {
                    "_id": "$dataset",
                    "latest_version": {"$first": "$version"},
                    "as_of": {"$first": "$as_of"},
                    "record_count": {"$first": "$record_count"},
                    "versions": {"$sum": 1},
                }
            },
            {"$sort": {"_id": 1}},
        ]
        result = []
        async for doc in self.versions.aggregate(pipeline):
            result.append(
                {
                    "dataset": doc["_id"],
                    "latest_version": doc.get("latest_version"),
                    "as_of": _iso(doc.get("as_of")),
                    "record_count": doc.get("record_count"),
                    "version_count": doc.get("versions"),
                }
            )
        return result

    # ------------------------------------------------------------------ #
    # as-of 查询
    # ------------------------------------------------------------------ #
    def build_as_of_filter(
        self, dataset: str, as_of, extra: Optional[Dict[str, Any]] = None
    ) -> Dict[str, Any]:
        """构造 as-of 过滤条件。

        对财务数据使用 ann_date <= as_of；若记录没有 ann_date，则退回 report_period
        （保守做法：只在 as_of 报告期已过时可见）。
        对行情类数据使用 trade_date <= as_of 的日期部分。
        """
        config = DATASET_REGISTRY.get(dataset, {})
        date_field = config.get("date_field")
        fallback = config.get("fallback_date_field")
        query: Dict[str, Any] = dict(extra or {})

        if not date_field:
            return query

        if date_field == "ann_date":
            # as_of 为 datetime 时按日期比较；ann_date 存储为 YYYY-MM-DD
            as_of_date = normalize_trade_date(as_of) or now_tz().strftime("%Y-%m-%d")
            clause = {"$or": [{date_field: {"$lte": as_of_date, "$ne": None}}]}
            if fallback:
                clause["$or"].append(
                    {
                        date_field: {"$in": [None, ""]},
                        fallback: {"$lte": as_of_date},
                    }
                )
            if query:
                query = {"$and": [query, clause]}
            else:
                query = clause
        else:
            as_of_date = normalize_trade_date(as_of)
            if as_of_date:
                query[date_field] = {"$lte": as_of_date}
        return query

    async def query_as_of(
        self,
        dataset: str,
        as_of,
        query: Optional[Dict[str, Any]] = None,
        projection: Optional[Dict[str, Any]] = None,
        sort: Optional[List[tuple]] = None,
        limit: int = 500,
    ) -> List[Dict[str, Any]]:
        """执行 as-of 查询，只返回 as_of 时刻已可见的数据。"""
        if self.db is None:
            await self.initialize()
        final_query = self.build_as_of_filter(dataset, as_of, query)
        cursor = self.db[dataset].find(final_query, projection or {"_id": 0})
        if sort:
            cursor = cursor.sort(sort)
        cursor = cursor.limit(max(1, min(int(limit), 10000)))
        return await cursor.to_list(length=limit)

    async def assert_no_lookahead(
        self,
        dataset: str,
        as_of,
        records: Iterable[Dict[str, Any]],
        date_field: Optional[str] = None,
    ) -> Dict[str, Any]:
        """校验一批记录是否含未来数据。

        Returns:
            {"ok": bool, "as_of": str, "violations": [...], "violation_count": int}
        """
        config = DATASET_REGISTRY.get(dataset, {})
        field = date_field or config.get("date_field")
        as_of_date = normalize_trade_date(as_of) or now_tz().strftime("%Y-%m-%d")
        violations: List[Dict[str, Any]] = []
        total = 0
        for record in records:
            total += 1
            value = normalize_trade_date(record.get(field)) if field else None
            if value and value > as_of_date:
                violations.append(
                    {
                        "field": field,
                        "value": value,
                        "key": {k: record.get(k) for k in config.get("key_fields", [])},
                    }
                )
        return {
            "ok": not violations,
            "dataset": dataset,
            "as_of": as_of_date,
            "checked": total,
            "violation_count": len(violations),
            "violations": violations[:50],
        }

    # ------------------------------------------------------------------ #
    # 版本对比
    # ------------------------------------------------------------------ #
    async def diff_versions(self, dataset: str, version_a: int, version_b: int) -> Dict[str, Any]:
        """比较两个版本的元信息（记录数、as_of、指纹）。"""
        a = await self.get_version(dataset, version_a)
        b = await self.get_version(dataset, version_b)
        if not a or not b:
            return {"success": False, "message": "版本不存在"}
        return {
            "success": True,
            "dataset": dataset,
            "from": a,
            "to": b,
            "record_count_delta": (b.get("record_count") or 0) - (a.get("record_count") or 0),
            "checksum_changed": a.get("checksum") != b.get("checksum"),
            "as_of_delta_seconds": _as_of_delta(a.get("as_of"), b.get("as_of")),
        }


# ---------------------------------------------------------------------- #
# 工具函数
# ---------------------------------------------------------------------- #
def _to_utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def _iso(value) -> Optional[str]:
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.isoformat()
    return str(value)


def _serialize(doc: Optional[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    if not doc:
        return doc
    result = dict(doc)
    for key, value in list(result.items()):
        if isinstance(value, datetime):
            result[key] = value.isoformat()
    return result


def _as_of_delta(a, b) -> Optional[float]:
    try:
        return (_to_utc(b) - _to_utc(a)).total_seconds()
    except Exception:
        return None


_pit_service: Optional[PITService] = None


async def get_pit_service() -> PITService:
    global _pit_service
    if _pit_service is None:
        _pit_service = PITService()
        await _pit_service.initialize()
    return _pit_service


async def register_version_safely(
    dataset: str,
    metadata: Optional[Dict[str, Any]] = None,
    note: str = "",
    as_of: Optional[datetime] = None,
) -> Optional[Dict[str, Any]]:
    """同步流程用：登记版本但绝不因失败而中断同步。

    在数据同步任务结束时调用，把“本次同步完成时刻”登记为数据可见时间，
    回测即可用该 as_of 复现当时的数据视图。
    """
    try:
        service = await get_pit_service()
        return await service.register_version(
            dataset=dataset, as_of=as_of, metadata=metadata, note=note
        )
    except Exception as e:
        logger.warning(f"⚠️ 登记数据版本失败（不影响同步结果） {dataset}: {e}")
        return None
