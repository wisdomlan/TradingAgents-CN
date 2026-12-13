"""
交易日历 / 复权因子 / PIT 版本的单元测试

使用内存假集合替代 MongoDB，验证核心算法：
- 交易日历的查询、偏移、缺数据回退
- 复权因子的前/后复权换算
- PIT as-of 过滤与未来函数校验

运行:
    pytest tests/services/test_quant_data_base.py -v
"""
from __future__ import annotations

import asyncio
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

import pytest

from app.services.adjustment_factor_service import AdjustmentFactorService
from app.services.pit_service import PITService
from app.services.trading_calendar_service import TradingCalendarService
from app.utils.market_time import (
    exchange_of_symbol,
    normalize_trade_date,
    split_ts_code,
    to_compact_date,
    to_ts_code,
)


# --------------------------------------------------------------------- #
# 内存假集合
# --------------------------------------------------------------------- #
def _match(doc: Dict[str, Any], query: Dict[str, Any]) -> bool:
    """极简 Mongo 查询匹配：支持等值、$gte/$lte/$in/$ne、$or、$and。"""
    for key, cond in query.items():
        if key == "$or":
            if not any(_match(doc, sub) for sub in cond):
                return False
            continue
        if key == "$and":
            if not all(_match(doc, sub) for sub in cond):
                return False
            continue
        value = doc.get(key)
        if isinstance(cond, dict):
            for op, operand in cond.items():
                if op == "$gte" and not (value is not None and value >= operand):
                    return False
                if op == "$lte" and not (value is not None and value <= operand):
                    return False
                if op == "$in" and value not in operand:
                    return False
                if op == "$ne" and value == operand:
                    return False
        elif value != cond:
            return False
    return True


class _FakeCursor:
    def __init__(self, docs: List[Dict[str, Any]]):
        self._docs = docs

    def sort(self, field, direction=1):
        if isinstance(field, list):
            for f, d in reversed(field):
                self._docs.sort(key=lambda x: (x.get(f) is None, x.get(f)), reverse=d < 0)
        else:
            self._docs.sort(key=lambda x: (x.get(field) is None, x.get(field)), reverse=direction < 0)
        return self

    def limit(self, n):
        self._docs = self._docs[:n]
        return self

    async def to_list(self, length=None):
        return list(self._docs)

    def __aiter__(self):
        self._iter = iter(self._docs)
        return self

    async def __anext__(self):
        try:
            return next(self._iter)
        except StopIteration:
            raise StopAsyncIteration


class _FakeCollection:
    def __init__(self):
        self.docs: List[Dict[str, Any]] = []

    async def create_index(self, *args, **kwargs):
        return "idx"

    async def bulk_write(self, operations, ordered=False):
        upserted = 0
        modified = 0
        for op in operations:
            filt, update = _parse_update_one(op)
            existing = next((d for d in self.docs if _match(d, filt)), None)
            if existing is None:
                new_doc = dict(filt)
                new_doc.update(update.get("$set", {}))
                self.docs.append(new_doc)
                upserted += 1
            else:
                existing.update(update.get("$set", {}))
                modified += 1

        class _Result:
            pass

        result = _Result()
        result.upserted_count = upserted
        result.modified_count = modified
        return result

    async def count_documents(self, query):
        return len([d for d in self.docs if _match(d, query)])

    def find(self, query, projection=None):
        matched = [d for d in self.docs if _match(d, query)]
        if projection:
            keep = {k for k, v in projection.items() if v}
            if keep:
                matched = [{k: d[k] for k in d if k in keep} for d in matched]
        return _FakeCursor([dict(d) for d in matched])

    async def find_one(self, query=None, projection=None, sort=None):
        matched = [d for d in self.docs if _match(d, query or {})]
        if sort:
            field, direction = sort[0]
            matched.sort(key=lambda x: (x.get(field) is None, x.get(field)), reverse=direction < 0)
        return dict(matched[0]) if matched else None

    async def insert_one(self, doc):
        self.docs.append(dict(doc))

        class _Result:
            inserted_id = "fake"

        return _Result()

    async def distinct(self, field):
        return list({d.get(field) for d in self.docs if d.get(field) is not None})

    def aggregate(self, pipeline):
        # 仅支持 list_datasets 用到的最小聚合
        groups: Dict[str, Dict[str, Any]] = {}
        for doc in sorted(self.docs, key=lambda d: (d.get("dataset"), -d.get("version", 0))):
            key = doc.get("dataset")
            if key not in groups:
                groups[key] = {
                    "_id": key,
                    "latest_version": doc.get("version"),
                    "as_of": doc.get("as_of"),
                    "record_count": doc.get("record_count"),
                    "versions": 0,
                }
            groups[key]["versions"] += 1
        return _FakeCursor(list(groups.values()))


def _parse_update_one(op):
    """从 pymongo.UpdateOne 中取出 (filter, update)。"""
    op_dict = op.__dict__
    filt = op_dict["_filter"]
    update = op_dict["_doc"]
    return filt, update


class _FakeDB:
    def __init__(self):
        self._collections: Dict[str, _FakeCollection] = {}

    def __getitem__(self, name):
        return self._collections.setdefault(name, _FakeCollection())


# --------------------------------------------------------------------- #
# market_time 纯函数
# --------------------------------------------------------------------- #
@pytest.mark.parametrize(
    "value,expected",
    [
        ("20240105", "2024-01-05"),
        ("2024-01-05", "2024-01-05"),
        ("2024/01/05", "2024-01-05"),
        ("2024-01-05 15:00:00", "2024-01-05"),
        (datetime(2024, 1, 5, 9, 30), "2024-01-05"),
        (None, None),
        ("", None),
        ("garbage", None),
    ],
)
def test_normalize_trade_date(value, expected):
    assert normalize_trade_date(value) == expected


def test_to_compact_date():
    assert to_compact_date("2024-01-05") == "20240105"
    assert to_compact_date(None) is None


@pytest.mark.parametrize(
    "symbol,expected",
    [
        ("600000", "600000.SH"),
        ("000001", "000001.SZ"),
        ("300750", "300750.SZ"),
        ("830799", "830799.BJ"),
        ("688981", "688981.SH"),
        ("000001.SZ", "000001.SZ"),
    ],
)
def test_to_ts_code(symbol, expected):
    assert to_ts_code(symbol) == expected


def test_split_ts_code():
    assert split_ts_code("600000.SH") == ("600000", "SH")
    assert split_ts_code("1") == ("000001", "")


def test_exchange_of_symbol():
    assert exchange_of_symbol("600000") == "SSE"
    assert exchange_of_symbol("000001") == "SZSE"


# --------------------------------------------------------------------- #
# 交易日历
# --------------------------------------------------------------------- #
def _calendar_with_days(days: List[str]) -> TradingCalendarService:
    service = TradingCalendarService()
    service.collection = _FakeCollection()
    service.collection.docs = [
        {"exchange": "SSE", "cal_date": d, "is_open": True} for d in days
    ]
    return service


@pytest.mark.asyncio
async def test_calendar_is_trading_day():
    service = _calendar_with_days(["2024-01-02", "2024-01-03", "2024-01-04", "2024-01-05"])
    assert await service.is_trading_day("2024-01-03") is True
    # 2024-01-06 是周六
    assert await service.is_trading_day("2024-01-06") is False
    # 节日：不在日历中
    assert await service.is_trading_day("2024-02-12") is False


@pytest.mark.asyncio
async def test_calendar_offset():
    service = _calendar_with_days(
        ["2024-01-02", "2024-01-03", "2024-01-04", "2024-01-05", "2024-01-08"]
    )
    assert await service.next_trading_day("2024-01-05") == "2024-01-08"
    assert await service.prev_trading_day("2024-01-08") == "2024-01-05"
    assert await service.offset_trading_day("2024-01-02", 3) == "2024-01-05"
    assert await service.offset_trading_day("2024-01-05", -2) == "2024-01-03"


@pytest.mark.asyncio
async def test_calendar_get_trading_days():
    service = _calendar_with_days(["2024-01-02", "2024-01-03", "2024-01-05"])
    days = await service.get_trading_days("2024-01-01", "2024-01-05")
    assert days == ["2024-01-02", "2024-01-03", "2024-01-05"]
    assert await service.count_trading_days("2024-01-01", "2024-01-05") == 3


@pytest.mark.asyncio
async def test_calendar_non_trading_days():
    service = _calendar_with_days(["2024-01-02", "2024-01-03"])
    result = await service.get_non_trading_days("2024-01-01", "2024-01-04")
    assert result == ["2024-01-01", "2024-01-04"]


@pytest.mark.asyncio
async def test_calendar_weekday_fallback_when_empty():
    """日历为空时应回退为工作日，而不是全部返回 False。"""
    service = _calendar_with_days([])
    # 2024-01-03 周三
    assert await service.is_trading_day("2024-01-03") is True
    # 2024-01-06 周六
    assert await service.is_trading_day("2024-01-06") is False


@pytest.mark.asyncio
async def test_calendar_latest_trading_day():
    service = _calendar_with_days(["2024-01-02", "2024-01-03", "2024-01-04"])
    assert await service.get_latest_trading_day("2024-01-04") == "2024-01-04"
    assert await service.get_latest_trading_day("2024-01-06") == "2024-01-04"


# --------------------------------------------------------------------- #
# 复权因子
# --------------------------------------------------------------------- #
def _factor_service(factors: Dict[str, float]) -> AdjustmentFactorService:
    service = AdjustmentFactorService()
    service.factors = _FakeCollection()
    service.events = _FakeCollection()
    service.factors.docs = [
        {"symbol": "000001", "trade_date": d, "adj_factor": f} for d, f in factors.items()
    ]
    return service


@pytest.mark.asyncio
async def test_factor_lookup():
    service = _factor_service({"2024-01-02": 10.0, "2024-01-03": 11.0})
    assert await service.get_factor_on("000001", "2024-01-03") == 11.0
    # 非交易日：取不晚于该日的最近因子
    assert await service.get_factor_on("000001", "2024-01-04") == 11.0
    # 早于最早因子
    assert await service.get_factor_on("000001", "2023-12-31") is None
    # 无因子
    assert await service.get_factor_on("600000", "2024-01-03") is None


@pytest.mark.asyncio
async def test_adjust_bars_hfq_and_qfq():
    service = _factor_service(
        {"2024-01-02": 10.0, "2024-01-03": 10.0, "2024-01-04": 20.0, "2024-01-05": 20.0}
    )
    bars = [
        {"trade_date": "2024-01-02", "open": 10, "high": 11, "low": 9, "close": 10, "pre_close": 10},
        {"trade_date": "2024-01-03", "open": 10, "high": 11, "low": 9, "close": 10, "pre_close": 10},
        {"trade_date": "2024-01-04", "open": 5, "high": 6, "low": 4, "close": 5, "pre_close": 10},
        {"trade_date": "2024-01-05", "open": 5, "high": 6, "low": 4, "close": 5, "pre_close": 5},
    ]

    # 后复权：以区间首日为基准（factor 10），除权后因子翻倍 -> 价格翻倍
    hfq = await service.adjust_bars("000001", bars, mode="hfq")
    assert [b["close"] for b in hfq] == [10.0, 10.0, 10.0, 10.0]
    assert hfq[0]["raw_close"] == 10

    # 前复权：以区间最后一日为基准（factor 20），除权前价格减半
    qfq = await service.adjust_bars("000001", bars, mode="qfq")
    assert [b["close"] for b in qfq] == [5.0, 5.0, 5.0, 5.0]

    # 不复权：原样返回
    raw = await service.adjust_bars("000001", bars, mode="none")
    assert [b["close"] for b in raw] == [10, 10, 5, 5]


@pytest.mark.asyncio
async def test_adjust_bars_missing_factor_keeps_bar():
    service = _factor_service({})
    bars = [{"trade_date": "2024-01-02", "close": 10}]
    result = await service.adjust_bars("000001", bars, mode="hfq")
    assert result[0]["close"] == 10
    assert "adj_factor" not in result[0]


# --------------------------------------------------------------------- #
# PIT 数据版本
# --------------------------------------------------------------------- #
def _pit_service() -> PITService:
    service = PITService()
    db = _FakeDB()
    service.db = db
    service.versions = db["dataset_versions"]
    return service


@pytest.mark.asyncio
async def test_pit_register_and_latest():
    service = _pit_service()
    service.db["stock_financial_data"].docs = [
        {"symbol": "000001", "ann_date": "2024-03-01", "report_period": "20231231"}
    ]
    v1 = await service.register_version("stock_financial_data", note="first")
    assert v1["version"] == 1
    assert v1["record_count"] == 1

    v2 = await service.register_version("stock_financial_data", note="second")
    assert v2["version"] == 2

    latest = await service.latest_version("stock_financial_data")
    assert latest["version"] == 2

    versions = await service.list_versions("stock_financial_data")
    assert [v["version"] for v in versions] == [2, 1]

    datasets = await service.list_datasets()
    assert datasets[0]["dataset"] == "stock_financial_data"
    assert datasets[0]["latest_version"] == 2


@pytest.mark.asyncio
async def test_pit_as_of_filter_prefers_ann_date():
    service = _pit_service()
    # as_of 早于公告日：不可见
    query = service.build_as_of_filter("stock_financial_data", "2024-02-01")
    doc = {"ann_date": "2024-03-01", "report_period": "20231231"}
    assert not _match(doc, query)

    # as_of 晚于公告日：可见
    query = service.build_as_of_filter("stock_financial_data", "2024-04-01")
    assert _match(doc, query)


@pytest.mark.asyncio
async def test_pit_as_of_filter_fallback_to_report_period():
    service = _pit_service()
    query = service.build_as_of_filter("stock_financial_data", "2024-02-01")
    # 没有 ann_date 时，报告期已过才可见
    assert _match({"ann_date": None, "report_period": "20231231"}, query)
    assert not _match({"ann_date": None, "report_period": "20240331"}, query)


@pytest.mark.asyncio
async def test_pit_query_as_of_quotes():
    service = _pit_service()
    service.db["stock_daily_quotes"].docs = [
        {"symbol": "000001", "trade_date": "2024-01-02", "close": 10},
        {"symbol": "000001", "trade_date": "2024-01-03", "close": 11},
        {"symbol": "000001", "trade_date": "2024-01-04", "close": 12},
    ]
    rows = await service.query_as_of(
        "stock_daily_quotes", "2024-01-03", query={"symbol": "000001"}, sort=[("trade_date", 1)]
    )
    assert [r["close"] for r in rows] == [10, 11]


@pytest.mark.asyncio
async def test_pit_assert_no_lookahead():
    service = _pit_service()
    records = [
        {"symbol": "000001", "ann_date": "2024-01-10"},
        {"symbol": "000001", "ann_date": "2024-05-10"},
    ]
    result = await service.assert_no_lookahead("stock_financial_data", "2024-03-01", records)
    assert result["ok"] is False
    assert result["violation_count"] == 1
    assert result["violations"][0]["value"] == "2024-05-10"

    result = await service.assert_no_lookahead("stock_financial_data", "2024-06-01", records)
    assert result["ok"] is True


@pytest.mark.asyncio
async def test_pit_diff_versions():
    service = _pit_service()
    service.db["stock_daily_quotes"].docs = [{"trade_date": "2024-01-02"}]
    await service.register_version("stock_daily_quotes", compute_checksum=False)
    service.db["stock_daily_quotes"].docs.append({"trade_date": "2024-01-03"})
    await service.register_version("stock_daily_quotes", compute_checksum=False)

    diff = await service.diff_versions("stock_daily_quotes", 1, 2)
    assert diff["success"] is True
    assert diff["record_count_delta"] == 1
