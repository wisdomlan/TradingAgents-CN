"""
量化回测 API

端点：
- GET  /api/backtest/strategies        内置策略与参数描述
- POST /api/backtest/run               执行回测（可同步返回完整结果）
- GET  /api/backtest/runs              我的回测记录
- GET  /api/backtest/runs/{run_id}     回测详情（净值曲线 / 成交 / 持仓）
- DELETE /api/backtest/runs/{run_id}   删除记录
- GET  /api/backtest/runs/{run_id}/trades.csv  导出成交明细

所有端点统一返回 {success, data, message, timestamp}。
"""
from __future__ import annotations

import csv
import io
import logging
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

from app.core.response import ok
from app.routers.auth_db import get_current_user
from app.services.backtest.service import get_backtest_service
from app.services.backtest.types import BacktestConfig

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/backtest", tags=["量化回测"])


class BacktestRunRequest(BaseModel):
    """回测请求"""

    symbols: List[str] = Field(..., min_items=1, description="股票代码列表")
    start_date: str = Field(..., description="开始日期 YYYY-MM-DD")
    end_date: str = Field(..., description="结束日期 YYYY-MM-DD")
    initial_cash: float = Field(1_000_000.0, gt=0, description="初始资金")
    strategy: str = Field("ma_cross", description="策略名，见 /strategies")
    strategy_params: Dict[str, Any] = Field(default_factory=dict, description="策略参数")

    market: str = Field("CN", description="市场 (CN/HK/US)")
    adjust: str = Field("hfq", description="复权方式 (hfq/qfq/none)")
    data_source: Optional[str] = Field(None, description="数据源筛选")
    period: str = Field("daily", description="行情周期")

    position_pct: float = Field(0.2, gt=0, le=1, description="单标的目标仓位占净值比例")
    max_positions: int = Field(5, ge=1, le=50, description="最大持仓数")
    slippage_bps: float = Field(0.0, ge=0, le=500, description="滑点（万分之）")

    # 风控
    max_position_pct: Optional[float] = Field(None, ge=0, le=1, description="单票最大仓位占比")
    stop_loss_pct: Optional[float] = Field(None, ge=0, le=1, description="个股止损")
    take_profit_pct: Optional[float] = Field(None, ge=0, le=5, description="个股止盈")
    max_drawdown_stop: Optional[float] = Field(None, ge=0, le=1, description="组合最大回撤止损")
    daily_loss_limit: Optional[float] = Field(None, ge=0, le=1, description="单日亏损上限")
    enforce_t_plus_1: bool = Field(True, description="是否执行 T+1")
    reject_limit_up_buy: bool = Field(True, description="涨停是否拒绝买入")

    save: bool = Field(True, description="是否保存回测结果")


@router.get("/strategies", summary="内置策略列表")
async def list_strategies(current_user: dict = Depends(get_current_user)):
    service = await get_backtest_service()
    return ok({"items": service.strategies()})


@router.post("/run", summary="执行回测")
async def run_backtest(
    payload: BacktestRunRequest,
    current_user: dict = Depends(get_current_user),
):
    """同步执行一次回测并返回净值曲线、成交明细与绩效指标。"""
    risk = {
        "max_position_pct": payload.max_position_pct,
        "stop_loss_pct": payload.stop_loss_pct,
        "take_profit_pct": payload.take_profit_pct,
        "max_drawdown_stop": payload.max_drawdown_stop,
        "daily_loss_limit": payload.daily_loss_limit,
        "enforce_t_plus_1": payload.enforce_t_plus_1,
        "reject_limit_up_buy": payload.reject_limit_up_buy,
    }

    config = BacktestConfig(
        symbols=[s.strip() for s in payload.symbols if s and s.strip()],
        start_date=payload.start_date,
        end_date=payload.end_date,
        initial_cash=payload.initial_cash,
        strategy=payload.strategy,
        strategy_params=payload.strategy_params or {},
        market=payload.market,
        adjust=payload.adjust,
        data_source=payload.data_source,
        period=payload.period,
        position_pct=payload.position_pct,
        max_positions=payload.max_positions,
        slippage_bps=payload.slippage_bps,
        risk=risk,
    )

    try:
        service = await get_backtest_service()
        result = await service.run_backtest(config, user_id=current_user["id"], save=payload.save)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except Exception as e:
        logger.exception("回测执行失败")
        raise HTTPException(status_code=500, detail=f"回测执行失败: {e}")

    logger.info(f"用户 {current_user['username']} 执行回测 {payload.strategy} {payload.symbols}")
    return ok(result)


@router.get("/runs", summary="我的回测记录")
async def list_runs(
    limit: int = Query(20, ge=1, le=100),
    offset: int = Query(0, ge=0),
    current_user: dict = Depends(get_current_user),
):
    service = await get_backtest_service()
    return ok(await service.list_runs(current_user["id"], limit=limit, offset=offset))


@router.get("/runs/{run_id}", summary="回测详情")
async def get_run(run_id: str, current_user: dict = Depends(get_current_user)):
    service = await get_backtest_service()
    doc = await service.get_run(run_id, current_user["id"])
    if not doc:
        raise HTTPException(status_code=404, detail="回测记录不存在")
    return ok(doc)


@router.delete("/runs/{run_id}", summary="删除回测记录")
async def delete_run(run_id: str, current_user: dict = Depends(get_current_user)):
    service = await get_backtest_service()
    deleted = await service.delete_run(run_id, current_user["id"])
    if not deleted:
        raise HTTPException(status_code=404, detail="回测记录不存在")
    return ok({"deleted": deleted})


@router.get("/runs/{run_id}/trades.csv", summary="导出成交明细 CSV")
async def export_trades(run_id: str, current_user: dict = Depends(get_current_user)):
    service = await get_backtest_service()
    doc = await service.get_run(run_id, current_user["id"])
    if not doc:
        raise HTTPException(status_code=404, detail="回测记录不存在")

    buffer = io.StringIO()
    writer = csv.writer(buffer)
    writer.writerow(["日期", "代码", "方向", "数量", "价格", "金额", "手续费", "盈亏", "原因"])
    for t in doc.get("trades") or []:
        writer.writerow([
            t.get("date"), t.get("symbol"), t.get("side"), t.get("quantity"),
            t.get("price"), t.get("amount"), t.get("commission"), t.get("pnl"),
            t.get("reason"),
        ])
    buffer.seek(0)
    # BOM 便于 Excel 正确识别中文
    content = "\ufeff" + buffer.getvalue()
    return StreamingResponse(
        iter([content.encode("utf-8")]),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{run_id}_trades.csv"'},
    )
