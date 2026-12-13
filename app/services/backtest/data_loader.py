"""回测数据装载

从 stock_daily_quotes 读取原始行情，再用复权因子服务统一复权，
保证“回测与实盘使用同一套复权口径”。
"""
from __future__ import annotations

import logging
from typing import Any, Dict, List, Optional, Sequence

from app.services.adjustment_factor_service import get_adjustment_factor_service
from app.services.backtest.types import BacktestConfig
from app.services.historical_data_service import get_historical_data_service

logger = logging.getLogger(__name__)


async def load_bars(
    config: BacktestConfig,
) -> tuple[Dict[str, List[Dict[str, Any]]], List[str]]:
    """读取并复权行情。

    Returns:
        (bars_by_symbol, warnings)
    """
    warnings: List[str] = []
    service = await get_historical_data_service()

    raw: Dict[str, List[Dict[str, Any]]] = {}
    for symbol in config.symbols:
        rows = await service.query_historical_data(
            symbol=symbol,
            start_date=config.start_date,
            end_date=config.end_date,
            data_source=config.data_source,
            period=config.period,
            limit=None,
        )
        if not rows:
            warnings.append(f"{symbol} 无历史行情，请先同步数据。")
            continue
        # 按日期升序，并去重（同一日期多数据源时只保留一条）
        dedup: Dict[str, Dict[str, Any]] = {}
        for row in rows:
            d = str(row.get("trade_date") or "")[:10]
            if not d:
                continue
            # 后写覆盖前写：查询按日期倒序返回，这里统一以先出现的（最新）为准
            dedup.setdefault(d, row)
        ordered = [dedup[d] for d in sorted(dedup)]
        raw[symbol] = ordered

    if not raw:
        return {}, warnings

    # 复权：none 时直接返回
    if config.adjust in ("none", None, ""):
        return raw, warnings

    if config.adjust == "qfq":
        warnings.append("前复权以区间末日为基准，回测早期会隐含未来信息，建议改用后复权(hfq)。")

    factor_service = await get_adjustment_factor_service()
    adjusted: Dict[str, List[Dict[str, Any]]] = {}
    for symbol, rows in raw.items():
        try:
            adjusted[symbol] = await factor_service.adjust_bars(
                symbol=symbol, bars=rows, mode=config.adjust
            )
        except Exception as e:
            warnings.append(f"{symbol} 复权失败（使用原始价格）: {e}")
            adjusted[symbol] = rows

    # 检查是否真的复权成功（无因子时 adjust_bars 原样返回）
    has_factor = any(any("adj_factor" in b for b in rows) for rows in adjusted.values())
    if not has_factor:
        warnings.append("未找到复权因子，回测使用未复权价格，跨除权日的收益会失真。请先同步复权因子。")

    return adjusted, warnings
