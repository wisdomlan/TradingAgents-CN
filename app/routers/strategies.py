"""
策略引擎 API

端点：
- GET    /api/strategies                    策略列表（支持 mode/enabled/关键词过滤）
- POST   /api/strategies                    新建策略
- GET    /api/strategies/{id}               策略详情
- PUT    /api/strategies/{id}               修改策略
- DELETE /api/strategies/{id}               删除策略（连同运行记录）
- POST   /api/strategies/{id}/toggle        启停策略
- POST   /api/strategies/{id}/backtest      用策略配置执行回测
- POST   /api/strategies/{id}/signals       生成当日信号
- GET    /api/strategies/{id}/runs          运行历史

所有端点统一返回 {success, data, message, timestamp}。
"""
from __future__ import annotations

import logging
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field

from app.core.response import ok
from app.routers.auth_db import get_current_user
from app.services.strategy_engine.service import get_strategy_engine_service

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/strategies", tags=["策略引擎"])


class StrategyCreateRequest(BaseModel):
    name: str = Field(..., min_length=1, max_length=64, description="策略名称")
    strategy_type: str = Field(..., description="策略类型：ma_cross/momentum/rsi_reversal/buy_hold")
    symbols: List[str] = Field(..., min_items=1, description="标的代码列表")
    params: Dict[str, Any] = Field(default_factory=dict, description="策略参数")
    risk: Dict[str, Any] = Field(default_factory=dict, description="风控参数")
    mode: str = Field("backtest", description="执行模式：backtest/paper/live")
    market: str = Field("CN", description="市场")
    adjust: str = Field("hfq", description="复权方式")
    period: str = Field("daily", description="行情周期")
    capital: float = Field(1_000_000.0, gt=0, description="分配资金")
    position_pct: float = Field(0.2, gt=0, le=1, description="单标仓位")
    max_positions: int = Field(5, ge=1, le=50, description="最大持仓数")
    enabled: bool = Field(True, description="是否启用")
    tags: List[str] = Field(default_factory=list)
    note: str = Field("", description="备注")


class StrategyUpdateRequest(BaseModel):
    name: Optional[str] = Field(None, min_length=1, max_length=64)
    strategy_type: Optional[str] = None
    symbols: Optional[List[str]] = None
    params: Optional[Dict[str, Any]] = None
    risk: Optional[Dict[str, Any]] = None
    mode: Optional[str] = None
    market: Optional[str] = None
    adjust: Optional[str] = None
    period: Optional[str] = None
    capital: Optional[float] = None
    position_pct: Optional[float] = None
    max_positions: Optional[int] = None
    enabled: Optional[bool] = None
    tags: Optional[List[str]] = None
    note: Optional[str] = None


class StrategyToggleRequest(BaseModel):
    enabled: bool = Field(..., description="true 启用 / false 停用")


class StrategyBacktestRequest(BaseModel):
    start_date: str = Field(..., description="开始日期 YYYY-MM-DD")
    end_date: str = Field(..., description="结束日期 YYYY-MM-DD")
    initial_cash: Optional[float] = Field(None, gt=0, description="覆盖策略资金")
    adjust: Optional[str] = Field(None, description="覆盖复权方式")
    slippage_bps: float = Field(0.0, ge=0, le=500, description="滑点（万分之）")
    params: Optional[Dict[str, Any]] = Field(None, description="覆盖策略参数")
    risk: Optional[Dict[str, Any]] = Field(None, description="覆盖风控参数")


@router.get("", summary="策略列表")
async def list_strategies(
    mode: Optional[str] = Query(None, description="backtest/paper/live"),
    enabled: Optional[bool] = Query(None),
    keyword: Optional[str] = Query(None, description="名称关键词"),
    limit: int = Query(50, ge=1, le=200),
    offset: int = Query(0, ge=0),
    current_user: dict = Depends(get_current_user),
):
    service = await get_strategy_engine_service()
    return ok(await service.list(current_user["id"], mode, enabled, keyword, limit, offset))


@router.post("", summary="新建策略")
async def create_strategy(
    payload: StrategyCreateRequest,
    current_user: dict = Depends(get_current_user),
):
    service = await get_strategy_engine_service()
    try:
        doc = await service.create(payload.model_dump(), current_user["id"])
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    logger.info(f"用户 {current_user['username']} 新建策略 {doc['strategy_id']} {doc['name']}")
    return ok(doc)


@router.get("/{strategy_id}", summary="策略详情")
async def get_strategy(strategy_id: str, current_user: dict = Depends(get_current_user)):
    service = await get_strategy_engine_service()
    doc = await service.get(strategy_id, current_user["id"])
    if not doc:
        raise HTTPException(status_code=404, detail="策略不存在")
    return ok(doc)


@router.put("/{strategy_id}", summary="修改策略")
async def update_strategy(
    strategy_id: str,
    payload: StrategyUpdateRequest,
    current_user: dict = Depends(get_current_user),
):
    service = await get_strategy_engine_service()
    try:
        doc = await service.update(strategy_id, current_user["id"], payload.model_dump(exclude_none=True))
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    if not doc:
        raise HTTPException(status_code=404, detail="策略不存在")
    return ok(doc)


@router.delete("/{strategy_id}", summary="删除策略")
async def delete_strategy(strategy_id: str, current_user: dict = Depends(get_current_user)):
    service = await get_strategy_engine_service()
    deleted = await service.delete(strategy_id, current_user["id"])
    if not deleted:
        raise HTTPException(status_code=404, detail="策略不存在")
    return ok({"deleted": deleted})


@router.post("/{strategy_id}/toggle", summary="启停策略")
async def toggle_strategy(
    strategy_id: str,
    payload: StrategyToggleRequest,
    current_user: dict = Depends(get_current_user),
):
    service = await get_strategy_engine_service()
    doc = await service.toggle(strategy_id, current_user["id"], payload.enabled)
    if not doc:
        raise HTTPException(status_code=404, detail="策略不存在")
    return ok(doc)


@router.post("/{strategy_id}/backtest", summary="用策略配置执行回测")
async def run_strategy_backtest(
    strategy_id: str,
    payload: StrategyBacktestRequest,
    current_user: dict = Depends(get_current_user),
):
    service = await get_strategy_engine_service()
    overrides = payload.model_dump(exclude_none=True)
    start = overrides.pop("start_date")
    end = overrides.pop("end_date")
    try:
        result = await service.run_backtest(strategy_id, current_user["id"], start, end, overrides)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except Exception as e:
        logger.exception("策略回测失败")
        raise HTTPException(status_code=500, detail=f"策略回测失败: {e}")
    return ok(result)


@router.post("/{strategy_id}/signals", summary="生成当日信号")
async def generate_signals(
    strategy_id: str,
    lookback_days: int = Query(240, ge=30, le=2000, description="回看自然日数"),
    current_user: dict = Depends(get_current_user),
):
    service = await get_strategy_engine_service()
    try:
        result = await service.generate_signals(strategy_id, current_user["id"], lookback_days)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except Exception as e:
        logger.exception("信号生成失败")
        raise HTTPException(status_code=500, detail=f"信号生成失败: {e}")
    return ok(result)


@router.get("/{strategy_id}/runs", summary="策略运行历史")
async def list_strategy_runs(
    strategy_id: str,
    limit: int = Query(20, ge=1, le=100),
    current_user: dict = Depends(get_current_user),
):
    service = await get_strategy_engine_service()
    strategy = await service.get(strategy_id, current_user["id"])
    if not strategy:
        raise HTTPException(status_code=404, detail="策略不存在")
    return ok({"items": await service.list_runs(strategy_id, current_user["id"], limit)})
