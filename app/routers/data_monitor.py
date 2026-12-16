#!/usr/bin/env python3
"""行情数据监控、告警与修正 API"""
from __future__ import annotations

import logging
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field

from app.core.response import ok
from app.routers.auth_db import get_current_user
from app.services.market_data_monitor_service import get_market_data_monitor_service

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/data-monitor", tags=["数据监控与告警"])


class RunCheckRequest(BaseModel):
    symbols: Optional[List[str]] = None
    start_date: Optional[str] = None
    end_date: Optional[str] = None
    period: str = "daily"
    data_source: Optional[str] = None
    limit: int = Field(20000, ge=1, le=200000)
    check_gaps: bool = True
    auto_repair: bool = True
    repair_sources: Optional[List[str]] = None
    alert_on_warning: bool = False
    alert_owner: str = "admin"


class AlertStatusRequest(BaseModel):
    status: str
    note: Optional[str] = None


class RepairRequest(BaseModel):
    symbol: str
    trade_date: str
    period: str = "daily"
    preferred_sources: Optional[List[str]] = None
    alert_id: Optional[str] = None
    note: Optional[str] = None
    execute: bool = True


class ConsensusRequest(BaseModel):
    code: str
    period: str = "day"
    limit: int = Field(120, ge=1, le=2000)
    adj: Optional[str] = None
    sources: Optional[List[str]] = None
    absolute_tolerance: float = 1e-4
    relative_tolerance: float = 2e-4
    min_sources: int = Field(2, ge=2, le=5)
    alert: bool = True
    auto_repair: bool = False


def _require_admin(user: dict) -> None:
    if not user.get("is_admin"):
        raise HTTPException(status_code=403, detail="需要管理员权限")


@router.post("/check")
async def run_check(payload: RunCheckRequest, current_user: dict = Depends(get_current_user)):
    """执行质量检查、生成告警，并按配置自动修正。"""
    _require_admin(current_user)
    try:
        service = await get_market_data_monitor_service()
        result = await service.run_check(
            symbols=payload.symbols,
            start_date=payload.start_date,
            end_date=payload.end_date,
            period=payload.period,
            data_source=payload.data_source,
            limit=payload.limit,
            check_gaps=payload.check_gaps,
            auto_repair=payload.auto_repair,
            repair_sources=payload.repair_sources,
            alert_on_warning=payload.alert_on_warning,
            alert_owner=payload.alert_owner,
        )
        return ok(data=result, message=(
            f"检查完成：{result['total_issues']} 个问题，"
            f"{result['alerts_created']} 条告警，"
            f"{result['repairs_succeeded']} 项自动修正成功"
        ))
    except Exception as e:
        logger.error(f"数据监控检查失败: {e}")
        raise HTTPException(status_code=500, detail=f"数据监控检查失败: {e}")


@router.get("/alerts")
async def list_alerts(
    status: Optional[str] = Query(None),
    severity: Optional[str] = Query(None),
    symbol: Optional[str] = Query(None),
    issue_type: Optional[str] = Query(None),
    skip: int = Query(0, ge=0),
    limit: int = Query(100, ge=1, le=500),
    current_user: dict = Depends(get_current_user),
):
    service = await get_market_data_monitor_service()
    return ok(data=await service.list_alerts(
        status=status, severity=severity, symbol=symbol,
        issue_type=issue_type, skip=skip, limit=limit
    ))


@router.post("/alerts/{alert_id}/status")
async def update_alert_status(
    alert_id: str, payload: AlertStatusRequest, current_user: dict = Depends(get_current_user)
):
    _require_admin(current_user)
    service = await get_market_data_monitor_service()
    updated = await service.update_alert_status(alert_id, payload.status, payload.note)
    if not updated:
        raise HTTPException(status_code=404, detail="告警不存在或状态未变化")
    return ok(data={"alert_id": alert_id, "status": payload.status}, message="告警状态已更新")


@router.get("/repairs")
async def list_repairs(
    status: Optional[str] = Query(None),
    skip: int = Query(0, ge=0),
    limit: int = Query(100, ge=1, le=500),
    current_user: dict = Depends(get_current_user),
):
    service = await get_market_data_monitor_service()
    return ok(data=await service.list_repair_tasks(status=status, skip=skip, limit=limit))


@router.post("/repairs")
async def create_repair(payload: RepairRequest, current_user: dict = Depends(get_current_user)):
    """手动创建修正任务，可立即执行。"""
    _require_admin(current_user)
    service = await get_market_data_monitor_service()
    task = await service.create_repair_task(
        alert_id=payload.alert_id,
        symbol=payload.symbol,
        trade_date=payload.trade_date,
        period=payload.period,
        preferred_sources=payload.preferred_sources,
        triggered_by="manual",
        note=payload.note,
    )
    if not task:
        raise HTTPException(status_code=500, detail="创建修正任务失败")
    result = None
    if payload.execute:
        result = await service.execute_repair_task(str(task["task_id"]))
    return ok(data={"task": task, "result": result}, message="修正任务已创建")


@router.post("/repairs/{task_id}/execute")
async def execute_repair(
    task_id: str, current_user: dict = Depends(get_current_user)
):
    """手动触发/重试修正任务。"""
    _require_admin(current_user)
    service = await get_market_data_monitor_service()
    result = await service.execute_repair_task(task_id)
    if result.get("status") != "success":
        raise HTTPException(status_code=500, detail=result.get("message") or "修正失败")
    return ok(data=result, message="修正完成")


@router.get("/stats")
async def stats(current_user: dict = Depends(get_current_user)):
    service = await get_market_data_monitor_service()
    return ok(data=await service.get_stats())


@router.post("/consensus")
async def consensus_check(payload: ConsensusRequest, current_user: dict = Depends(get_current_user)):
    """对单只股票执行多源校准，可选择生成告警并自动修正。"""
    _require_admin(current_user)
    from app.services.data_sources.manager import DataSourceManager

    try:
        manager = DataSourceManager()
        items, source, report = await manager.get_kline_with_consensus(
            code=payload.code,
            period=payload.period,
            limit=payload.limit,
            adj=payload.adj,
            sources=payload.sources,
            absolute_tolerance=payload.absolute_tolerance,
            relative_tolerance=payload.relative_tolerance,
            min_sources=payload.min_sources,
        )
        alert_id = None
        if payload.alert:
            service = await get_market_data_monitor_service()
            alert_id = await service.record_consistency_alert(
                code=payload.code,
                period=payload.period,
                report=report,
                alert_owner=current_user.get("username") or "admin",
                auto_repair=payload.auto_repair,
            )
        return ok(data={
            "selected_source": source,
            "bars": items,
            "consensus": report,
            "alert_id": alert_id,
        })
    except Exception as e:
        logger.error(f"多源校准失败 {payload.code}: {e}")
        raise HTTPException(status_code=500, detail=f"多源校准失败: {e}")
