"""
行情质量校验 / 参考数据 / 分钟线聚合 的单元测试

运行:
    pytest tests/services/test_market_data_extensions.py -v
"""
from __future__ import annotations

import json
from typing import Any, Dict, List

import pytest

from app.services.market_data_quality_service import (
    MarketDataQualityService,
    board_of,
    price_limit_of,
)
from app.services.market_reference_service import MarketReferenceDataService
from app.services.timeseries.base import aggregate_bars


# --------------------------------------------------------------------- #
# 内存假集合（与 test_quant_data_base 保持一致的极简实现）
# --------------------------------------------------------------------- #
def _match(doc: Dict[str, Any], query: Dict[str, Any]) -> bool:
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

    def skip(self, n):
        self._docs = self._docs[n:]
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


class _InsertResult:
    def __init__(self, ids):
        self.inserted_ids = ids


class _DeleteResult:
    def __init__(self, n):
        self.deleted_count = n


class _FakeCollection:
    def __init__(self):
        self.docs: List[Dict[str, Any]] = []

    async def create_index(self, *args, **kwargs):
        return "idx"

    async def insert_many(self, docs):
        self.docs.extend(dict(d) for d in docs)
        return _InsertResult(list(range(len(docs))))

    async def delete_many(self, query):
        before = len(self.docs)
        self.docs = [d for d in self.docs if not _match(d, query)]
        return _DeleteResult(before - len(self.docs))

    async def count_documents(self, query):
        return len([d for d in self.docs if _match(d, query)])

    def find(self, query, projection=None):
        matched = [d for d in self.docs if _match(d, query)]
        return _FakeCursor([dict(d) for d in matched])

    async def find_one(self, query=None, projection=None, sort=None):
        matched = [d for d in self.docs if _match(d, query or {})]
        if sort:
            field, direction = sort[0]
            matched.sort(key=lambda x: (x.get(field) is None, x.get(field)), reverse=direction < 0)
        return dict(matched[0]) if matched else None

    def aggregate(self, pipeline):
        # 支持 get_report 用的 $match + $group + $sort + $limit
        docs = list(self.docs)
        group_field = None
        for stage in pipeline:
            if "$match" in stage:
                docs = [d for d in docs if _match(d, stage["$match"])]
            elif "$group" in stage:
                group_field = stage["$group"]["_id"]
            elif "$sort" in stage:
                key = next(iter(stage["$sort"]))
                docs.sort(key=lambda d: d.get(key, 0), reverse=stage["$sort"][key] < 0)
            elif "$limit" in stage:
                docs = docs[: stage["$limit"]]
        if group_field:
            counts: Dict[Any, int] = {}
            for d in docs:
                key = d.get(group_field.lstrip("$"))
                counts[key] = counts.get(key, 0) + 1
            docs = [{"_id": k, "count": v} for k, v in counts.items()]
        return _FakeCursor(docs)


class _FakeDB:
    def __init__(self):
        self._collections: Dict[str, _FakeCollection] = {}

    def __getitem__(self, name):
        return self._collections.setdefault(name, _FakeCollection())


# --------------------------------------------------------------------- #
# 涨跌停规则
# --------------------------------------------------------------------- #
@pytest.mark.parametrize(
    "symbol,expected_board,expected_limit",
    [
        ("600000", "main", 10.0),
        ("000001", "main", 10.0),
        ("300750", "chinext", 20.0),
        ("301001", "chinext", 20.0),
        ("688981", "star", 20.0),
        ("830799", "bse", 30.0),
    ],
)
def test_board_and_price_limit(symbol, expected_board, expected_limit):
    assert board_of(symbol) == expected_board
    assert price_limit_of(symbol) == expected_limit


def test_st_price_limit():
    assert price_limit_of("600000", is_st=True) == 5.0


# --------------------------------------------------------------------- #
# 行情质量校验
# --------------------------------------------------------------------- #
def _quality_service(records: List[Dict[str, Any]]) -> MarketDataQualityService:
    service = MarketDataQualityService()
    db = _FakeDB()
    service.db = db
    service.quotes = db["stock_daily_quotes"]
    service.issues = db["market_data_quality_issues"]
    service.quotes.docs = records
    return service


def _bar(**kwargs) -> Dict[str, Any]:
    base = {
        "symbol": "000001",
        "trade_date": "2024-01-03",
        "period": "daily",
        "data_source": "tushare",
        "open": 10.0,
        "high": 10.5,
        "low": 9.8,
        "close": 10.2,
        "pre_close": 10.0,
        "volume": 1000.0,
        "amount": 10000.0,
    }
    base.update(kwargs)
    return base


@pytest.mark.asyncio
async def test_quality_clean_data():
    service = _quality_service([_bar()])
    result = await service.check(period="daily", check_gaps=False)
    assert result["total_issues"] == 0
    assert result["scanned"] == 1


@pytest.mark.asyncio
async def test_quality_ohlc_logic():
    bad = _bar(high=9.0)  # high < max(open, close)
    service = _quality_service([bad])
    result = await service.check(period="daily", check_gaps=False, persist=False)
    assert "ohlc_logic" in result["by_type"]
    assert result["by_severity"]["error"] >= 1


@pytest.mark.asyncio
async def test_quality_missing_value():
    service = _quality_service([_bar(close=None)])
    result = await service.check(period="daily", check_gaps=False, persist=False)
    assert "missing_value" in result["by_type"]


@pytest.mark.asyncio
async def test_quality_non_positive_and_negative_volume():
    service = _quality_service([_bar(open=0, volume=-1)])
    result = await service.check(period="daily", check_gaps=False, persist=False)
    assert "non_positive" in result["by_type"]
    assert "negative_volume" in result["by_type"]


@pytest.mark.asyncio
async def test_quality_duplicate():
    service = _quality_service([_bar(), _bar()])
    result = await service.check(period="daily", check_gaps=False, persist=False)
    assert result["by_type"].get("duplicate") == 1


@pytest.mark.asyncio
async def test_quality_price_limit():
    # 主板 10% 限制，涨 15% 应告警
    service = _quality_service([_bar(close=11.5, pre_close=10.0)])
    result = await service.check(period="daily", check_gaps=False, persist=False)
    assert "price_limit" in result["by_type"]

    # 创业板 20% 限制，同样涨幅不告警
    service = _quality_service([_bar(symbol="300750", close=11.5, pre_close=10.0)])
    result = await service.check(period="daily", check_gaps=False, persist=False)
    assert "price_limit" not in result["by_type"]


@pytest.mark.asyncio
async def test_quality_future_date():
    service = _quality_service([_bar(trade_date="2099-01-01")])
    result = await service.check(period="daily", check_gaps=False, persist=False)
    assert "future_date" in result["by_type"]


@pytest.mark.asyncio
async def test_quality_zero_amount():
    service = _quality_service([_bar(volume=0, amount=1000)])
    result = await service.check(period="daily", check_gaps=False, persist=False)
    assert "zero_amount" in result["by_type"]


@pytest.mark.asyncio
async def test_quality_persist_and_query():
    service = _quality_service([_bar(high=9.0)])
    result = await service.check(period="daily", check_gaps=False, persist=True)
    assert result["total_issues"] >= 1

    stored = await service.get_issues(issue_type="ohlc_logic")
    assert stored["total"] >= 1

    report = await service.get_report(check_id=result["check_id"])
    assert report["total"] >= 1
    assert "ohlc_logic" in report["by_type"]

    deleted = await service.clear_issues(check_id=result["check_id"])
    assert deleted >= 1


@pytest.mark.asyncio
async def test_quality_issue_type_filter():
    service = _quality_service([_bar(high=9.0, volume=-1)])
    result = await service.check(
        period="daily", check_gaps=False, persist=False, issue_types=["ohlc_logic"]
    )
    assert set(result["by_type"].keys()) == {"ohlc_logic"}


@pytest.mark.asyncio
async def test_quality_persist_does_not_pollute_result_samples():
    """insert_many 会向文档注入 _id(ObjectId)，返回值里的 samples 不能被污染（否则 JSON 序列化 500）"""
    from bson import ObjectId

    class _MutatingCollection(_FakeCollection):
        async def insert_many(self, docs):
            for doc in docs:
                doc.setdefault("_id", ObjectId())
            return await super().insert_many(docs)

    service = _quality_service([_bar(high=9.0)])
    service.issues = _MutatingCollection()
    result = await service.check(period="daily", check_gaps=False, persist=True)

    assert result["total_issues"] >= 1
    for sample in result["samples"]:
        assert "_id" not in sample
    # 返回结果必须可被 JSON 序列化
    json.dumps(result, ensure_ascii=False, default=str)


# --------------------------------------------------------------------- #
# 参考数据：指数成分 as-of
# --------------------------------------------------------------------- #
def _reference_service() -> MarketReferenceDataService:
    service = MarketReferenceDataService()
    db = _FakeDB()
    service.db = db
    service.index_members = db["stock_index_members"]
    service.suspensions = db["stock_suspensions"]
    service.share_floats = db["stock_share_floats"]
    return service


@pytest.mark.asyncio
async def test_index_members_as_of_no_lookahead():
    service = _reference_service()
    service.index_members.docs = [
        {"index_code": "000300.SH", "symbol": "000001", "trade_date": "2024-01-31", "weight": 1.0},
        {"index_code": "000300.SH", "symbol": "000001", "trade_date": "2024-02-29", "weight": 2.0},
        {"index_code": "000300.SH", "symbol": "600000", "trade_date": "2024-02-29", "weight": 0.5},
    ]
    # as-of 2024-02-01 只能用 1 月的数据
    members = await service.get_index_members("000300.SH", trade_date="2024-02-01")
    assert [m["symbol"] for m in members] == ["000001"]
    assert members[0]["weight"] == 1.0

    # as-of 2024-03-01 用 2 月数据
    members = await service.get_index_members("000300.SH", trade_date="2024-03-01")
    assert {m["symbol"] for m in members} == {"000001", "600000"}


@pytest.mark.asyncio
async def test_is_suspended():
    service = _reference_service()
    service.suspensions.docs = [
        {"symbol": "000001", "trade_date": "2024-01-03", "suspend_type": "S"},
        {"symbol": "000001", "trade_date": "2024-01-08", "suspend_type": "R"},
    ]
    assert await service.is_suspended("000001", "2024-01-03") is True
    assert await service.is_suspended("000001", "2024-01-08") is False
    assert await service.is_suspended("000001", "2024-01-04") is False

    suspended = await service.get_suspended_symbols("2024-01-03")
    assert suspended == ["000001"]


# --------------------------------------------------------------------- #
# K 线聚合
# --------------------------------------------------------------------- #
def _minute_bar(time_str: str, o, h, l, c, v) -> Dict[str, Any]:
    return {
        "symbol": "000001",
        "period": "1m",
        "trade_date": time_str[:10],
        "bar_time": time_str,
        "open": o,
        "high": h,
        "low": l,
        "close": c,
        "volume": v,
        "amount": v * c,
    }


def test_aggregate_1m_to_5m():
    bars = [
        _minute_bar("2024-01-03 09:30:00", 10.0, 10.2, 9.9, 10.1, 100),
        _minute_bar("2024-01-03 09:31:00", 10.1, 10.3, 10.0, 10.2, 200),
        _minute_bar("2024-01-03 09:34:00", 10.2, 10.4, 10.1, 10.3, 300),
        _minute_bar("2024-01-03 09:35:00", 10.3, 10.5, 10.2, 10.4, 400),
    ]
    result = aggregate_bars(bars, "5m")
    assert len(result) == 2

    first = result[0]
    assert first["open"] == 10.0        # 首条 open
    assert first["high"] == 10.4        # 最大 high
    assert first["low"] == 9.9          # 最小 low
    assert first["close"] == 10.3       # 末条 close
    assert first["volume"] == 600       # 求和
    assert first["bar_count"] == 3

    assert result[1]["open"] == 10.3
    assert result[1]["bar_count"] == 1


def test_aggregate_afternoon_bucket():
    bars = [
        _minute_bar("2024-01-03 13:00:00", 10.0, 10.1, 9.9, 10.05, 100),
        _minute_bar("2024-01-03 13:04:00", 10.05, 10.2, 10.0, 10.15, 100),
        _minute_bar("2024-01-03 13:05:00", 10.15, 10.3, 10.1, 10.25, 100),
    ]
    result = aggregate_bars(bars, "5m")
    assert len(result) == 2
    assert result[0]["volume"] == 200
    assert result[1]["volume"] == 100


def test_aggregate_1m_to_daily():
    bars = [
        _minute_bar("2024-01-03 09:30:00", 10.0, 10.2, 9.9, 10.1, 100),
        _minute_bar("2024-01-03 14:59:00", 10.1, 10.6, 10.0, 10.5, 200),
        _minute_bar("2024-01-04 09:30:00", 10.5, 10.7, 10.4, 10.6, 300),
    ]
    result = aggregate_bars(bars, "daily")
    assert len(result) == 2
    assert result[0]["trade_date"] == "2024-01-03"
    assert result[0]["open"] == 10.0
    assert result[0]["high"] == 10.6
    assert result[0]["low"] == 9.9
    assert result[0]["close"] == 10.5
    assert result[0]["volume"] == 300
    # 次日 pre_close 由上一日 close 推导
    assert result[1]["pre_close"] == 10.5


def test_aggregate_empty():
    assert aggregate_bars([], "5m") == []
