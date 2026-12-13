"""
时序存储工厂

根据配置 `TIMESERIES_BACKEND` 选择后端：
    mongodb     (默认) MongoDBTimeSeriesStore
    clickhouse  ClickHouseTimeSeriesStore

配置项见 app/core/config.py。
"""
from __future__ import annotations

import logging
from typing import Optional

from .base import TimeSeriesStore
from .clickhouse_store import ClickHouseTimeSeriesStore
from .mongodb_store import MongoTimeSeriesStore

logger = logging.getLogger(__name__)

_store: Optional[TimeSeriesStore] = None


def _build_store() -> TimeSeriesStore:
    from app.core.config import settings

    backend = (getattr(settings, "TIMESERIES_BACKEND", "mongodb") or "mongodb").strip().lower()
    if backend == "clickhouse":
        return ClickHouseTimeSeriesStore(
            host=settings.CLICKHOUSE_HOST,
            port=settings.CLICKHOUSE_PORT,
            database=settings.CLICKHOUSE_DATABASE,
            username=settings.CLICKHOUSE_USERNAME,
            password=settings.CLICKHOUSE_PASSWORD,
        )
    if backend != "mongodb":
        logger.warning(f"⚠️ 未知的 TIMESERIES_BACKEND={backend}，回退到 mongodb")
    return MongoTimeSeriesStore()


async def get_time_series_store() -> TimeSeriesStore:
    """获取（并初始化）时序存储单例"""
    global _store
    if _store is None:
        _store = _build_store()
        await _store.initialize()
    return _store


def reset_time_series_store():
    """重置单例（配置变更或测试用）"""
    global _store
    _store = None
