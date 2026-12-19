"""
AStockDataProvider — 把 a-stock-data 的 106 个端点（124 个公开函数）接入统一数据源体系

设计要点：
- 继承 BaseStockDataProvider，实现 manager 所需的标准方法；
- 上游函数全部是同步 I/O，这里用 asyncio.to_thread 包装成异步，避免阻塞事件循环；
- 除标准方法外，仍可通过 call_endpoint() 调用任意端点（全部 106 个）。
"""
from __future__ import annotations

import asyncio
import threading
from datetime import date, datetime
from typing import Any, Dict, List, Optional, Union

import pandas as pd

from ...base_provider import BaseStockDataProvider
from . import api as _api
from . import call_endpoint as _call_endpoint
from . import list_endpoints as _list_endpoints
from .endpoints import ENDPOINT_REGISTRY

_PROVIDER_NAME = "AStockData"
_PROVIDER_LOCK = threading.Lock()
_PROVIDER_INSTANCE: "AStockDataProvider | None" = None

_PERIOD_MAP = {
    "daily": "day", "day": "day", "1d": "day",
    "weekly": "week", "week": "week", "1w": "week",
    "monthly": "month", "month": "month", "1m": "month",
    "m1": "m1", "m5": "m5", "m15": "m15", "m30": "m30", "m60": "m60",
}


class AStockDataProvider(BaseStockDataProvider):
    """a-stock-data 数据源提供器（腾讯 / 交易所官方优先，东财仅独有数据）。"""

    def __init__(self):
        super().__init__(_PROVIDER_NAME)
        self.endpoints = ENDPOINT_REGISTRY

    # ==================== 连接管理 ====================

    async def connect(self) -> bool:
        """无需注册/API Key；校验依赖后即视为可用。"""
        try:
            self.connected = bool(_api.pd and _api.requests)
            self.logger.info(f"✅ a-stock-data 数据源已就绪（{len(ENDPOINT_REGISTRY)} 个可调用端点，零鉴权）")
        except Exception as exc:
            self.logger.warning(f"⚠️ a-stock-data 初始化异常: {exc}")
            self.connected = False
        return self.connected

    # ==================== 标准接口 ====================

    async def get_stock_basic_info(self, symbol: str = None) -> Optional[Union[Dict, List[Dict]]]:
        if symbol:
            return await asyncio.to_thread(self.get_stock_info_sync, symbol)
        snap = await asyncio.to_thread(_api.market_snapshot, "all")
        return snap.to_dict("records") if isinstance(snap, pd.DataFrame) else snap

    async def get_stock_quotes(self, symbol: str) -> Optional[Dict[str, Any]]:
        quotes = await asyncio.to_thread(_api.tencent_quote, [symbol])
        raw = quotes.get(symbol) or {}
        if not raw:
            return None
        return self.standardize_quotes(raw)

    async def get_historical_data(self, symbol, start_date, end_date=None) -> Optional[pd.DataFrame]:
        return await asyncio.to_thread(
            self.get_stock_data_sync, symbol, start_date, end_date, "daily"
        )

    async def get_stock_list(self, market: str = None) -> Optional[List[Dict[str, Any]]]:
        snap = await asyncio.to_thread(_api.market_snapshot, "all")
        if not isinstance(snap, pd.DataFrame):
            return None
        records = snap.to_dict("records")
        if market and market.upper() in ("SH", "SZ", "BJ"):
            prefix = market.lower()
            records = [r for r in records if str(r.get("code", "")).startswith(prefix)]
        return records

    async def get_financial_data(self, symbol: str, report_type: str = "annual") -> Optional[Dict[str, Any]]:
        return await asyncio.to_thread(self.get_financial_data_sync, symbol, report_type)

    async def get_stock_news(self, symbol: str = None, hours_back: int = 24, limit: int = 20) -> List[Dict[str, Any]]:
        news = await asyncio.to_thread(_api.eastmoney_stock_news, symbol or "", page_size=limit)
        return news or []

    # ==================== 同步接口（供 DataSourceManager 直接调用） ====================

    def get_stock_data_sync(self, symbol, start_date=None, end_date=None, period="daily") -> pd.DataFrame:
        """行情 K 线：腾讯为主，北交所/腾讯失败时降级同花顺。"""
        p = _PERIOD_MAP.get(str(period).lower(), "day")
        start = self._date_str(start_date)
        end = self._date_str(end_date)
        errors = []
        for func in (_api.tencent_kline, _api.ths_kline):
            try:
                df = func(symbol, period=p, adjust="qfq" if p in ("day", "week", "month") else None,
                          start=start, end=end, count=320)
                if df is not None and not df.empty:
                    return df
            except Exception as exc:
                errors.append(f"{func.__name__}: {exc}")
        self.logger.warning(f"⚠️ a-stock-data K 线失败 {symbol}: {errors}")
        return pd.DataFrame()

    # 兼容 manager 中 provider.get_stock_data / get_daily_data 的调用方式
    def get_stock_data(self, symbol, start_date=None, end_date=None, period="daily") -> pd.DataFrame:
        return self.get_stock_data_sync(symbol, start_date, end_date, period)

    def get_daily_data(self, symbol, start_date=None, end_date=None) -> pd.DataFrame:
        return self.get_stock_data_sync(symbol, start_date, end_date, "daily")

    def get_historical_data_sync(self, symbol, start_date, end_date=None) -> pd.DataFrame:
        return self.get_stock_data_sync(symbol, start_date, end_date, "daily")

    def get_stock_info_sync(self, symbol: str) -> Dict[str, Any]:
        """基础信息 = 东财基本面 + 腾讯实时快照。"""
        info: Dict[str, Any] = {"symbol": symbol, "source": "astock_data"}
        try:
            info.update(_api.eastmoney_stock_info(symbol) or {})
        except Exception as exc:
            self.logger.debug(f"eastmoney_stock_info 失败: {exc}")
        try:
            q = (_api.tencent_quote([symbol]) or {}).get(symbol, {})
            info.setdefault("name", q.get("name"))
            info.update({
                "price": q.get("price"), "pe_ttm": q.get("pe_ttm"),
                "pb": q.get("pb"), "mcap_yi": q.get("mcap_yi"),
                "turnover_pct": q.get("turnover_pct"),
                "is_stale": q.get("is_stale", False),
            })
        except Exception as exc:
            self.logger.debug(f"tencent_quote 失败: {exc}")
        return self.standardize_basic_info(info)

    def get_financial_data_sync(self, symbol: str, report_type: str = "annual") -> Dict[str, Any]:
        """财务 = 新浪三表 + 东财估值/基本信息。"""
        result: Dict[str, Any] = {"symbol": symbol, "source": "astock_data"}
        try:
            result["income"] = _api.sina_financial_report(symbol, "lrb", num=8)
            result["balance"] = _api.sina_financial_report(symbol, "fzb", num=8)
            result["cashflow"] = _api.sina_financial_report(symbol, "llb", num=8)
        except Exception as exc:
            self.logger.debug(f"新浪财报三表失败: {exc}")
        try:
            result["profile"] = _api.eastmoney_stock_info(symbol) or {}
        except Exception as exc:
            self.logger.debug(f"eastmoney_stock_info 失败: {exc}")
        return result

    def get_news_sync(self, symbol: str = None, limit: int = 20) -> List[Dict[str, Any]]:
        try:
            return _api.eastmoney_stock_news(symbol or "", page_size=limit) or []
        except Exception as exc:
            self.logger.debug(f"个股新闻失败: {exc}")
            try:
                return _api.cls_telegraph(page_size=limit) or []
            except Exception:
                return []

    # ==================== 端点透传 ====================

    def call_endpoint(self, name: str, *args, **kwargs):
        """调用 a-stock-data 全部端点中的任意一个（同步）。"""
        return _call_endpoint(name, *args, **kwargs)

    def list_endpoints(self) -> List[Dict[str, str]]:
        return _list_endpoints()

    # ==================== 基类钩子 ====================

    def _determine_market_info(self, raw_data: Dict[str, Any]) -> Dict[str, Any]:
        code = str(raw_data.get("code", raw_data.get("symbol", "")))
        try:
            prefix = _api.get_prefix(code)
        except Exception:
            prefix = ""
        exchange = {"sh": "SSE", "sz": "SZSE", "bj": "BSE"}.get(prefix, "UNKNOWN")
        return {
            "market": "CN", "exchange": exchange,
            "exchange_name": {"sh": "上海证券交易所", "sz": "深圳证券交易所",
                              "bj": "北京证券交易所"}.get(prefix, "未知交易所"),
            "currency": "CNY", "timezone": "Asia/Shanghai",
        }

    def standardize_basic_info(self, raw_data: Dict[str, Any]) -> Dict[str, Any]:
        out = super().standardize_basic_info(raw_data)
        for key in ("price", "pe_ttm", "pb", "mcap_yi", "turnover_pct", "is_stale"):
            if key in raw_data:
                out[key] = raw_data[key]
        return out

    def standardize_quotes(self, raw_data: Dict[str, Any]) -> Dict[str, Any]:
        mapped = {
            "symbol": raw_data.get("code") or raw_data.get("symbol"),
            "close": raw_data.get("price"),
            "open": raw_data.get("open"), "high": raw_data.get("high"), "low": raw_data.get("low"),
            "pre_close": raw_data.get("last_close"), "pct_chg": raw_data.get("change_pct"),
            "change": raw_data.get("change_amt"), "volume": raw_data.get("volume"),
            "amount": raw_data.get("amount_wan"), "trade_date": _now_date(),
        }
        out = super().standardize_quotes(mapped)
        for key in ("name", "pe_ttm", "pb", "mcap_yi", "turnover_pct", "is_stale"):
            if key in raw_data:
                out[key] = raw_data[key]
        return out

    @staticmethod
    def _date_str(value) -> Optional[str]:
        if value is None or value == "":
            return None
        if isinstance(value, (date, datetime)):
            return value.strftime("%Y-%m-%d")
        text = str(value)
        if len(text) == 8 and text.isdigit():
            return f"{text[:4]}-{text[4:6]}-{text[6:]}"
        return text


def _now_date() -> str:
    return datetime.now().strftime("%Y-%m-%d")


def get_astock_data_provider() -> AStockDataProvider:
    """全局单例（线程安全）。"""
    global _PROVIDER_INSTANCE
    if _PROVIDER_INSTANCE is None:
        with _PROVIDER_LOCK:
            if _PROVIDER_INSTANCE is None:
                _PROVIDER_INSTANCE = AStockDataProvider()
    return _PROVIDER_INSTANCE
