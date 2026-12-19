"""
a-stock-data 持久化数据 API。

端点：
- GET  /api/astock-data/status        16 层集合 / 105 数据集覆盖情况
- GET  /api/astock-data/datasets      数据集注册表与参数说明
- GET  /api/astock-data/coverage      124 个公开端点归属审计
- POST /api/astock-data/sync          按数据集同步（自动落库到对应层集合）
- GET  /api/astock-data/query         查询已落库数据（按数据集/标的/日期区间）
"""
from __future__ import annotations

import logging
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field

from app.core.astock_schema import ASTOCK_COLLECTIONS
from app.core.response import ok
from app.routers.auth_db import get_current_user
from app.services.astock_data_service import (
    DATASETS,
    audit_endpoint_coverage,
    get_astock_data_service,
)

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/astock-data", tags=["a-stock-data 数据源"])


class AStockSyncRequest(BaseModel):
    """a-stock-data 同步请求"""

    dataset: str = Field(..., description="数据集 key，见 /datasets（即端点函数名）")
    symbol: Optional[str] = Field(None, description="股票/基金/期货等代码或合约")
    symbols: Optional[List[str]] = Field(None, description="多标的列表（腾讯行情/期货实时等）")
    start_date: Optional[str] = Field(None, description="开始日期")
    end_date: Optional[str] = Field(None, description="结束日期")
    date: Optional[str] = Field(None, description="交易/目标日期")
    params: Dict[str, Any] = Field(default_factory=dict, description="其余端点参数，如 period/adjust/query/indicator/exchange")


@router.get("/status", summary="a-stock-data 数据库覆盖概况")
async def astock_status(current_user: dict = Depends(get_current_user)):
    service = await get_astock_data_service()
    return ok(await service.get_status())


@router.get("/datasets", summary="a-stock-data 数据集注册表")
async def astock_datasets(current_user: dict = Depends(get_current_user)):
    service = await get_astock_data_service()
    return ok({"count": len(DATASETS), "items": service.list_datasets()})


@router.get("/coverage", summary="a-stock-data 124 端点落库归属审计")
async def astock_coverage(current_user: dict = Depends(get_current_user)):
    return ok(audit_endpoint_coverage())


@router.post("/sync", summary="同步单个数据集到对应数据层集合")
async def astock_sync(
    payload: AStockSyncRequest,
    current_user: dict = Depends(get_current_user),
):
    if payload.dataset not in DATASETS:
        raise HTTPException(status_code=400, detail=f"不支持的数据集: {payload.dataset}")
    service = await get_astock_data_service()
    try:
        result = await service.sync_dataset(
            payload.dataset,
            symbol=payload.symbol,
            symbols=payload.symbols,
            start_date=payload.start_date,
            end_date=payload.end_date,
            date=payload.date,
            params=payload.params,
        )
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except HTTPException:
        raise
    except Exception as e:  # noqa: BLE001
        logger.exception(f"a-stock-data 同步失败: {payload.dataset}")
        raise HTTPException(status_code=500, detail=f"同步失败: {e}")
    logger.info(f"用户 {current_user.get('username')} 同步 a-stock-data {payload.dataset}: {result}")
    return ok(result)


@router.get("/query", summary="查询已落库的 a-stock-data 数据")
async def astock_query(
    dataset: Optional[str] = Query(None, description="数据集 key（不传则需传 collection 查整层）"),
    collection: Optional[str] = Query(None, description="集合名，如 astock_macro"),
    symbol: Optional[str] = Query(None, description="标的/代码"),
    start_date: Optional[str] = Query(None, description="trade_date 起始 YYYY-MM-DD"),
    end_date: Optional[str] = Query(None, description="trade_date 截止 YYYY-MM-DD"),
    limit: int = Query(500, ge=1, le=5000),
    skip: int = Query(0, ge=0),
    current_user: dict = Depends(get_current_user),
):
    if not dataset and not collection:
        raise HTTPException(status_code=400, detail="dataset 与 collection 至少提供一个")
    if collection and collection not in ASTOCK_COLLECTIONS:
        raise HTTPException(status_code=400, detail=f"未知集合: {collection}")
    service = await get_astock_data_service()
    try:
        items = await service.query(
            dataset=dataset,
            collection=collection,
            symbol=symbol,
            start_date=start_date,
            end_date=end_date,
            limit=limit,
            skip=skip,
        )
    except KeyError as e:
        raise HTTPException(status_code=400, detail=str(e))
    return ok({"dataset": dataset, "collection": collection, "count": len(items), "items": items})
