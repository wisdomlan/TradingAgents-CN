"""
ClickHouse 时序存储实现

通过 TIMESERIES_BACKEND=clickhouse 启用。ClickHouse 采用列式压缩，
对分钟线、逐笔等高频数据优势明显，并支持下推聚合。

依赖: pip install clickhouse-connect
"""
from __future__ import annotations

import asyncio
import logging
from typing import Any, Dict, List, Optional, Sequence

from app.utils.market_time import normalize_trade_date

from .base import PERIOD_MINUTES, TimeSeriesStore

logger = logging.getLogger(__name__)

TABLE = "kline_bars"

CREATE_TABLE_SQL = f"""
CREATE TABLE IF NOT EXISTS {TABLE} (
    symbol      LowCardinality(String),
    period      LowCardinality(String),
    trade_date  Date,
    bar_time    DateTime,
    data_source LowCardinality(String),
    market      LowCardinality(String),
    open        Float64,
    high        Float64,
    low         Float64,
    close       Float64,
    pre_close   Nullable(Float64),
    volume      Float64,
    amount      Float64,
    updated_at  DateTime
)
ENGINE = ReplacingMergeTree(updated_at)
PARTITION BY toYYYYMM(trade_date)
ORDER BY (symbol, period, bar_time, data_source)
"""


class ClickHouseTimeSeriesStore(TimeSeriesStore):
    """基于 ClickHouse 的 K 线存储"""

    backend = "clickhouse"

    def __init__(
        self,
        host: str = "localhost",
        port: int = 8123,
        database: str = "tradingagents",
        username: str = "default",
        password: str = "",
        table: str = TABLE,
    ):
        self.host = host
        self.port = port
        self.database = database
        self.username = username
        self.password = password
        self.table = table
        self.client = None

    async def initialize(self) -> None:
        if self.client is not None:
            return
        try:
            import clickhouse_connect
        except ImportError as e:
            raise RuntimeError(
                "ClickHouse 后端需要 clickhouse-connect，请执行: pip install clickhouse-connect"
            ) from e

        self.client = await asyncio.to_thread(
            clickhouse_connect.get_client,
            host=self.host,
            port=self.port,
            username=self.username,
            password=self.password,
        )
        await asyncio.to_thread(
            self.client.command, f"CREATE DATABASE IF NOT EXISTS {self.database}"
        )
        await asyncio.to_thread(self.client.command, f"USE {self.database}")
        await asyncio.to_thread(self.client.command, CREATE_TABLE_SQL)
        logger.info(f"✅ ClickHouse 时序存储已就绪: {self.host}:{self.port}/{self.database}")

    async def upsert_bars(self, bars: Sequence[Dict[str, Any]]) -> int:
        if self.client is None:
            await self.initialize()
        if not bars:
            return 0
        from datetime import datetime

        rows = []
        for bar in bars:
            symbol = str(bar.get("symbol") or "").zfill(6)
            trade_date = normalize_trade_date(bar.get("trade_date") or bar.get("bar_time"))
            if not symbol or not trade_date:
                continue
            bar_time = bar.get("bar_time") or f"{trade_date} 00:00:00"
            rows.append(
                [
                    symbol,
                    bar.get("period") or "daily",
                    trade_date,
                    bar_time,
                    bar.get("data_source") or "unknown",
                    bar.get("market") or "CN",
                    _num(bar.get("open")),
                    _num(bar.get("high")),
                    _num(bar.get("low")),
                    _num(bar.get("close")),
                    _num(bar.get("pre_close")),
                    _num(bar.get("volume")),
                    _num(bar.get("amount")),
                    datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                ]
            )
        if not rows:
            return 0
        columns = [
            "symbol", "period", "trade_date", "bar_time", "data_source", "market",
            "open", "high", "low", "close", "pre_close", "volume", "amount", "updated_at",
        ]
        await asyncio.to_thread(
            self.client.insert, self.table, rows, column_names=columns
        )
        return len(rows)

    def _where(
        self,
        symbol: str,
        period: str,
        start_date: Optional[str],
        end_date: Optional[str],
        data_source: Optional[str],
    ) -> str:
        conditions = [
            f"symbol = '{_escape(str(symbol).zfill(6))}'",
            f"period = '{_escape(period)}'",
        ]
        start = normalize_trade_date(start_date)
        end = normalize_trade_date(end_date)
        if start:
            conditions.append(f"trade_date >= '{start}'")
        if end:
            conditions.append(f"trade_date <= '{end}'")
        if data_source:
            conditions.append(f"data_source = '{_escape(data_source)}'")
        return " AND ".join(conditions)

    async def query_bars(
        self,
        symbol: str,
        period: str,
        start_date: Optional[str] = None,
        end_date: Optional[str] = None,
        data_source: Optional[str] = None,
        limit: int = 5000,
        ascending: bool = True,
    ) -> List[Dict[str, Any]]:
        if self.client is None:
            await self.initialize()
        where = self._where(symbol, period, start_date, end_date, data_source)
        order = "ASC" if ascending else "DESC"
        sql = (
            f"SELECT symbol, period, trade_date, bar_time, data_source, market, "
            f"open, high, low, close, pre_close, volume, amount "
            f"FROM {self.table} FINAL WHERE {where} "
            f"ORDER BY bar_time {order} LIMIT {int(limit)}"
        )
        result = await asyncio.to_thread(self.client.query, sql)
        rows = [_row_to_dict(result, r) for r in result.result_rows]
        if ascending:
            rows.sort(key=lambda b: str(b.get("bar_time")))
        return rows

    async def latest_bar(
        self, symbol: str, period: str, data_source: Optional[str] = None
    ) -> Optional[Dict[str, Any]]:
        bars = await self.query_bars(
            symbol, period, data_source=data_source, limit=1, ascending=False
        )
        return bars[0] if bars else None

    async def delete_bars(
        self,
        symbol: str,
        period: str,
        start_date: Optional[str] = None,
        end_date: Optional[str] = None,
    ) -> int:
        if self.client is None:
            await self.initialize()
        where = self._where(symbol, period, start_date, end_date, None)
        count_sql = f"SELECT count() FROM {self.table} FINAL WHERE {where}"
        result = await asyncio.to_thread(self.client.query, count_sql)
        count = result.result_rows[0][0] if result.result_rows else 0
        # ClickHouse 的删除是异步 mutation
        sql = f"ALTER TABLE {self.table} DELETE WHERE {where}"
        await asyncio.to_thread(self.client.command, sql)
        return int(count)

    async def aggregate(
        self,
        symbol: str,
        period: str,
        target_period: str,
        start_date: Optional[str] = None,
        end_date: Optional[str] = None,
        limit: int = 5000,
    ) -> List[Dict[str, Any]]:
        """下推聚合：由 ClickHouse 完成 OHLC 汇总，避免把原始分钟线拉到应用层。"""
        if self.client is None:
            await self.initialize()

        where = self._where(symbol, period, start_date, end_date, None)

        if target_period in ("daily", "weekly", "monthly"):
            bucket = {"daily": "trade_date", "weekly": "toMonday(trade_date)", "monthly": "toStartOfMonth(trade_date)"}[
                target_period
            ]
            order_expr = "bucket"
        else:
            minutes = PERIOD_MINUTES.get(target_period)
            if minutes is None:
                return []
            # 以 9:30 / 13:00 为锚点分桶
            bucket = (
                f"toStartOfInterval(bar_time, INTERVAL {minutes} MINUTE)"
            )
            order_expr = "bucket"

        sql = f"""
            SELECT
                {bucket} AS bucket,
                argMin(open, bar_time) AS open,
                max(high) AS high,
                min(low) AS low,
                argMax(close, bar_time) AS close,
                sum(volume) AS volume,
                sum(amount) AS amount,
                count() AS bar_count
            FROM {self.table} FINAL
            WHERE {where}
            GROUP BY bucket
            ORDER BY {order_expr}
            LIMIT {int(limit)}
        """
        result = await asyncio.to_thread(self.client.query, sql)
        rows = []
        for row in result.result_rows:
            record = dict(zip(result.column_names, row))
            record["symbol"] = str(symbol).zfill(6)
            record["period"] = target_period
            record["trade_date"] = str(record.pop("bucket"))[:10]
            rows.append(record)
        return rows

    async def stats(self) -> Dict[str, Any]:
        if self.client is None:
            await self.initialize()
        total_result = await asyncio.to_thread(
            self.client.query, f"SELECT count(), uniqExact(symbol) FROM {self.table}"
        )
        total, symbols = (
            total_result.result_rows[0] if total_result.result_rows else (0, 0)
        )
        by_period_result = await asyncio.to_thread(
            self.client.query,
            f"SELECT period, count() FROM {self.table} GROUP BY period ORDER BY count() DESC",
        )
        return {
            "backend": self.backend,
            "table": self.table,
            "total_bars": int(total),
            "symbols": int(symbols),
            "by_period": {str(p): int(c) for p, c in by_period_result.result_rows},
        }

    async def health_check(self) -> Dict[str, Any]:
        try:
            if self.client is None:
                await self.initialize()
            result = await asyncio.to_thread(self.client.query, "SELECT 1")
            return {
                "backend": self.backend,
                "healthy": bool(result.result_rows),
                "host": f"{self.host}:{self.port}",
            }
        except Exception as e:
            return {"backend": self.backend, "healthy": False, "error": str(e)}


def _row_to_dict(result, row) -> Dict[str, Any]:
    record = dict(zip(result.column_names, row))
    for key in ("trade_date", "bar_time"):
        if key in record and record[key] is not None:
            record[key] = str(record[key])
    return record


def _escape(value: str) -> str:
    return str(value).replace("'", "''")


def _num(value) -> float:
    try:
        result = float(value)
        return 0.0 if result != result else result
    except (TypeError, ValueError):
        return 0.0
