"""回归测试：a-stock-data 底层数据源接入。

全部为离线测试（不访问网络、不需要 MongoDB/LLM Key）。
"""
import inspect

import pandas as pd
import pytest

from tradingagents.constants import DataSourceCode
from tradingagents.constants.data_sources import DATA_SOURCE_REGISTRY
from tradingagents.dataflows.data_source_manager import ChinaDataSource, DataSourceManager
from tradingagents.dataflows.providers.base_provider import BaseStockDataProvider
from tradingagents.dataflows.providers.china import astock_data
from tradingagents.dataflows.providers.china.astock_data import api


def test_all_registered_endpoints_are_callable():
    endpoints = astock_data.list_endpoints()
    # 上游按能力计 106 个端点；连同辅助/备胎函数共 124 个公开函数全部注册
    assert len(endpoints) >= 106
    for item in endpoints:
        assert item["name"] in astock_data.ENDPOINTS
        assert callable(astock_data.get_endpoint(item["name"])), item["name"]


def test_every_public_upstream_function_is_registered():
    public_funcs = {
        name for name, obj in vars(api).items()
        if inspect.isfunction(obj) and obj.__module__ == api.__name__ and not name.startswith("_")
    }
    assert public_funcs <= set(astock_data.ENDPOINTS)
    # 之前容易漏注册的几类：涨停四池、期权、备胎
    for name in ("em_zt_pool", "em_zb_pool", "em_dt_pool", "em_yzt_pool",
                 "sina_option_codes", "sina_option_tquote", "sina_option_greeks",
                 "announcements_backup", "dragon_tiger_backup", "fund_flow_backup",
                 "block_trade_tdx", "sse_daily_kline"):
        assert name in astock_data.ENDPOINTS
        assert callable(astock_data.get_endpoint(name))


def test_api_module_contains_full_upstream_implementation():
    funcs = [name for name, obj in vars(api).items()
             if inspect.isfunction(obj) and obj.__module__ == api.__name__]
    assert len(funcs) >= 200
    for name in ("tencent_quote", "tencent_kline", "market_snapshot", "ths_kline",
                 "eastmoney_reports", "chip_distribution", "nbs_data", "fund_rank",
                 "futures_kline", "full_valuation"):
        assert name in funcs


def test_endpoint_dispatch_and_unknown_endpoint():
    assert callable(astock_data.get_endpoint("norm_ticker"))
    assert astock_data.call_endpoint("norm_ticker", "SH600519") == "600519"
    with pytest.raises(KeyError):
        astock_data.call_endpoint("nonexistent_endpoint")


def test_offline_helper_functions():
    assert api.get_prefix("600519") == "sh"
    assert api.get_prefix("000001") == "sz"
    assert api.get_prefix("920021") == "bj"
    assert api.calc_peg(30, 0.3) == 1.0
    assert api.forward_pe(30, 3) == 10.0


def test_provider_implements_base_interface():
    provider = astock_data.get_astock_data_provider()
    assert isinstance(provider, BaseStockDataProvider)
    assert provider.provider_name == "AStockData"
    assert len(provider.list_endpoints()) == len(astock_data.list_endpoints())
    for method in ("connect", "get_stock_basic_info", "get_stock_quotes",
                   "get_historical_data", "get_financial_data", "get_stock_news"):
        assert hasattr(provider, method)
    assert callable(provider.get_stock_data_sync)
    assert callable(provider.call_endpoint)


def test_provider_normalizes_quotes_without_network(monkeypatch):
    provider = astock_data.get_astock_data_provider()
    monkeypatch.setattr(api, "tencent_quote", lambda codes: {
        codes[0]: {"code": codes[0], "name": "测试", "price": 10.5,
                   "last_close": 10.0, "open": 10.0, "high": 11.0, "low": 9.8,
                   "change_pct": 5.0, "change_amt": 0.5, "amount_wan": 1234.0,
                   "pe_ttm": 20.0, "pb": 3.0, "is_stale": False}
    })
    import asyncio
    quote = asyncio.run(provider.get_stock_quotes("600519"))
    assert quote["close"] == 10.5
    assert quote["name"] == "测试"
    assert quote["data_source"] == "astockdata"


def test_data_source_registry_and_manager():
    assert ChinaDataSource.ASTOCK_DATA.value == DataSourceCode.ASTOCK_DATA
    info = DATA_SOURCE_REGISTRY[DataSourceCode.ASTOCK_DATA]
    assert info.is_free and not info.requires_api_key
    assert "a_shares" in info.supported_markets

    manager = DataSourceManager()
    assert ChinaDataSource.ASTOCK_DATA in manager.available_sources
    order = manager._get_data_source_priority_order("600519")
    assert order[0] == ChinaDataSource.ASTOCK_DATA


def test_dragon_tiger_backup_normalizes_date_and_handles_null(monkeypatch):
    """上游 v3.11.2 缺陷：8 位日期 + fileContents=null 会让备用源崩溃。"""
    import json
    import urllib.request

    class _Resp:
        def __init__(self, payload):
            self.payload = payload

        def read(self):
            return self.payload

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

    seen = []

    def fake_urlopen(req, timeout=15):
        url = req.full_url
        seen.append(url)
        if "szse.cn" in url:
            return _Resp(json.dumps([{"data": [
                {"zqdm": "000001", "zqjc": "平安银行", "cjje": "1", "plyy": "测试"}
            ]}]).encode())
        return _Resp(b'cb({"fileContents": null})')

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    out = api.dragon_tiger_backup("20261218")
    assert out["date"] == "2026-12-18"
    assert out["sse_raw"] == ""
    assert out["szse"][0]["code"] == "000001"
    assert any("dateTx=2026-12-18" in url for url in seen)


def test_dataframe_standardization_of_upstream_kline(monkeypatch):
    manager = DataSourceManager()
    df = pd.DataFrame({
        "date": ["2026-12-17", "2026-12-18"],
        "open": [10.0, 11.0], "high": [11.0, 12.0],
        "low": [9.0, 10.0], "close": [10.5, 11.5],
        "volume": [100, 120], "amount": [1050.0, 1380.0],
    })
    monkeypatch.setattr(manager, "_get_astock_dataframe", lambda *a, **k: manager._standardize_dataframe(df))
    out = manager._get_astock_dataframe("600519")
    assert "vol" in out.columns and "pct_change" in out.columns
    assert len(out) == 2
