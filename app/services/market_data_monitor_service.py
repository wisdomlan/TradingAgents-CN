#!/usr/bin/env python3
"""
行情数据监控、告警与修正闭环服务

目标：
1. 对已入库行情执行规则化脏数据/异常检测（复用 MarketDataQualityService）
2. 对多源校准发现的不一致数据生成告警
3. 通过通知中心（WebSocket + 持久化通知）推送给管理员
4. 支持自动或手动触发修正：从可信备用源重新拉取并覆盖脏数据
5. 保留完整审计记录，并支持人工确认/驳回

MongoDB 集合：
- market_data_alerts：告警记录
- market_data_repair_tasks：修正任务与审计记录
"""
from __future__ import annotations

import logging
import uuid
from datetime import timedelta
from typing import Any, Dict, List, Optional, Sequence

from app.core.database import get_mongo_db
from app.models.notification import NotificationCreate
from app.utils.timezone import now_tz

logger = logging.getLogger(__name__)

ALERTS = "market_data_alerts"
REPAIRS = "market_data_repair_tasks"

AUTO_REPAIRABLE = {
    "missing_value",
    "ohlc_logic",
    "non_positive",
    "negative_volume",
    "price_limit",
    "zero_amount",
    "cross_source_price_mismatch",
    "cross_source_volume_mismatch",
}

SEVERITY_PRIORITY = {"error": 3, "warning": 2, "info": 1}


class MarketDataMonitorService:
    """行情数据质量监控与修正服务"""

    def __init__(self):
        self.db = None
        self.alerts = None
        self.repairs = None

    async def initialize(self):
        if self.db is not None:
            return
        self.db = get_mongo_db()
        self.alerts = self.db[ALERTS]
        self.repairs = self.db[REPAIRS]
        await self._ensure_indexes()

    async def _ensure_indexes(self):
        try:
            await self.alerts.create_index(
                [("status", 1), ("severity", 1), ("created_at", -1)],
                name="status_severity_created_index", background=True,
            )
            await self.alerts.create_index(
                [("symbol", 1), ("trade_date", 1)], name="symbol_date_index", background=True,
            )
            await self.alerts.create_index(
                [("fingerprint", 1)], name="fingerprint_index", background=True,
            )
            await self.repairs.create_index(
                [("status", 1), ("created_at", -1)], name="status_created_index", background=True,
            )
            await self.repairs.create_index(
                [("alert_id", 1)], name="alert_id_index", background=True,
            )
        except Exception as e:
            logger.warning(f"⚠️ 数据监控索引创建告警（可能已存在）: {e}")

    # ------------------------------------------------------------------ #
    # 监控扫描
    # ------------------------------------------------------------------ #
    async def run_check(
        self,
        *,
        symbols: Optional[Sequence[str]] = None,
        start_date=None,
        end_date=None,
        period: str = "daily",
        data_source: Optional[str] = None,
        limit: int = 20000,
        check_gaps: bool = True,
        auto_repair: bool = True,
        repair_sources: Optional[List[str]] = None,
        alert_on_warning: bool = False,
        alert_owner: str = "admin",
    ) -> Dict[str, Any]:
        """执行质量检查并生成告警；auto_repair=True 时对适合的问题自动修正。"""
        await self.initialize()
        from app.services.market_data_quality_service import get_market_data_quality_service

        quality = await get_market_data_quality_service()
        result = await quality.check(
            symbols=symbols,
            start_date=start_date,
            end_date=end_date,
            period=period,
            data_source=data_source,
            limit=limit,
            persist=True,
            check_gaps=check_gaps,
        )
        issues = result.get("samples", [])
        # samples 默认截断 50 条，完整问题从数据库按批次读取，避免漏报。
        from app.services.market_data_quality_service import ISSUES

        cursor = self.db[ISSUES].find(
            {"check_id": result["check_id"]}, {"_id": 0}
        ).sort("checked_at", -1).limit(5000)
        issues = await cursor.to_list(length=5000)

        created = 0
        repairs_created = 0
        repair_errors: List[str] = []
        for issue in issues:
            if not alert_on_warning and issue.get("severity") != "error":
                continue
            alert_id = await self._create_alert_from_issue(issue, result["check_id"], alert_owner)
            if not alert_id:
                continue
            created += 1
            if auto_repair and issue.get("issue_type") in AUTO_REPAIRABLE:
                try:
                    trade_date = str(issue.get("trade_date") or "")
                    if not trade_date:
                        # trading_day_gap 等问题没有单日日期，使用区间结束日定位修复窗口
                        trade_date = str(
                            end_date
                            or result.get("range", {}).get("end_date")
                            or now_tz().strftime("%Y-%m-%d")
                        )
                    task = await self.create_repair_task(
                alert_id=alert_id,
                symbol=str(issue.get("symbol") or ""),
                trade_date=trade_date,
                period=str(issue.get("period") or period),
                        preferred_sources=repair_sources,
                        triggered_by="auto",
                    )
                    if task:
                        repair = await self.execute_repair_task(str(task["task_id"]))
                        if repair.get("status") == "success":
                            repairs_created += 1
                        else:
                            repair_errors.append(str(repair.get("message") or repair.get("status")))
                except Exception as e:
                    logger.error(f"自动修正失败 {issue.get('symbol')}: {e}")
                    repair_errors.append(str(e))

        return {
            **result,
            "alerts_created": created,
            "repairs_succeeded": repairs_created,
            "repair_errors": repair_errors[:20],
        }

    async def record_consistency_alert(
        self,
        *,
        code: str,
        period: str,
        report: Dict[str, Any],
        alert_owner: str = "admin",
        auto_repair: bool = False,
    ) -> Optional[str]:
        """记录多源校准不一致告警。"""
        await self.initialize()
        if report.get("status") != "conflict" or not report.get("differences"):
            return None
        diff = report["differences"][0]
        severity = "error" if diff.get("field") in ("close", "open", "high", "low") else "warning"
        issue = {
            "issue_type": (
                "cross_source_price_mismatch"
                if diff.get("field") in ("close", "open", "high", "low")
                else "cross_source_volume_mismatch"
            ),
            "severity": severity,
            "symbol": str(code).zfill(6),
            "trade_date": str(diff.get("trade_date") or "")[:10],
            "period": period,
            "data_source": report.get("selected_source"),
            "message": (
                f"多源校准不一致：{report.get('selected_source')} vs "
                f"{'/'.join(report.get('sources', [])[1:])}，"
                f"{diff.get('field')} 差异 {diff.get('difference') or diff.get('relative_difference')}"
            ),
            "field": diff.get("field"),
            "consensus": report,
        }
        alert_id = await self._create_alert_from_issue(issue, "consensus", alert_owner)
        if alert_id and auto_repair:
            await self.create_repair_task(
                alert_id=alert_id,
                symbol=issue["symbol"],
                trade_date=issue["trade_date"],
                period=period,
                triggered_by="auto",
            )
        return alert_id

    async def _create_alert_from_issue(
        self, issue: Dict[str, Any], check_id: str, owner: str
    ) -> Optional[str]:
        """创建或合并重复告警，并推送通知。"""
        fingerprint_parts = [
            str(issue.get("symbol") or ""),
            str(issue.get("trade_date") or ""),
            str(issue.get("issue_type") or ""),
            str(issue.get("field") or ""),
            str(issue.get("data_source") or ""),
        ]
        fingerprint = "|".join(fingerprint_parts)
        now = now_tz()
        existing = await self.alerts.find_one(
            {"fingerprint": fingerprint, "status": {"$in": ["open", "repairing", "repair_failed"]}}
        )
        if existing:
            await self.alerts.update_one(
                {"_id": existing["_id"]},
                {"$set": {"last_seen_at": now, "occurrences": int(existing.get("occurrences", 1)) + 1},
                 "$setOnInsert": {"created_at": now}},
            )
            alert_id = str(existing["_id"])
            await self.alerts.update_one({"_id": existing["_id"]}, {"$set": {"check_id": check_id}})
            return alert_id

        doc = {
            "alert_id": uuid.uuid4().hex,
            "check_id": check_id,
            "fingerprint": fingerprint,
            "symbol": issue.get("symbol"),
            "trade_date": issue.get("trade_date"),
            "period": issue.get("period"),
            "issue_type": issue.get("issue_type"),
            "severity": issue.get("severity", "warning"),
            "message": issue.get("message"),
            "field": issue.get("field"),
            "data_source": issue.get("data_source"),
            "consensus": issue.get("consensus"),
            "status": "open",
            "occurrences": 1,
            "created_at": now,
            "updated_at": now,
            "last_seen_at": now,
            "resolved_at": None,
        }
        result = await self.alerts.insert_one(doc)
        alert_id = str(result.inserted_id)
        await self._notify(owner, doc)
        return alert_id

    async def _notify(self, owner: str, alert: Dict[str, Any]) -> None:
        try:
            from app.services.notifications_service import get_notifications_service

            severity = alert.get("severity")
            level = "error" if severity == "error" else "warning"
            await get_notifications_service().create_and_publish(
                NotificationCreate(
                    user_id=owner or "admin",
                    type="alert",
                    title=f"数据质量告警：{alert.get('symbol')} {alert.get('issue_type')}",
                    content=alert.get("message"),
                    source="market_data_monitor",
                    severity=level,
                    link="/settings/data-quality",
                    metadata={
                        "alert_id": str(alert.get("alert_id") or ""),
                        "symbol": alert.get("symbol"),
                        "trade_date": alert.get("trade_date"),
                        "issue_type": alert.get("issue_type"),
                    },
                )
            )
        except Exception as e:
            logger.warning(f"⚠️ 数据质量告警推送失败: {e}")

    # ------------------------------------------------------------------ #
    # 告警查询与状态流转
    # ------------------------------------------------------------------ #
    async def list_alerts(
        self,
        *,
        status: Optional[str] = None,
        severity: Optional[str] = None,
        symbol: Optional[str] = None,
        issue_type: Optional[str] = None,
        skip: int = 0,
        limit: int = 100,
    ) -> Dict[str, Any]:
        await self.initialize()
        query: Dict[str, Any] = {}
        if status:
            query["status"] = status
        if severity:
            query["severity"] = severity
        if symbol:
            query["symbol"] = str(symbol).zfill(6)
        if issue_type:
            query["issue_type"] = issue_type
        limit = max(1, min(int(limit), 500))
        cursor = self.alerts.find(query, {"_id": 0}).sort("created_at", -1).skip(max(0, skip)).limit(limit)
        items = await cursor.to_list(length=limit)
        total = await self.alerts.count_documents(query)
        return {"items": items, "total": total, "limit": limit, "skip": skip}

    async def update_alert_status(self, alert_id: str, status: str, note: Optional[str] = None) -> bool:
        await self.initialize()
        if status not in ("open", "acknowledged", "ignored", "repairing", "resolved", "repair_failed"):
            raise ValueError(f"不支持的告警状态: {status}")
        now = now_tz()
        update: Dict[str, Any] = {"status": status, "updated_at": now}
        if note is not None:
            update["note"] = note
        if status == "resolved":
            update["resolved_at"] = now
        result = await self.alerts.update_one({"alert_id": alert_id}, {"$set": update})
        if result.matched_count == 0:
            return False
        return True

    # ------------------------------------------------------------------ #
    # 修正任务
    # ------------------------------------------------------------------ #
    async def create_repair_task(
        self,
        *,
        alert_id: Optional[str] = None,
        symbol: str,
        trade_date: str,
        period: str = "daily",
        preferred_sources: Optional[List[str]] = None,
        triggered_by: str = "manual",
        note: Optional[str] = None,
    ) -> Optional[Dict[str, Any]]:
        """创建修正任务；无告警 ID 时手动补数也支持。"""
        await self.initialize()
        symbol = str(symbol).zfill(6)
        doc = {
            "task_id": uuid.uuid4().hex,
            "alert_id": alert_id,
            "symbol": symbol,
            "trade_date": str(trade_date)[:10],
            "period": period,
            "preferred_sources": preferred_sources or [],
            "triggered_by": triggered_by,
            "status": "pending",
            "note": note,
            "attempts": 0,
            "created_at": now_tz(),
            "updated_at": now_tz(),
            "result": None,
        }
        await self.repairs.insert_one(doc)
        if alert_id:
            await self.alerts.update_one(
                {"alert_id": alert_id},
                {"$set": {"status": "repairing", "updated_at": now_tz()}},
            )
        doc.pop("_id", None)
        return doc

    async def execute_repair_task(self, task_id: str) -> Dict[str, Any]:
        """从备用源重新拉取一段 K 线并覆盖目标记录。"""
        await self.initialize()
        task = await self.repairs.find_one({"task_id": task_id}, {"_id": 0})
        if not task:
            return {"status": "failed", "message": "修正任务不存在"}

        await self.repairs.update_one(
            {"task_id": task_id},
            {"$inc": {"attempts": 1}, "$set": {"status": "running", "updated_at": now_tz()}},
        )

        symbol = str(task["symbol"]).zfill(6)
        trade_date = str(task.get("trade_date") or "")[:10]
        period = str(task.get("period") or "daily")
        sources = task.get("preferred_sources") or None
        try:
            from app.services.data_sources.manager import DataSourceManager
            from datetime import datetime

            manager = DataSourceManager()
            fetch_period = {"daily": "day", "weekly": "week", "monthly": "month"}.get(period, period)
            days = 5 if fetch_period == "day" else 30
            end_dt = (
                datetime.strptime(trade_date, "%Y-%m-%d")
                if trade_date
                else now_tz().replace(tzinfo=None)
            )
            lookback_days = days * (7 if fetch_period == "week" else 31 if fetch_period == "month" else 1)
            start = (end_dt - timedelta(days=lookback_days)).strftime("%Y-%m-%d")
            end = end_dt.strftime("%Y-%m-%d")

            items, source, report = await manager.get_kline_with_consensus(
                code=symbol,
                period=fetch_period,
                limit=max(days * 2, 30),
                adj="hfq",
                sources=sources,
                cross_check=True,
            )
            if not items:
                raise RuntimeError("所有备用数据源均未返回数据")

            normalized_items = []
            for item in items:
                item = dict(item)
                raw = str(item.get("time") or item.get("date") or "")
                digits = "".join(ch for ch in raw if ch.isdigit())
                if len(digits) == 8:
                    item["date"] = f"{digits[:4]}-{digits[4:6]}-{digits[6:]}"
                elif len(raw) >= 10:
                    item["date"] = raw[:10]
                else:
                    continue
                if not (start <= item["date"] <= end):
                    continue
                if source == "tushare":
                    # Tushare 原始单位为千元/手，与 HistoricalDataService 的标准化保持一致
                    if item.get("amount") is not None:
                        item["amount"] = float(item["amount"]) * 1000
                    if item.get("volume") is not None:
                        item["volume"] = float(item["volume"]) * 100
                normalized_items.append(item)
            items = normalized_items
            if not items:
                raise RuntimeError("备用数据源在目标日期区间内未返回数据")

            from app.services.historical_data_service import get_historical_data_service

            import pandas as pd
            df = pd.DataFrame(items)
            if "time" in df.columns:
                df = df.rename(columns={"time": "date"})
            saved = await get_historical_data_service().save_historical_data(
                symbol=symbol, data=df, data_source=f"repair:{source}", period=period
            )
            if saved <= 0:
                raise RuntimeError("修正数据写入失败")

            # 将修正覆盖写入主源记录（保持应用查询行为不变）
            db = get_mongo_db()
            target_date = trade_date or (
                str(items[-1].get("date") or items[-1].get("time") or "")[:10]
            )
            target = next(
                (i for i in items if str(i.get("date") or i.get("time") or "")[:10] == target_date),
                items[-1],
            )
            target_date = target["date"] if "date" in target else target_date
            original = await db.stock_daily_quotes.find_one(
                {"symbol": symbol, "trade_date": target_date, "period": period}, {"_id": 0}
            )
            fields = {}
            if original:
                for key in ("open", "high", "low", "close", "volume", "amount", "pre_close"):
                    if target.get(key) is not None:
                        fields[key] = target[key]
                if fields:
                    fields["updated_at"] = now_tz()
                    fields["repair_source"] = f"repair:{source}"
                    await db.stock_daily_quotes.update_many(
                        {"symbol": symbol, "trade_date": target_date, "period": period},
                        {"$set": fields},
                    )

            result = {
                "status": "success",
                "source": source,
                "report": report,
                "saved": saved,
                "target_date": target_date,
                "repaired_fields": list(fields) if original else [],
                "completed_at": now_tz().isoformat(),
            }
            await self.repairs.update_one(
                {"task_id": task_id}, {"$set": {"status": "success", "result": result, "updated_at": now_tz()}}
            )
            if task.get("alert_id"):
                await self.alerts.update_one(
                    {"alert_id": task["alert_id"]},
                    {"$set": {"status": "resolved", "resolved_at": now_tz(), "updated_at": now_tz()}},
                )
            return result
        except Exception as e:
            error = str(e)
            logger.error(f"修正任务失败 {task_id}: {e}")
            result = {"status": "failed", "message": error, "completed_at": now_tz().isoformat()}
            await self.repairs.update_one(
                {"task_id": task_id},
                {"$set": {"status": "failed", "result": result, "updated_at": now_tz()}},
            )
            if task.get("alert_id"):
                await self.alerts.update_one(
                    {"alert_id": task["alert_id"]},
                    {"$set": {"status": "repair_failed", "updated_at": now_tz()}},
                )
            return result

    async def list_repair_tasks(
        self, status: Optional[str] = None, skip: int = 0, limit: int = 100
    ) -> Dict[str, Any]:
        await self.initialize()
        query: Dict[str, Any] = {}
        if status:
            query["status"] = status
        limit = max(1, min(int(limit), 500))
        cursor = self.repairs.find(query, {"_id": 0}).sort("created_at", -1).skip(max(0, skip)).limit(limit)
        items = await cursor.to_list(length=limit)
        total = await self.repairs.count_documents(query)
        return {"items": items, "total": total, "limit": limit, "skip": skip}

    async def get_stats(self) -> Dict[str, Any]:
        await self.initialize()
        by_status: Dict[str, int] = {}
        async for doc in self.alerts.aggregate([
            {"$group": {"_id": "$status", "count": {"$sum": 1}}}
        ]):
            by_status[str(doc["_id"])] = int(doc["count"])
        by_type: Dict[str, int] = {}
        async for doc in self.alerts.aggregate([
            {"$group": {"_id": "$issue_type", "count": {"$sum": 1}}}
        ]):
            by_type[str(doc["_id"])] = int(doc["count"])
        repair_by_status: Dict[str, int] = {}
        async for doc in self.repairs.aggregate([
            {"$group": {"_id": "$status", "count": {"$sum": 1}}}
        ]):
            repair_by_status[str(doc["_id"])] = int(doc["count"])
        return {
            "alerts_by_status": by_status,
            "alerts_by_type": by_type,
            "repairs_by_status": repair_by_status,
        }


_monitor_service: Optional[MarketDataMonitorService] = None


async def get_market_data_monitor_service() -> MarketDataMonitorService:
    global _monitor_service
    if _monitor_service is None:
        _monitor_service = MarketDataMonitorService()
        await _monitor_service.initialize()
    return _monitor_service
