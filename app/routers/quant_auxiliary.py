"""
辅助行情数据 API

补齐指数行情、概念板块、两融、北向资金、ETF、可转债、国债逆回购。

端点：
- GET  /api/quant-data/auxiliary/status             各数据集记录数
- POST /api/quant-data/auxiliary/sync               按数据集同步（dataset 见 status）
- GET  /api/quant-data/auxiliary/{dataset}          查询数据

所有端点统一返回 {success, data, message, timestamp}。
"""
from __future__ import annotations

import logging
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field

from app.core.response import ok
from app.routers.auth_db import get_current_user
from app.services.market_auxiliary_service import (
    DATASET_LABELS,
    get_market_auxiliary_service,
)

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/quant-data/auxiliary", tags=["辅助行情数据"])


class AuxiliarySyncRequest(BaseModel):
    """辅助数据同步请求"""

    dataset: str = Field(
        ...,
        description="数据集：index_quotes/concepts/concept_members/margin_summary/"
                    "northbound/etf_basics/convertible_basics/repo_quotes",
    )
    start_date: Optional[str] = Field(None, description="开始日期 YYYY-MM-DD")
    end_date: Optional[str] = Field(None, description="结束日期 YYYY-MM-DD")
    symbols: Optional[List[str]] = Field(None, description="指定代码（指数/概念代码）")
    detail: bool = Field(False, description="两融：是否同时同步标的明细")
    quote: bool = Field(True, description="ETF/可转债：是否同时同步行情")


@router.get("/status", summary="辅助数据覆盖情况")
async def auxiliary_status(current_user: dict = Depends(get_current_user)):
    service = await get_market_auxiliary_service()
    return ok(await service.get_status())


@router.post("/sync", summary="同步辅助数据")
async def sync_auxiliary(
    payload: AuxiliarySyncRequest,
    current_user: dict = Depends(get_current_user),
):
    dataset = payload.dataset
    if dataset not in DATASET_LABELS:
        raise HTTPException(status_code=400, detail=f"不支持的数据集: {dataset}")

    service = await get_market_auxiliary_service()

    try:
        if dataset == "index_quotes":
            result = await service.sync_index_quotes(payload.symbols, payload.start_date, payload.end_date)
        elif dataset == "concepts":
            result = await service.sync_concepts()
        elif dataset == "concept_members":
            result = await service.sync_concept_members(payload.symbols)
        elif dataset == "margin_summary":
            result = await service.sync_margin(payload.start_date, payload.end_date, detail=payload.detail)
        elif dataset == "northbound":
            result = await service.sync_northbound(payload.start_date, payload.end_date)
        elif dataset == "etf_basics":
            result = await service.sync_etf(payload.start_date, payload.end_date, quote=payload.quote)
        elif dataset == "convertible_basics":
            result = await service.sync_convertible(payload.start_date, payload.end_date, quote=payload.quote)
        elif dataset == "repo_quotes":
            result = await service.sync_repo(payload.end_date)
        else:
            raise HTTPException(status_code=400, detail=f"数据集 {dataset} 暂不支持同步")
    except HTTPException:
        raise
    except Exception as e:
        logger.exception(f"辅助数据同步失败: {dataset}")
        raise HTTPException(status_code=500, detail=f"同步失败: {e}")

    if not result.get("success"):
        raise HTTPException(status_code=500, detail=result.get("message", "同步失败"))

    logger.info(f"用户 {current_user['username']} 同步辅助数据 {dataset}: {result}")
    return ok(result)


@router.get("/{dataset}", summary="查询辅助数据")
async def query_auxiliary(
    dataset: str,
    symbol: Optional[str] = Query(None, description="股票/指数/概念代码"),
    start_date: Optional[str] = Query(None),
    end_date: Optional[str] = Query(None),
    limit: int = Query(500, ge=1, le=5000),
    current_user: dict = Depends(get_current_user),
):
    if dataset not in DATASET_LABELS:
        raise HTTPException(status_code=404, detail=f"未知数据集: {dataset}")
    service = await get_market_auxiliary_service()
    try:
        items = await service.query(dataset, symbol, start_date, end_date, limit)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    return ok({"dataset": dataset, "label": DATASET_LABELS[dataset], "count": len(items), "items": items})
