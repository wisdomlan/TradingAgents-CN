"""
风控与监控报表 API

端点：
- GET  /api/risk/rules                 风控规则
- PUT  /api/risk/rules                 修改规则
- POST /api/risk/check-order           下单前检查
- POST /api/risk/check-account         账户级检查
- GET  /api/risk/checks                检查记录
- GET  /api/risk/stats                 风控统计

- GET  /api/monitoring/dashboard       报表汇总（概览/曲线/绩效/分布/风控）
- GET  /api/monitoring/overview        账户概览
- GET  /api/monitoring/equity-curve    净值曲线
- GET  /api/monitoring/performance     绩效与归因
- GET  /api/monitoring/allocation      资产分布

所有端点统一返回 {success, data, message, timestamp}。
"""
from __future__ import annotations

import logging
from typing import Any, Dict, Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field

from app.core.response import ok
from app.routers.auth_db import get_current_user
from app.services.monitoring_service import get_monitoring_service
from app.services.risk_engine_service import get_risk_engine_service

logger = logging.getLogger(__name__)

risk_router = APIRouter(prefix="/api/risk", tags=["风控"])
monitor_router = APIRouter(prefix="/api/monitoring", tags=["监控报表"])


# ==================== 请求模型 ====================

class RiskRulesUpdateRequest(BaseModel):
    max_order_amount: Optional[float] = Field(None, gt=0)
    max_position_pct: Optional[float] = Field(None, gt=0, le=1)
    max_positions: Optional[int] = Field(None, ge=1)
    max_daily_orders: Optional[int] = Field(None, ge=1)
    max_daily_amount: Optional[float] = Field(None, gt=0)
    daily_loss_limit: Optional[float] = Field(None, gt=0, le=1)
    max_drawdown_stop: Optional[float] = Field(None, gt=0, le=1)
    stop_loss_pct: Optional[float] = Field(None, gt=0, le=1)
    take_profit_pct: Optional[float] = Field(None, gt=0, le=1)
    blacklist: Optional[list[str]] = None
    enabled: Optional[bool] = None


class OrderCheckRequest(BaseModel):
    symbol: str = Field(..., description="股票代码")
    side: str = Field(..., description="buy/sell")
    quantity: int = Field(..., gt=0)
    price: float = Field(..., gt=0)
    equity: Optional[float] = Field(None, gt=0, description="账户净值")
    position_value: float = Field(0.0, ge=0, description="该标的现有市值")
    position_count: int = Field(0, ge=0, description="当前持仓数")
    daily_orders: int = Field(0, ge=0, description="当日已成交笔数")
    daily_amount: float = Field(0.0, ge=0, description="当日已成交金额")


class AccountCheckRequest(BaseModel):
    equity: float = Field(..., gt=0)
    peak_equity: float = Field(..., gt=0)
    prev_equity: Optional[float] = Field(None, gt=0)


# ==================== 风控 ====================

@risk_router.get("/rules", summary="获取风控规则")
async def get_risk_rules(current_user: dict = Depends(get_current_user)):
    service = await get_risk_engine_service()
    return ok(await service.get_rules(current_user["id"]))


@risk_router.put("/rules", summary="修改风控规则")
async def update_risk_rules(
    payload: RiskRulesUpdateRequest,
    current_user: dict = Depends(get_current_user),
):
    service = await get_risk_engine_service()
    try:
        rules = await service.update_rules(current_user["id"], payload.model_dump(exclude_unset=True))
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    logger.info(f"用户 {current_user['username']} 更新风控规则")
    return ok(rules)


@risk_router.post("/check-order", summary="下单前风控检查")
async def check_order(payload: OrderCheckRequest, current_user: dict = Depends(get_current_user)):
    if payload.side not in ("buy", "sell"):
        raise HTTPException(status_code=400, detail="side 必须是 buy 或 sell")
    service = await get_risk_engine_service()
    result = await service.check_order(
        user_id=current_user["id"],
        symbol=payload.symbol,
        side=payload.side,
        quantity=payload.quantity,
        price=payload.price,
        equity=payload.equity,
        position_value=payload.position_value,
        position_count=payload.position_count,
        daily_orders=payload.daily_orders,
        daily_amount=payload.daily_amount,
    )
    return ok(result)


@risk_router.post("/check-account", summary="账户级风控检查")
async def check_account(payload: AccountCheckRequest, current_user: dict = Depends(get_current_user)):
    service = await get_risk_engine_service()
    monitoring = await get_monitoring_service()
    overview = await monitoring.get_overview(current_user["id"])

    positions = [
        {
            "symbol": p["symbol"],
            "quantity": p["quantity"],
            "avg_cost": p["avg_cost"],
            "last_price": p["last_price"],
            "market_value": p["market_value"],
        }
        for p in overview["positions"]
    ]

    result = await service.check_account(
        user_id=current_user["id"],
        equity=payload.equity,
        peak_equity=payload.peak_equity,
        prev_equity=payload.prev_equity,
        positions=positions,
    )
    return ok(result)


@risk_router.get("/checks", summary="风控检查记录")
async def list_checks(
    passed: Optional[bool] = Query(None),
    check_type: Optional[str] = Query(None, description="order/account"),
    symbol: Optional[str] = Query(None),
    limit: int = Query(50, ge=1, le=200),
    offset: int = Query(0, ge=0),
    current_user: dict = Depends(get_current_user),
):
    service = await get_risk_engine_service()
    return ok(await service.list_checks(current_user["id"], passed, check_type, symbol, limit, offset))


@risk_router.get("/stats", summary="风控统计")
async def risk_stats(
    days: int = Query(30, ge=1, le=365),
    current_user: dict = Depends(get_current_user),
):
    service = await get_risk_engine_service()
    return ok(await service.get_stats(current_user["id"], days))


# ==================== 监控报表 ====================

@monitor_router.get("/dashboard", summary="报表汇总")
async def dashboard(
    days: int = Query(90, ge=1, le=365),
    initial_cash: float = Query(1_000_000.0, gt=0),
    current_user: dict = Depends(get_current_user),
):
    service = await get_monitoring_service()
    return ok(await service.get_dashboard(current_user["id"], days, initial_cash))


@monitor_router.get("/overview", summary="账户概览")
async def overview(current_user: dict = Depends(get_current_user)):
    service = await get_monitoring_service()
    return ok(await service.get_overview(current_user["id"]))


@monitor_router.get("/equity-curve", summary="净值曲线")
async def equity_curve(
    start_date: Optional[str] = Query(None),
    end_date: Optional[str] = Query(None),
    initial_cash: float = Query(1_000_000.0, gt=0),
    current_user: dict = Depends(get_current_user),
):
    service = await get_monitoring_service()
    return ok(await service.get_equity_curve(current_user["id"], start_date, end_date, initial_cash))


@monitor_router.get("/performance", summary="绩效与归因")
async def performance(
    days: int = Query(90, ge=1, le=365),
    current_user: dict = Depends(get_current_user),
):
    service = await get_monitoring_service()
    return ok(await service.get_performance(current_user["id"], days))


@monitor_router.get("/allocation", summary="资产分布")
async def allocation(current_user: dict = Depends(get_current_user)):
    service = await get_monitoring_service()
    return ok(await service.get_allocation(current_user["id"]))
