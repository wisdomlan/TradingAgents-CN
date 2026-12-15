"""
辅助行情数据服务单元测试（不依赖网络：用假 api / 假集合）

运行:
    pytest tests/services/test_market_auxiliary.py -v
"""
from __future__ import annotations

from typing import Any, Dict, List

import pytest

from app.services.market_auxiliary_service import (
    DATASET_LABELS,
    MarketAuxiliaryDataService,
    _num,
    _symbol_of,
)


class _FakeResult:
    upserted_count = 0
    modified_count = 0


class _FakeCollection:
    def __init__(self):
        self.docs: List[Dict[str, Any]] = []
        self.calls = 0

    async def create_index(self, *a, **k):
        return "idx"

    async def bulk_write(self, operations, ordered=False):
        self.calls += 1
        for op in operations:
            self.docs.append(op._doc.get("$set", {}))
        return _FakeResult()

    async def count_documents(self, query):
        return len(self.docs)

    def find(self, query=None, projection=None):
        class _Cursor:
            def __init__(self, docs):
                self._docs = docs

            def sort(self, *a, **k):
                return self

            def limit(self, n):
                self._docs = self._docs[:n]
                return self

            async def to_list(self, length=None):
                return list(self._docs)

            def __aiter__(self):
                self._it = iter(self._docs)
                return self

            async def __anext__(self):
                try:
                    return next(self._it)
                except StopIteration:
                    raise StopAsyncIteration

        return _Cursor(list(self.docs))


class _FakeDB:
    def __init__(self):
        self.collections: Dict[str, _FakeCollection] = {}

    def __getitem__(self, name):
        return self.collections.setdefault(name, _FakeCollection())


class _FakeRow(dict):
    pass


class _FakeDF:
    def __init__(self, rows):
        self.rows = rows
        self.empty = not rows

    def iterrows(self):
        for i, row in enumerate(self.rows):
            yield i, _FakeRow(row)


@pytest.fixture
def service():
    svc = MarketAuxiliaryDataService()
    svc.db = _FakeDB()
    svc._collections = {
        "index_quotes": svc.db["idx_q"],
        "concepts": svc.db["concepts"],
        "concept_members": svc.db["members"],
        "margin_summary": svc.db["margin"],
        "margin_detail": svc.db["margin_detail"],
        "northbound": svc.db["north"],
        "etf_basics": svc.db["etf"],
        "etf_quotes": svc.db["etf_q"],
        "cb_basics": svc.db["cb"],
        "cb_quotes": svc.db["cb_q"],
        "repo_quotes": svc.db["repo"],
    }
    return svc


def test_helpers():
    assert _symbol_of("600000.SH") == "600000"
    assert _symbol_of("000001.SZ") == "000001"
    assert _symbol_of(None) is None
    assert _num("1.5") == 1.5
    assert _num(None) is None
    assert _num(float("nan")) is None
    assert _num("abc") is None


def test_index_quote_doc(service):
    doc = service._index_quote_doc(_FakeRow({
        "ts_code": "000001.SH", "trade_date": "20240105",
        "open": 2900, "high": 2950, "low": 2890, "close": 2940,
        "pre_close": 2900, "pct_chg": 1.38, "vol": 1e8, "amount": 1e10,
    }))
    assert doc is not None
    filter_doc, set_doc = doc
    assert filter_doc == {"index_code": "000001.SH", "trade_date": "2024-01-05"}
    assert set_doc["symbol"] == "000001"
    assert set_doc["close"] == 2940.0


def test_index_quote_doc_skips_missing_date(service):
    assert service._index_quote_doc(_FakeRow({"ts_code": "000001.SH"})) is None


def test_margin_doc(service):
    doc = service._margin_doc(_FakeRow({
        "exchange_id": "SSE", "trade_date": "20240105",
        "rzye": 100.0, "rqye": 5.0, "rzrqye": 105.0,
    }))
    assert doc is not None
    _, set_doc = doc
    assert set_doc["exchange_id"] == "SSE"
    assert set_doc["rzrqye"] == 105.0


def test_margin_detail_doc(service):
    doc = service._margin_detail_doc(_FakeRow({
        "ts_code": "600000.SH", "trade_date": "20240105", "name": "浦发银行",
        "rzye": 10.0, "rqye": 1.0, "rzrqye": 11.0,
    }))
    _, set_doc = doc
    assert set_doc["symbol"] == "600000"


def test_quote_doc_builder(service):
    builder = service._quote_doc_builder("etf_quotes")
    doc = builder(_FakeRow({
        "ts_code": "510300.SH", "trade_date": "20240105",
        "open": 3.5, "high": 3.6, "low": 3.4, "close": 3.55,
        "vol": 1000, "amount": 3550,
    }))
    filter_doc, set_doc = doc
    assert filter_doc == {"symbol": "510300", "trade_date": "2024-01-05"}
    assert set_doc["close"] == 3.55
    assert builder(_FakeRow({"ts_code": "510300.SH"})) is None


@pytest.mark.asyncio
async def test_bulk_upsert_counts(service):
    df = _FakeDF([
        {"ts_code": "000001.SH", "trade_date": "20240105", "close": 2940},
        {"ts_code": "000001.SH", "trade_date": "20240108", "close": 2960},
    ])
    saved = await service._bulk_upsert("index_quotes", service._index_quote_doc, df)
    # 假集合的 upserted_count 为 0，这里只验证流程不报错且写入了数据
    assert saved == 0
    assert len(service._collections["index_quotes"].docs) == 2


@pytest.mark.asyncio
async def test_bulk_upsert_empty(service):
    assert await service._bulk_upsert("index_quotes", service._index_quote_doc, None) == 0


@pytest.mark.asyncio
async def test_tushare_path_without_api_returns_error(service, monkeypatch):
    """只走 Tushare 时，没有 api 应返回失败。"""
    async def no_api():
        return None

    monkeypatch.setattr(service, "_api", no_api)
    result = await service._tushare_index_quotes(None, None, None)
    assert result["success"] is False
    assert "Tushare" in result["message"]


@pytest.mark.asyncio
async def test_sync_all_sources_unavailable(service, monkeypatch):
    """AKShare 取数为空且 Tushare 不可用 -> 整体失败。"""
    from app.services import auxiliary_akshare_source as ak_src

    async def ak_empty(index_codes, start_date, end_date):
        return ak_src.SourceResult()

    async def no_api():
        return None

    monkeypatch.setattr(ak_src, "index_quotes", ak_empty)
    monkeypatch.setattr(service, "_api", no_api)
    result = await service.sync_index_quotes()
    assert result["success"] is False
    assert [a["source"] for a in result["attempts"]] == ["akshare", "tushare"]


@pytest.mark.asyncio
async def test_query_unknown_dataset(service):
    with pytest.raises(ValueError):
        await service.query("not_exists")


@pytest.mark.asyncio
async def test_status_lists_all_datasets(service):
    status = await service.get_status()
    assert set(status.keys()) == set(DATASET_LABELS.keys())
    assert all("label" in v for v in status.values())
