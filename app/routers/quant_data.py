"""
量化数据基座 API

提供三块能力：
- 交易日历：同步 / 查询 / 交易日偏移
- 复权因子：同步 / 查询 / 复权行情
- PIT 数据版本：登记版本 / as-of 查询 / 未来函数校验

所有端点统一返回 {success, data, message, timestamp}。
"""
import logging
from datetime import datetime
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field

from app.core.response import ok
from app.routers.auth_db import get_current_user
from app.services.adjustment_factor_service import get_adjustment_factor_service
from app.services.market_data_quality_service import get_market_data_quality_service
from app.services.market_reference_service import get_market_reference_service
from app.services.minute_bar_sync_service import get_minute_bar_sync_service
from app.services.pit_service import get_pit_service
from app.services.trading_calendar_service import get_trading_calendar_service

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/quant-data", tags=["量化数据基座"])


# ==================== 请求模型 ====================

class CalendarSyncRequest(BaseModel):
    """交易日历同步请求"""
    start_date: Optional[str] = Field(None, description="开始日期 (YYYY-MM-DD)")
    end_date: Optional[str] = Field(None, description="结束日期 (YYYY-MM-DD)")
    source: str = Field("auto", description="数据源 (auto/tushare/akshare)")


class FactorSyncRequest(BaseModel):
    """复权因子同步请求"""
    start_date: str = Field(..., description="开始日期 (YYYY-MM-DD)")
    end_date: str = Field(..., description="结束日期 (YYYY-MM-DD)")
    symbols: Optional[List[str]] = Field(None, description="股票代码列表，为空则按交易日全市场同步")


class DividendSyncRequest(BaseModel):
    """分红事件同步请求"""
    symbols: Optional[List[str]] = Field(None, description="股票代码列表，为空则取基础信息里的股票")
    limit_symbols: int = Field(500, ge=1, le=5000, description="未指定 symbols 时最多同步多少只股票")


class AdjustBarsRequest(BaseModel):
    """行情复权请求"""
    symbol: str = Field(..., description="股票代码")
    mode: str = Field("hfq", description="复权方式 (qfq/hfq/none)")
    base_date: Optional[str] = Field(None, description="复权基准日")
    start_date: Optional[str] = Field(None, description="行情开始日期")
    end_date: Optional[str] = Field(None, description="行情结束日期")
    period: str = Field("daily", description="行情周期 (daily/weekly/monthly)")
    data_source: Optional[str] = Field(None, description="数据源筛选")


class VersionRegisterRequest(BaseModel):
    """数据版本登记请求"""
    dataset: str = Field(..., description="数据集/集合名，如 stock_financial_data")
    as_of: Optional[datetime] = Field(None, description="该版本可见时间点，默认当前时间")
    note: str = Field("", description="备注")
    metadata: Optional[Dict[str, Any]] = Field(None, description="附加元信息")


class LookaheadCheckRequest(BaseModel):
    """未来函数校验请求"""
    dataset: str = Field(..., description="数据集名")
    as_of: datetime = Field(..., description="校验基准时间")
    records: List[Dict[str, Any]] = Field(..., description="待校验记录")
    date_field: Optional[str] = Field(None, description="日期字段，默认按数据集注册表推断")


class QualityCheckRequest(BaseModel):
    """行情质量校验请求"""
    symbols: Optional[List[str]] = Field(None, description="股票代码列表，为空则全部")
    start_date: Optional[str] = Field(None, description="开始日期 (YYYY-MM-DD)")
    end_date: Optional[str] = Field(None, description="结束日期 (YYYY-MM-DD)")
    period: str = Field("daily", description="周期 (daily/weekly/monthly)")
    data_source: Optional[str] = Field(None, description="数据源筛选")
    issue_types: Optional[List[str]] = Field(
        None,
        description="只保留指定问题类型 (missing_value/ohlc_logic/non_positive/negative_volume/"
                    "duplicate/future_date/trading_day_gap/price_limit/zero_amount)",
    )
    limit: int = Field(20000, ge=1, le=200000, description="最多扫描多少条行情")
    persist: bool = Field(True, description="是否把问题写入数据库")
    check_gaps: bool = Field(True, description="是否基于交易日历检查缺口")


class IndexMembersSyncRequest(BaseModel):
    """指数成分同步请求"""
    index_codes: Optional[List[str]] = Field(None, description="指数代码，为空则同步常用指数")
    trade_date: Optional[str] = Field(None, description="同步截至日期，默认今天")


class SuspensionSyncRequest(BaseModel):
    """停复牌同步请求"""
    start_date: Optional[str] = Field(None, description="开始日期，默认当年 1 月 1 日")
    end_date: Optional[str] = Field(None, description="结束日期，默认今天")
    suspend_type: str = Field("S", description="S=停牌, R=复牌")


class ShareFloatSyncRequest(BaseModel):
    """解禁同步请求"""
    symbols: Optional[List[str]] = Field(None, description="股票代码列表，为空则取基础信息中的股票")
    limit_symbols: int = Field(500, ge=1, le=5000, description="未指定 symbols 时最多同步多少只")


class MinuteBarSyncRequest(BaseModel):
    """分钟线同步请求"""
    symbols: List[str] = Field(..., description="股票代码列表")
    periods: Optional[List[str]] = Field(["1m"], description="周期列表 (1m/5m/15m/30m/60m)")
    limit: int = Field(480, ge=1, le=10000, description="每只股票每周期最多取多少根")
    adj: Optional[str] = Field(None, description="复权方式 (None/qfq/hfq)")
    data_source: Optional[str] = Field(None, description="指定数据源，默认按优先级自动选择")


class AggregateBarsRequest(BaseModel):
    """K 线聚合请求"""
    symbol: str = Field(..., description="股票代码")
    from_period: str = Field(..., description="源周期 (1m/5m/15m/30m/60m)")
    to_period: str = Field(..., description="目标周期 (5m/15m/30m/60m/daily/weekly/monthly)")
    start_date: Optional[str] = Field(None, description="开始日期")
    end_date: Optional[str] = Field(None, description="结束日期")
    limit: int = Field(20000, ge=1, le=200000, description="最多读取多少根源 K 线")
    persist: bool = Field(False, description="是否把聚合结果写回存储")


# ==================== 交易日历 ====================

@router.post("/calendar/sync", summary="同步交易日历")
async def sync_calendar(
    payload: CalendarSyncRequest,
    current_user: dict = Depends(get_current_user),
):
    """从 Tushare（优先）或 AKShare 同步交易日历到 trade_calendar 集合。"""
    try:
        service = await get_trading_calendar_service()
        result = await service.sync(
            start_date=payload.start_date, end_date=payload.end_date, source=payload.source
        )
        if not result.get("success"):
            raise HTTPException(status_code=500, detail=result.get("message", "同步失败"))
        try:
            from app.utils.trading_time import refresh_trading_calendar_cache

            refresh_trading_calendar_cache()
        except Exception:
            pass
        logger.info(f"用户 {current_user['username']} 同步交易日历")
        return ok(data=result, message="交易日历同步完成")
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"同步交易日历失败: {e}")
        raise HTTPException(status_code=500, detail=f"同步交易日历失败: {e}")


@router.get("/calendar", summary="查询交易日历")
async def get_calendar(
    start_date: Optional[str] = Query(None, description="开始日期 (YYYY-MM-DD)"),
    end_date: Optional[str] = Query(None, description="结束日期 (YYYY-MM-DD)"),
    only_open: Optional[bool] = Query(None, description="仅返回开市日"),
    limit: int = Query(1000, ge=1, le=10000, description="限制返回数量"),
    current_user: dict = Depends(get_current_user),
):
    """按区间查询日历明细。"""
    try:
        service = await get_trading_calendar_service()
        records = await service.get_calendar(
            start_date=start_date, end_date=end_date, only_open=only_open, limit=limit
        )
        return ok(data={"count": len(records), "records": records}, message="查询成功")
    except Exception as e:
        logger.error(f"查询交易日历失败: {e}")
        raise HTTPException(status_code=500, detail=f"查询交易日历失败: {e}")


@router.get("/calendar/trading-days", summary="查询交易日列表")
async def get_trading_days(
    start_date: str = Query(..., description="开始日期 (YYYY-MM-DD)"),
    end_date: str = Query(..., description="结束日期 (YYYY-MM-DD)"),
    limit: Optional[int] = Query(None, ge=1, le=10000),
    current_user: dict = Depends(get_current_user),
):
    """返回区间内的交易日（升序）及数量。"""
    try:
        service = await get_trading_calendar_service()
        days = await service.get_trading_days(start_date, end_date, limit=limit)
        return ok(data={"count": len(days), "trading_days": days}, message="查询成功")
    except Exception as e:
        logger.error(f"查询交易日失败: {e}")
        raise HTTPException(status_code=500, detail=f"查询交易日失败: {e}")


@router.get("/calendar/is-trading-day", summary="判断是否交易日")
async def is_trading_day(
    date: str = Query(..., description="待判断日期 (YYYY-MM-DD)"),
    current_user: dict = Depends(get_current_user),
):
    try:
        service = await get_trading_calendar_service()
        result = await service.is_trading_day(date)
        next_day = await service.next_trading_day(date, 1) if not result else None
        return ok(
            data={"date": date, "is_trading_day": result, "next_trading_day": next_day},
            message="判断完成",
        )
    except Exception as e:
        logger.error(f"判断交易日失败: {e}")
        raise HTTPException(status_code=500, detail=f"判断交易日失败: {e}")


@router.get("/calendar/offset", summary="交易日偏移")
async def offset_trading_day(
    date: str = Query(..., description="基准日期 (YYYY-MM-DD)"),
    n: int = Query(1, description="偏移交易日数，正数向后，负数向前"),
    current_user: dict = Depends(get_current_user),
):
    """按交易日偏移，例如 n=1 取下一交易日，n=-5 取 5 个交易日前。"""
    try:
        service = await get_trading_calendar_service()
        target = await service.offset_trading_day(date, n)
        if target is None:
            raise HTTPException(status_code=404, detail="未找到目标交易日")
        return ok(data={"date": date, "n": n, "target_date": target}, message="计算完成")
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"交易日偏移失败: {e}")
        raise HTTPException(status_code=500, detail=f"交易日偏移失败: {e}")


@router.get("/calendar/status", summary="交易日历覆盖情况")
async def calendar_status(current_user: dict = Depends(get_current_user)):
    try:
        service = await get_trading_calendar_service()
        return ok(data=await service.get_status(), message="查询成功")
    except Exception as e:
        logger.error(f"查询交易日历状态失败: {e}")
        raise HTTPException(status_code=500, detail=f"查询交易日历状态失败: {e}")


# ==================== 复权因子 ====================

@router.post("/factors/sync", summary="同步复权因子")
async def sync_factors(
    payload: FactorSyncRequest,
    current_user: dict = Depends(get_current_user),
):
    """从 Tushare 同步累积复权因子。"""
    try:
        service = await get_adjustment_factor_service()
        result = await service.sync_adj_factors(
            start_date=payload.start_date, end_date=payload.end_date, symbols=payload.symbols
        )
        if not result.get("success"):
            raise HTTPException(status_code=500, detail=result.get("message", "同步失败"))
        return ok(data=result, message="复权因子同步完成")
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"同步复权因子失败: {e}")
        raise HTTPException(status_code=500, detail=f"同步复权因子失败: {e}")


@router.post("/dividends/sync", summary="同步分红送配事件")
async def sync_dividends(
    payload: DividendSyncRequest,
    current_user: dict = Depends(get_current_user),
):
    try:
        service = await get_adjustment_factor_service()
        result = await service.sync_dividends(
            symbols=payload.symbols, limit_symbols=payload.limit_symbols
        )
        if not result.get("success"):
            raise HTTPException(status_code=500, detail=result.get("message", "同步失败"))
        return ok(data=result, message="分红事件同步完成")
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"同步分红事件失败: {e}")
        raise HTTPException(status_code=500, detail=f"同步分红事件失败: {e}")


@router.get("/factors/status", summary="复权因子覆盖情况")
async def factors_status(current_user: dict = Depends(get_current_user)):
    try:
        service = await get_adjustment_factor_service()
        return ok(data=await service.get_status(), message="查询成功")
    except Exception as e:
        logger.error(f"查询复权因子状态失败: {e}")
        raise HTTPException(status_code=500, detail=f"查询复权因子状态失败: {e}")


@router.get("/factors/{symbol}", summary="查询复权因子")
async def get_factors(
    symbol: str,
    start_date: Optional[str] = Query(None),
    end_date: Optional[str] = Query(None),
    limit: int = Query(5000, ge=1, le=20000),
    current_user: dict = Depends(get_current_user),
):
    try:
        service = await get_adjustment_factor_service()
        records = await service.get_factors(
            symbol=symbol, start_date=start_date, end_date=end_date, limit=limit
        )
        return ok(data={"symbol": symbol, "count": len(records), "records": records}, message="查询成功")
    except Exception as e:
        logger.error(f"查询复权因子失败: {e}")
        raise HTTPException(status_code=500, detail=f"查询复权因子失败: {e}")


@router.get("/dividends/{symbol}", summary="查询分红送配事件")
async def get_dividends(
    symbol: str,
    limit: int = Query(200, ge=1, le=1000),
    current_user: dict = Depends(get_current_user),
):
    try:
        service = await get_adjustment_factor_service()
        records = await service.get_dividends(symbol, limit=limit)
        return ok(data={"symbol": symbol, "count": len(records), "records": records}, message="查询成功")
    except Exception as e:
        logger.error(f"查询分红事件失败: {e}")
        raise HTTPException(status_code=500, detail=f"查询分红事件失败: {e}")


@router.post("/factors/adjust-bars", summary="行情复权（前复权/后复权）")
async def adjust_bars(
    payload: AdjustBarsRequest,
    current_user: dict = Depends(get_current_user),
):
    """用统一的因子表对已入库行情做复权，保证回测与实盘口径一致。"""
    try:
        from app.services.historical_data_service import get_historical_data_service

        historical = await get_historical_data_service()
        bars = await historical.get_historical_data(
            symbol=payload.symbol,
            start_date=payload.start_date,
            end_date=payload.end_date,
            data_source=payload.data_source,
            period=payload.period,
            limit=10000,
        )
        service = await get_adjustment_factor_service()
        adjusted = await service.adjust_bars(
            symbol=payload.symbol, bars=bars, mode=payload.mode, base_date=payload.base_date
        )
        return ok(
            data={
                "symbol": payload.symbol,
                "mode": payload.mode,
                "base_date": payload.base_date,
                "raw_count": len(bars),
                "adjusted_count": len(adjusted),
                "records": adjusted,
            },
            message="复权完成",
        )
    except Exception as e:
        logger.error(f"行情复权失败: {e}")
        raise HTTPException(status_code=500, detail=f"行情复权失败: {e}")


# ==================== PIT 数据版本 ====================

@router.post("/versions/register", summary="登记数据版本")
async def register_version(
    payload: VersionRegisterRequest,
    current_user: dict = Depends(get_current_user),
):
    """为某个数据集登记一个快照版本，回测可钉住该版本复现数据视图。"""
    try:
        service = await get_pit_service()
        result = await service.register_version(
            dataset=payload.dataset,
            as_of=payload.as_of,
            metadata=payload.metadata,
            note=payload.note or f"registered by {current_user.get('username', 'unknown')}",
        )
        return ok(data=result, message=f"已登记版本 v{result['version']}")
    except Exception as e:
        logger.error(f"登记数据版本失败: {e}")
        raise HTTPException(status_code=500, detail=f"登记数据版本失败: {e}")


@router.get("/versions/{dataset}", summary="查询数据集版本列表")
async def list_versions(
    dataset: str,
    limit: int = Query(50, ge=1, le=200),
    current_user: dict = Depends(get_current_user),
):
    try:
        service = await get_pit_service()
        records = await service.list_versions(dataset, limit=limit)
        return ok(data={"dataset": dataset, "count": len(records), "versions": records}, message="查询成功")
    except Exception as e:
        logger.error(f"查询数据版本失败: {e}")
        raise HTTPException(status_code=500, detail=f"查询数据版本失败: {e}")


@router.get("/versions/{dataset}/latest", summary="获取最新版本")
async def latest_version(
    dataset: str,
    as_of: Optional[datetime] = Query(None, description="只取该时间点之前可见的版本"),
    current_user: dict = Depends(get_current_user),
):
    try:
        service = await get_pit_service()
        record = await service.latest_version(dataset, as_of=as_of)
        if not record:
            raise HTTPException(status_code=404, detail="暂无版本记录")
        return ok(data=record, message="查询成功")
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"查询最新版本失败: {e}")
        raise HTTPException(status_code=500, detail=f"查询最新版本失败: {e}")


@router.get("/versions", summary="列出已登记版本的数据集")
async def list_datasets(current_user: dict = Depends(get_current_user)):
    try:
        service = await get_pit_service()
        records = await service.list_datasets()
        return ok(data={"count": len(records), "datasets": records}, message="查询成功")
    except Exception as e:
        logger.error(f"列出版本数据集失败: {e}")
        raise HTTPException(status_code=500, detail=f"列出版本数据集失败: {e}")


@router.get("/versions/{dataset}/diff", summary="比较两个版本")
async def diff_versions(
    dataset: str,
    version_a: int = Query(..., description="旧版本号"),
    version_b: int = Query(..., description="新版本号"),
    current_user: dict = Depends(get_current_user),
):
    try:
        service = await get_pit_service()
        result = await service.diff_versions(dataset, version_a, version_b)
        if not result.get("success"):
            raise HTTPException(status_code=404, detail=result.get("message", "版本不存在"))
        return ok(data=result, message="比较完成")
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"比较数据版本失败: {e}")
        raise HTTPException(status_code=500, detail=f"比较数据版本失败: {e}")


@router.post("/versions/check-lookahead", summary="未来函数校验")
async def check_lookahead(
    payload: LookaheadCheckRequest,
    current_user: dict = Depends(get_current_user),
):
    """校验一批记录在 as_of 时刻是否可见；含未来数据时 ok=false 并列出违规项。"""
    try:
        service = await get_pit_service()
        result = await service.assert_no_lookahead(
            dataset=payload.dataset,
            as_of=payload.as_of,
            records=payload.records,
            date_field=payload.date_field,
        )
        return ok(data=result, message="校验完成" if result["ok"] else "发现未来数据")
    except Exception as e:
        logger.error(f"未来函数校验失败: {e}")
        raise HTTPException(status_code=500, detail=f"未来函数校验失败: {e}")


# ==================== 行情数据质量校验 ====================

@router.post("/quality/check", summary="执行行情数据质量校验")
async def run_quality_check(
    payload: QualityCheckRequest,
    current_user: dict = Depends(get_current_user),
):
    """检查缺失值、OHLC 逻辑、重复、涨跌停越界、交易日缺口等问题。"""
    try:
        service = await get_market_data_quality_service()
        result = await service.check(
            symbols=payload.symbols,
            start_date=payload.start_date,
            end_date=payload.end_date,
            period=payload.period,
            data_source=payload.data_source,
            issue_types=payload.issue_types,
            limit=payload.limit,
            persist=payload.persist,
            check_gaps=payload.check_gaps,
        )
        return ok(data=result, message=f"校验完成，发现 {result['total_issues']} 个问题")
    except Exception as e:
        logger.error(f"行情质量校验失败: {e}")
        raise HTTPException(status_code=500, detail=f"行情质量校验失败: {e}")


@router.get("/quality/issues", summary="查询数据质量问题")
async def list_quality_issues(
    symbol: Optional[str] = Query(None, description="股票代码"),
    issue_type: Optional[str] = Query(None, description="问题类型"),
    severity: Optional[str] = Query(None, description="严重级别 (error/warning)"),
    check_id: Optional[str] = Query(None, description="校验批次 ID"),
    start_date: Optional[str] = Query(None),
    end_date: Optional[str] = Query(None),
    limit: int = Query(200, ge=1, le=1000),
    skip: int = Query(0, ge=0),
    current_user: dict = Depends(get_current_user),
):
    try:
        service = await get_market_data_quality_service()
        result = await service.get_issues(
            symbol=symbol,
            issue_type=issue_type,
            severity=severity,
            check_id=check_id,
            start_date=start_date,
            end_date=end_date,
            limit=limit,
            skip=skip,
        )
        return ok(data=result, message="查询成功")
    except Exception as e:
        logger.error(f"查询质量问题失败: {e}")
        raise HTTPException(status_code=500, detail=f"查询质量问题失败: {e}")


@router.get("/quality/report", summary="数据质量汇总报告")
async def quality_report(
    check_id: Optional[str] = Query(None, description="校验批次 ID，默认最近一次"),
    current_user: dict = Depends(get_current_user),
):
    try:
        service = await get_market_data_quality_service()
        result = await service.get_report(check_id=check_id)
        return ok(data=result, message="查询成功")
    except Exception as e:
        logger.error(f"生成质量报告失败: {e}")
        raise HTTPException(status_code=500, detail=f"生成质量报告失败: {e}")


@router.delete("/quality/issues", summary="清理质量问题记录")
async def clear_quality_issues(
    check_id: Optional[str] = Query(None, description="只清理该批次，不传则清空全部"),
    current_user: dict = Depends(get_current_user),
):
    try:
        service = await get_market_data_quality_service()
        deleted = await service.clear_issues(check_id=check_id)
        return ok(data={"deleted": deleted}, message=f"已清理 {deleted} 条问题记录")
    except Exception as e:
        logger.error(f"清理质量问题失败: {e}")
        raise HTTPException(status_code=500, detail=f"清理质量问题失败: {e}")


# ==================== 指数成分 / 停复牌 / 解禁 ====================

@router.post("/reference/index-members/sync", summary="同步指数成分股与权重")
async def sync_index_members(
    payload: IndexMembersSyncRequest,
    current_user: dict = Depends(get_current_user),
):
    try:
        service = await get_market_reference_service()
        result = await service.sync_index_members(
            index_codes=payload.index_codes, trade_date=payload.trade_date
        )
        if not result.get("success"):
            raise HTTPException(status_code=500, detail=result.get("message", "同步失败"))
        return ok(data=result, message="指数成分同步完成")
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"同步指数成分失败: {e}")
        raise HTTPException(status_code=500, detail=f"同步指数成分失败: {e}")


@router.get("/reference/index-members/{index_code}", summary="查询指数成分股（as-of）")
async def get_index_members(
    index_code: str,
    trade_date: Optional[str] = Query(None, description="截至日期，默认今天，绝不返回未来数据"),
    limit: int = Query(5000, ge=1, le=10000),
    current_user: dict = Depends(get_current_user),
):
    try:
        service = await get_market_reference_service()
        records = await service.get_index_members(index_code, trade_date=trade_date, limit=limit)
        return ok(
            data={"index_code": index_code, "count": len(records), "members": records},
            message="查询成功",
        )
    except Exception as e:
        logger.error(f"查询指数成分失败: {e}")
        raise HTTPException(status_code=500, detail=f"查询指数成分失败: {e}")


@router.get("/reference/index-of/{symbol}", summary="查询股票所属指数")
async def get_index_of_symbol(
    symbol: str,
    trade_date: Optional[str] = Query(None),
    current_user: dict = Depends(get_current_user),
):
    try:
        service = await get_market_reference_service()
        codes = await service.get_index_constituents(symbol, trade_date=trade_date)
        return ok(data={"symbol": symbol, "index_codes": codes}, message="查询成功")
    except Exception as e:
        logger.error(f"查询股票所属指数失败: {e}")
        raise HTTPException(status_code=500, detail=f"查询股票所属指数失败: {e}")


@router.post("/reference/suspensions/sync", summary="同步停复牌记录")
async def sync_suspensions(
    payload: SuspensionSyncRequest,
    current_user: dict = Depends(get_current_user),
):
    try:
        service = await get_market_reference_service()
        result = await service.sync_suspensions(
            start_date=payload.start_date,
            end_date=payload.end_date,
            suspend_type=payload.suspend_type,
        )
        if not result.get("success"):
            raise HTTPException(status_code=500, detail=result.get("message", "同步失败"))
        return ok(data=result, message="停复牌同步完成")
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"同步停复牌失败: {e}")
        raise HTTPException(status_code=500, detail=f"同步停复牌失败: {e}")


@router.get("/reference/suspensions/{symbol}", summary="查询股票停复牌历史")
async def get_suspension_history(
    symbol: str,
    start_date: Optional[str] = Query(None),
    end_date: Optional[str] = Query(None),
    limit: int = Query(500, ge=1, le=2000),
    current_user: dict = Depends(get_current_user),
):
    try:
        service = await get_market_reference_service()
        records = await service.get_suspension_history(
            symbol, start_date=start_date, end_date=end_date, limit=limit
        )
        return ok(data={"symbol": symbol, "count": len(records), "records": records}, message="查询成功")
    except Exception as e:
        logger.error(f"查询停复牌失败: {e}")
        raise HTTPException(status_code=500, detail=f"查询停复牌失败: {e}")


@router.get("/reference/suspended", summary="查询某日停牌股票")
async def get_suspended_symbols(
    trade_date: Optional[str] = Query(None, description="日期，默认今天"),
    current_user: dict = Depends(get_current_user),
):
    try:
        service = await get_market_reference_service()
        symbols = await service.get_suspended_symbols(trade_date=trade_date)
        return ok(data={"trade_date": trade_date, "count": len(symbols), "symbols": symbols}, message="查询成功")
    except Exception as e:
        logger.error(f"查询停牌股票失败: {e}")
        raise HTTPException(status_code=500, detail=f"查询停牌股票失败: {e}")


@router.post("/reference/share-floats/sync", summary="同步限售解禁")
async def sync_share_floats(
    payload: ShareFloatSyncRequest,
    current_user: dict = Depends(get_current_user),
):
    try:
        service = await get_market_reference_service()
        result = await service.sync_share_floats(
            symbols=payload.symbols, limit_symbols=payload.limit_symbols
        )
        if not result.get("success"):
            raise HTTPException(status_code=500, detail=result.get("message", "同步失败"))
        return ok(data=result, message="解禁数据同步完成")
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"同步解禁数据失败: {e}")
        raise HTTPException(status_code=500, detail=f"同步解禁数据失败: {e}")


@router.get("/reference/share-floats", summary="查询解禁安排")
async def get_upcoming_floats(
    start_date: Optional[str] = Query(None, description="默认今天"),
    end_date: Optional[str] = Query(None),
    limit: int = Query(200, ge=1, le=1000),
    current_user: dict = Depends(get_current_user),
):
    try:
        service = await get_market_reference_service()
        records = await service.get_upcoming_floats(
            start_date=start_date, end_date=end_date, limit=limit
        )
        return ok(data={"count": len(records), "records": records}, message="查询成功")
    except Exception as e:
        logger.error(f"查询解禁安排失败: {e}")
        raise HTTPException(status_code=500, detail=f"查询解禁安排失败: {e}")


@router.get("/reference/status", summary="参考数据覆盖情况")
async def reference_status(current_user: dict = Depends(get_current_user)):
    try:
        service = await get_market_reference_service()
        return ok(data=await service.get_status(), message="查询成功")
    except Exception as e:
        logger.error(f"查询参考数据状态失败: {e}")
        raise HTTPException(status_code=500, detail=f"查询参考数据状态失败: {e}")


# ==================== 分钟线与时序存储 ====================

@router.post("/bars/minute/sync", summary="同步分钟线到时序存储")
async def sync_minute_bars(
    payload: MinuteBarSyncRequest,
    current_user: dict = Depends(get_current_user),
):
    """从数据源拉取分钟线并写入时序存储（MongoDB 或 ClickHouse）。"""
    try:
        service = await get_minute_bar_sync_service()
        result = await service.sync_minute_bars(
            symbols=payload.symbols,
            periods=payload.periods,
            limit=payload.limit,
            adj=payload.adj,
            data_source=payload.data_source,
        )
        if not result.get("success"):
            raise HTTPException(status_code=400, detail=result.get("message", "同步失败"))
        return ok(data=result, message=f"分钟线同步完成，保存 {result['saved']} 条")
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"同步分钟线失败: {e}")
        raise HTTPException(status_code=500, detail=f"同步分钟线失败: {e}")


@router.post("/bars/aggregate", summary="K 线聚合（如 1m → 5m/日线）")
async def aggregate_bars(
    payload: AggregateBarsRequest,
    current_user: dict = Depends(get_current_user),
):
    try:
        service = await get_minute_bar_sync_service()
        result = await service.aggregate_to(
            symbol=payload.symbol,
            from_period=payload.from_period,
            to_period=payload.to_period,
            start_date=payload.start_date,
            end_date=payload.end_date,
            limit=payload.limit,
            persist=payload.persist,
        )
        return ok(data=result, message=f"聚合完成，共 {result['count']} 根")
    except Exception as e:
        logger.error(f"K 线聚合失败: {e}")
        raise HTTPException(status_code=500, detail=f"K 线聚合失败: {e}")


@router.get("/bars/status", summary="时序存储状态")
async def bars_status(current_user: dict = Depends(get_current_user)):
    try:
        service = await get_minute_bar_sync_service()
        return ok(data=await service.status(), message="查询成功")
    except Exception as e:
        logger.error(f"查询时序存储状态失败: {e}")
        raise HTTPException(status_code=500, detail=f"查询时序存储状态失败: {e}")


@router.get("/bars/{symbol}", summary="查询已存储的 K 线")
async def query_bars(
    symbol: str,
    period: str = Query("1m", description="周期 (1m/5m/15m/30m/60m/daily/weekly/monthly)"),
    start_date: Optional[str] = Query(None),
    end_date: Optional[str] = Query(None),
    limit: int = Query(5000, ge=1, le=200000),
    ascending: bool = Query(True),
    current_user: dict = Depends(get_current_user),
):
    try:
        service = await get_minute_bar_sync_service()
        bars = await service.query(
            symbol=symbol,
            period=period,
            start_date=start_date,
            end_date=end_date,
            limit=limit,
            ascending=ascending,
        )
        return ok(data={"symbol": symbol, "period": period, "count": len(bars), "bars": bars}, message="查询成功")
    except Exception as e:
        logger.error(f"查询 K 线失败: {e}")
        raise HTTPException(status_code=500, detail=f"查询 K 线失败: {e}")
