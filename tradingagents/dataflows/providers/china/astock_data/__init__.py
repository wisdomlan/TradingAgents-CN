"""
A股全栈数据工具包 — 16 层 / 106 端点统一入口（124 个公开函数全部可调用）

上游：https://github.com/simonlin1212/a-stock-data (V3.11.2, Apache-2.0)

本包把上游 SKILL.md 内嵌的全部 Python 实现抽取为可运行模块（api.py），
并通过 ENDPOINT_REGISTRY 暴露全部端点。所有函数保持上游签名与返回结构。

用法::

    from tradingagents.dataflows.providers.china.astock_data import (
        tencent_kline, market_snapshot, call_endpoint, list_endpoints,
    )

    df = tencent_kline("600519", start="2025-01-01", adjust="qfq")
    df = call_endpoint("fund_rank", kind="index", sort="1y", limit=10)
"""
from . import api as _api
from .endpoints import ENDPOINT_REGISTRY

API_VERSION = "3.11.2"
UPSTREAM_URL = "https://github.com/simonlin1212/a-stock-data"

# 把 api.py 的全部公开函数/常量提升到包命名空间（保持上游函数名不变）
for _name, _value in vars(_api).items():
    if not _name.startswith("_"):
        globals()[_name] = _value

# 路由表里未列出、但实际可调用的公开端点（估值公式、辅助入口等）
_EXTRA_ENDPOINTS = {
    "full_valuation": ("估值公式", "单票估值全景：前向PE/PEG/消化年数", "本地计算"),
    "forward_pe": ("估值公式", "前向PE", "本地计算"),
    "pe_digestion": ("估值公式", "PE消化时间", "本地计算"),
    "calc_peg": ("估值公式", "PEG", "本地计算"),
    "em_get": ("前置", "东财统一限流请求（防封）", "东财"),
    "eastmoney_datacenter": ("前置", "东财数据中心统一查询", "东财"),
    "em_market_code": ("前置", "代码→东财市场码", "本地"),
    "em_secid": ("前置", "代码→东财 secid", "本地"),
    "get_prefix": ("前置", "代码→市场前缀", "本地"),
    "norm_ticker": ("前置", "任意写法→纯6位代码", "本地"),
    "to_joinquant": ("前置", "转聚宽代码", "本地"),
    "cn_today": ("前置", "北京时间今天", "本地"),
    "dedup_articles": ("研报", "研报/新闻去重", "本地"),
}

# 合并为完整注册表（路由表条目优先）
ENDPOINTS = {**_EXTRA_ENDPOINTS, **ENDPOINT_REGISTRY}

__all__ = sorted(set(ENDPOINTS) | {
    "api", "ENDPOINT_REGISTRY", "ENDPOINTS", "API_VERSION", "UPSTREAM_URL",
    "get_endpoint", "list_endpoints", "call_endpoint",
    "AStockDataProvider", "get_astock_data_provider",
})


def get_endpoint(name):
    """按名称取得端点函数；未知端点抛 KeyError。"""
    func = globals().get(name)
    if not callable(func) or name not in ENDPOINTS:
        raise KeyError(f"未知的 a-stock-data 端点: {name!r}；可用 {len(ENDPOINTS)} 个，"
                       f"用 list_endpoints() 查看")
    return func


def list_endpoints():
    """列出全部可调用端点及其章节、说明、数据源。"""
    return [
        {"name": name, "section": meta[0], "description": meta[1], "source": meta[2]}
        for name, meta in sorted(ENDPOINTS.items())
    ]


def call_endpoint(name, *args, **kwargs):
    """按名称调用端点，例如 call_endpoint('tencent_kline', '600519', count=10)。"""
    return get_endpoint(name)(*args, **kwargs)


def __getattr__(name):
    """按需导入 provider，避免与 provider.py 的循环依赖。"""
    if name in ("AStockDataProvider", "get_astock_data_provider"):
        from .provider import AStockDataProvider, get_astock_data_provider
        return {"AStockDataProvider": AStockDataProvider,
                "get_astock_data_provider": get_astock_data_provider}[name]
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
