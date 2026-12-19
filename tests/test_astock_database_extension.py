"""a-stock-data 数据库扩展离线测试（不依赖 MongoDB / 外部网络）。"""
from __future__ import annotations

import asyncio

import pandas as pd
import pytest

from app.core.astock_schema import (
    ASTOCK_COLLECTIONS,
    ASTOCK_LAYER_COLLECTIONS,
    build_index_plan,
    ensure_astock_collections,
    layer_collection,
)
from app.services.astock_data_service import (
    DATASETS,
    NON_PERSISTED_ENDPOINTS,
    audit_endpoint_coverage,
    extract_documents,
    normalize_context,
    resolve_kwargs,
)


def test_endpoint_coverage_is_complete():
    audit = audit_endpoint_coverage()
    assert audit["complete"] is True
    assert audit["registered_endpoints"] == 124
    assert audit["persisted_datasets"] == 105
    assert audit["non_persisted_endpoints"] == 19
    assert audit["missing"] == []
    assert audit["overlap"] == []
    assert audit["extra"] == []


def test_dataset_specs_are_consistent():
    assert len(DATASETS) == 105
    assert len(ASTOCK_COLLECTIONS) == 16
    assert set(ASTOCK_COLLECTIONS) == {name for name, _ in ASTOCK_LAYER_COLLECTIONS.values()}
    for key, spec in DATASETS.items():
        assert spec.key == key
        assert spec.endpoint == key
        assert spec.collection == layer_collection(spec.layer)
        assert spec.collection in ASTOCK_COLLECTIONS
        assert spec.key_fields, key
        assert spec.label, key
        assert spec.date_style in ("dash", "compact")
    assert set(NON_PERSISTED_ENDPOINTS) == {
        "apply_adjust", "bs_session", "calc_peg", "chip_distribution", "cn_today",
        "dedup_articles", "download_pdf", "eastmoney_datacenter", "em_get",
        "em_market_code", "em_secid", "forward_pe", "full_valuation", "get_prefix",
        "norm_ticker", "pe_digestion", "sw_industry_as_of", "tdx_client",
        "to_joinquant",
    }


def test_index_plan_for_all_collections():
    plan = build_index_plan()
    assert len(plan) == 16
    for collection, specs in plan.items():
        assert len(specs) == 4
        names = [name for _, name, _ in specs]
        assert len(set(names)) == 4
        assert specs[0][2] is True  # (dataset, record_key) 唯一
        assert specs[0][0] == [("dataset", 1), ("record_key", 1)]
        assert specs[1][0] == [("dataset", 1), ("symbol", 1), ("trade_date", 1)]
        assert all(collection in name for name in names)


def test_ensure_astock_collections_with_fake_db():
    calls = []

    class FakeCollection:
        def __init__(self, name):
            self.name = name

        async def create_index(self, keys, name=None, unique=False, background=True):
            calls.append((self.name, tuple(keys), name, unique))

    class FakeDB:
        def __getitem__(self, name):
            return FakeCollection(name)

    result = asyncio.run(ensure_astock_collections(FakeDB()))
    assert len(result) == 16
    assert all(v == 4 for v in result.values())
    assert len(calls) == 64
    unique_calls = [c for c in calls if c[3]]
    assert len(unique_calls) == 16


def test_resolve_kwargs_normalizes_compact_date_and_defaults():
    spec = DATASETS["em_zt_pool"]
    ctx = normalize_context(spec, date="2026-12-18")
    kwargs, missing = resolve_kwargs(spec, ctx)
    assert missing == []
    assert kwargs["date"] == "20261218"

    spec = DATASETS["ths_kline"]
    ctx = normalize_context(spec, symbol="600519")
    kwargs, missing = resolve_kwargs(spec, ctx)
    assert missing == []
    assert kwargs["code"] == "600519"
    assert kwargs["period"] == "day"

    spec = DATASETS["index_daily"]
    ctx = normalize_context(spec, start_date="2026-11-01", end_date="2026-12-18")
    kwargs, missing = resolve_kwargs(spec, ctx)
    assert missing == []
    assert kwargs["index_code"] == "000300"
    assert kwargs["start"] == "2026-11-01"
    assert kwargs["end"] == "2026-12-18"

    spec = DATASETS["tencent_quote"]
    ctx = normalize_context(spec, symbol="600519")
    kwargs, missing = resolve_kwargs(spec, ctx)
    assert missing == []
    assert kwargs["codes"] == ["600519"]


def test_resolve_kwargs_reports_missing_required():
    spec = DATASETS["margin_trading"]
    ctx = normalize_context(spec)
    _, missing = resolve_kwargs(spec, ctx)
    assert "code" in missing


def test_tencent_quote_extraction_and_record_key():
    docs = extract_documents(
        "tencent_quote",
        {"600519": {"name": "贵州茅台", "price": 1500.0}, "000001": {"name": "平安银行", "price": 12.3}},
        ctx={"symbol": "600519"},
        fetched_at="2026-12-19T10:00:00+08:00",
    )
    assert len(docs) == 2
    by_symbol = {d["symbol"]: d for d in docs}
    assert set(by_symbol) == {"600519", "000001"}
    d = by_symbol["600519"]
    assert d["dataset"] == "tencent_quote"
    assert d["layer"] == 1
    assert d["collection"] == "astock_market"
    assert d["trade_date"] == "2026-12-19"
    assert d["source"]
    # 同一 key 内容变化仍得到同一 record_key
    docs2 = extract_documents(
        "tencent_quote",
        {"600519": {"name": "贵州茅台", "price": 1510.0}},
        ctx={"symbol": "600519"},
        fetched_at="2026-12-19T10:01:00+08:00",
    )
    assert docs2[0]["record_key"] == d["record_key"]
    assert docs2[0]["price"] == 1510.0


def test_lockup_and_dragon_tiger_sections():
    lock = extract_documents(
        "lockup_expiry",
        {
            "history": [{"date": "2026-01-05", "type": "首发", "shares": 100}],
            "upcoming": [{"date": "2027-01-05", "type": "定增", "shares": 200}],
        },
        ctx={"symbol": "600519"},
        fetched_at="2026-12-19T10:00:00+08:00",
    )
    assert len(lock) == 2
    assert {d["_section"] for d in lock} == {"history", "upcoming"}
    assert all(d["symbol"] == "600519" for d in lock)
    assert len({d["record_key"] for d in lock}) == 2

    dragon = extract_documents(
        "dragon_tiger_board",
        {
            "records": [{"date": "2026-12-18", "reason": "涨幅偏离", "net_buy": 100.0, "turnover": 5.0}],
            "seats": {"buy": [{"name": "机构专用", "buy_amt": 500.0}], "sell": []},
            "institution": {"buy_amt": 500.0, "sell_amt": 0, "net_amt": 500.0},
        },
        ctx={"symbol": "600519"},
        fetched_at="2026-12-19T10:00:00+08:00",
    )
    assert len(dragon) == 1
    d = dragon[0]
    assert d["trade_date"] == "2026-12-18"
    assert d["seats"]["buy"][0]["name"] == "机构专用"
    assert d["institution"]["net_amt"] == 500.0


def test_option_extraction():
    codes = extract_documents(
        "sina_option_codes",
        {"2612": ["10012639", "10012640"], "2703": ["10012641"]},
        ctx={"underlying": "510050", "call": True},
        kwargs={"underlying": "510050"},
        fetched_at="2026-12-19T10:00:00+08:00",
    )
    assert len(codes) == 3
    assert {d["symbol"] for d in codes} == {"510050"}
    assert all(d["month"] in ("2612", "2703") for d in codes)
    assert len({d["record_key"] for d in codes}) == 3

    quote = extract_documents(
        "sina_option_tquote",
        {"name": "50ETF购12月", "last": 0.2529, "strike": 2.603},
        ctx={"symbol": "10012639"},
        fetched_at="2026-12-19T10:00:00+08:00",
    )
    assert len(quote) == 1
    assert quote[0]["symbol"] == "10012639"
    assert quote[0]["contract_code"] == "10012639"
    assert quote[0]["layer"] == 9
    assert quote[0]["collection"] == "astock_options"


def test_section_extractors():
    concepts = extract_documents(
        "eastmoney_concept_blocks",
        {
            "total": 2,
            "boards": [
                {"name": "白酒", "code": "BK0477", "change_pct": 1.2, "lead_stock": "600519"},
                {"name": "贵州", "code": "BK0169", "change_pct": 0.5, "lead_stock": "600519"},
            ],
            "concept_tags": ["白酒", "贵州"],
        },
        ctx={"symbol": "600519"},
        fetched_at="2026-12-19T10:00:00+08:00",
    )
    assert len(concepts) == 2
    assert {d["board_code"] for d in concepts} == {"BK0477", "BK0169"}
    assert concepts[0]["concept_tags"] == ["白酒", "贵州"]
    assert concepts[0]["symbol"] == "600519"

    industry = extract_documents(
        "industry_comparison",
        {"top": [{"rank": 1, "name": "白酒", "code": "BK0477"}], "bottom": [{"rank": 100, "name": "煤炭", "code": "BK0437"}], "total": 100},
        fetched_at="2026-12-19T10:00:00+08:00",
    )
    assert {d["_section"] for d in industry} == {"top", "bottom"}

    board = extract_documents(
        "board_fund_flow",
        {"board_type": "industry", "period": "today", "total": 2, "rows": [{"rank": 1, "code": "BK0477", "name": "白酒", "main_net": 1.0}]},
        ctx={"board_type": "industry", "period": "today"},
        fetched_at="2026-12-19T10:00:00+08:00",
    )
    assert len(board) == 1
    assert board[0]["board_type"] == "industry"
    assert board[0]["period"] == "today"

    anomaly = extract_documents(
        "em_price_anomaly",
        {"date": "2026-12-18", "pages": 2, "items": [{"code": "600519", "rule_code": 10, "rule": "严重异常"}]},
        fetched_at="2026-12-19T10:00:00+08:00",
    )
    assert anomaly[0]["trade_date"] == "2026-12-18"
    assert anomaly[0]["symbol"] == "600519"
    assert anomaly[0]["rule_code"] == 10


def test_dragon_tiger_backup_and_baidu_and_iwencai():
    backup = extract_documents(
        "dragon_tiger_backup",
        {"date": "2026-12-18", "sse_raw": "raw-text", "szse": [{"code": "000001", "name": "平安银行", "amount": 100.0, "reason": "涨幅偏离"}]},
        ctx={"date": "2026-12-18"},
        fetched_at="2026-12-19T10:00:00+08:00",
    )
    assert len(backup) == 2
    types = {d["record_type"]: d for d in backup}
    assert types["szse"]["symbol"] == "000001"
    assert types["szse"]["trade_date"] == "2026-12-18"
    assert types["sse_raw"]["sse_raw"] == "raw-text"
    assert len({d["record_key"] for d in backup}) == 2

    baidu = extract_documents(
        "baidu_kline_with_ma",
        {"keys": ["date", "open", "close", "ma5", "ma10"], "rows": ["2026-12-18,10,11,9.5,9.2"]},
        ctx={"symbol": "600519"},
        fetched_at="2026-12-19T10:00:00+08:00",
    )
    assert len(baidu) == 1
    assert baidu[0]["close"] == "11"
    assert baidu[0]["ma5"] == "9.5"
    assert baidu[0]["trade_date"] == "2026-12-18"

    iw = extract_documents(
        "iwencai_query",
        [{"code": "600519", "title": "研报A"}, {"code": "000001", "title": "研报B"}],
        ctx={"query": "白酒 研报"},
        fetched_at="2026-12-19T10:00:00+08:00",
    )
    assert [d["record_index"] for d in iw] == [0, 1]
    assert all(d["query"] == "白酒 研报" for d in iw)
    assert len({d["record_key"] for d in iw}) == 2


def test_dataframe_and_chinese_key_extraction():
    df = pd.DataFrame(
        [
            {"报告期": "2026-03-31", "营业总收入": "100", "营业总收入_同比": "10"},
            {"报告期": "2025-12-31", "营业总收入": "90", "营业总收入_同比": "8"},
        ]
    )
    docs = extract_documents(
        "sina_financial_report",
        df,
        ctx={"symbol": "600519", "report_type": "lrb"},
        fetched_at="2026-12-19T10:00:00+08:00",
    )
    assert len(docs) == 2
    assert docs[0]["symbol"] == "600519"
    assert docs[0]["report_type"] == "lrb"
    assert {d["trade_date"] for d in docs} == {"2026-03-31", "2025-12-31"}
    assert docs[0]["营业总收入"] == "100"

    eps = pd.DataFrame([{"年度": "2026", "预测机构数": 12, "均值": 55.1}])
    docs = extract_documents(
        "ths_eps_forecast",
        eps,
        ctx={"symbol": "600519"},
        fetched_at="2026-12-19T10:00:00+08:00",
    )
    assert len(docs) == 1
    assert docs[0]["symbol"] == "600519"
    assert docs[0]["年度"] == "2026"
    assert docs[0]["collection"] == "astock_research"


def test_clean_nan_and_numpy_types():
    df = pd.DataFrame([{"date": "2026-12-18", "code": "600519", "value": float("nan"), "count": 3}])
    docs = extract_documents(
        "baostock_valuation_history",
        df,
        ctx={"symbol": "600519"},
        fetched_at="2026-12-19T10:00:00+08:00",
    )
    assert docs[0]["value"] is None
    assert docs[0]["count"] == 3
    assert docs[0]["trade_date"] == "2026-12-18"


def test_list_rows_and_iwencai_default_channel():
    flows = extract_documents(
        "eastmoney_fund_flow_minute",
        [{"time": "09:30", "main_net": 1.0, "small_net": -0.5}],
        ctx={"symbol": "600519"},
        fetched_at="2026-12-19T10:00:00+08:00",
    )
    assert len(flows) == 1
    assert flows[0]["dataset"] == "eastmoney_fund_flow_minute"
    assert flows[0]["trade_date"] == "2026-12-19"
    assert flows[0]["time"] == "09:30"

    iw = extract_documents(
        "iwencai_search",
        [{"code": "600519", "title": "研报A"}],
        ctx={"query": "白酒"},
        fetched_at="2026-12-19T10:00:00+08:00",
    )
    assert iw[0]["channel"] == "report"
    assert iw[0]["record_index"] == 0


def test_symbol_and_date_normalization():
    df = pd.DataFrame([{"code": "sh600519", "date": "20261218", "close": 1.0}])
    docs = extract_documents(
        "sse_daily_kline",
        df,
        ctx={"symbol": "600519"},
        fetched_at="2026-12-19T10:00:00+08:00",
    )
    assert docs[0]["symbol"] == "600519"
    assert docs[0]["trade_date"] == "2026-12-18"
