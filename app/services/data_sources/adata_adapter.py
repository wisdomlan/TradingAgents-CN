"""
AData 数据源适配器（免费开源 A 股数据源聚合库）

项目地址: https://github.com/1nchaos/adata

本适配器聚焦推荐方案中的实时行情能力：
- 实时快照使用腾讯/新浪源，避免依赖东方财富 push2
- K 线保留为可选能力，失败时由管理器自动降级到其他数据源

注意：adata 是可选依赖，未安装时不影响系统启动。
"""
from __future__ import annotations

import logging
from datetime import datetime
from typing import Dict, List, Optional

import pandas as pd

from .base import DataSourceAdapter

logger = logging.getLogger(__name__)


class ADataAdapter(DataSourceAdapter):
    """adata 免费开源 A 股数据源适配器"""

    def __init__(self):
        super().__init__()
        self._adata = None
        self._initialized = False

    @property
    def name(self) -> str:
        return "adata"

    def _get_default_priority(self) -> int:
        # 低于 Tushare/AKShare，作为实时行情的独立备用与校准源
        return 1

    def _load(self):
        if self._initialized:
            return self._adata
        self._initialized = True
        try:
            import adata  # type: ignore
            self._adata = adata
        except Exception as e:
            logger.debug(f"AData: SDK 未安装或加载失败: {e}")
            self._adata = None
        return self._adata

    def is_available(self) -> bool:
        return self._load() is not None

    def get_stock_list(self) -> Optional[pd.DataFrame]:
        adata = self._load()
        if adata is None:
            return None
        try:
            # all_code() 会串行请求百度/东方财富等多个列表接口，单轮最长约 100 秒，
            # 会阻塞 FastAPI 启动。这里优先使用 adata 自带的本地代码表，保证秒级返回；
            # 实时行情只需要代码列表，不依赖网络排名。
            df = getattr(adata.stock.info, "all_code_local", None)
            if callable(df):
                df = df()
            else:
                csv_path = adata.stock.info.all_code.__globals__.get("get_code_csv_path")
                df = (
                    pd.read_csv(csv_path(), dtype={"stock_code": str})
                    if callable(csv_path)
                    else None
                )
            if df is None or getattr(df, "empty", True):
                return None
            rename = {}
            for candidate in ("stock_code", "code", "股票代码"):
                if candidate in df.columns:
                    rename[candidate] = "symbol"
                    break
            for candidate in ("stock_name", "name", "股票简称", "股票名称"):
                if candidate in df.columns:
                    rename[candidate] = "name"
                    break
            df = df.rename(columns=rename)
            if "symbol" not in df.columns:
                return None
            df["symbol"] = df["symbol"].astype(str).str.extract(r"(\d{6})", expand=False)
            df = df.dropna(subset=["symbol"])
            if df.empty:
                return None
            self._symbols_df = df.copy()
            if "name" not in df.columns:
                df["name"] = ""
            df["ts_code"] = df["symbol"].apply(
                lambda c: f"{c}.SH" if c.startswith(("5", "6", "9")) else f"{c}.BJ" if c.startswith(("4", "8")) else f"{c}.SZ"
            )
            df["area"] = ""
            df["industry"] = ""
            df["market"] = ""
            df["list_date"] = ""
            return df[["symbol", "name", "ts_code", "area", "industry", "market", "list_date"]]
        except Exception as e:
            logger.error(f"AData: Failed to fetch stock list: {e}")
            return None

    def get_daily_basic(self, trade_date: str) -> Optional[pd.DataFrame]:
        # AData 定位为交易数据，不提供稳定的全市场估值快照
        return None

    def find_latest_trade_date(self) -> Optional[str]:
        # AData 不提供交易日历，使用今天（调度器会在非交易日跳过同步）
        return datetime.now().strftime("%Y%m%d")

    def get_realtime_quotes(self) -> Optional[Dict[str, Dict[str, Optional[float]]]]:
        """
        获取全市场实时快照。

        adata.stock.market.list_market_current() 内部使用腾讯/新浪数据源。
        """
        adata = self._load()
        if adata is None:
            return None
        try:
            codes: List[str] = []
            df = getattr(self, "_symbols_df", None)
            if df is not None and "symbol" in df.columns:
                codes = df["symbol"].tolist()
            if not codes:
                stock_df = self.get_stock_list()
                codes = stock_df["symbol"].tolist() if stock_df is not None and not stock_df.empty else []
            if not codes:
                return None
            # adata 的 list_market_current 必须传入代码列表，分批避免 URL 过长
            frames = []
            for i in range(0, len(codes), 50):
                batch = codes[i:i + 50]
                # adata 2.9.5 的腾讯简版接口在 pandas 3.x 下解析为空，直接使用
                # 其上游 HTTP 接口，避免每批额外等待重试超时。
                df = self._fetch_tencent_current(batch)
                if df is not None and not getattr(df, "empty", True):
                    frames.append(df)
            if not frames:
                return None
            df = pd.concat(frames, ignore_index=True)
            if df is None or getattr(df, "empty", True):
                return None

            def pick(row, names):
                for name in names:
                    if name in row and row[name] is not None:
                        return row[name]
                return None

            result: Dict[str, Dict[str, Optional[float]]] = {}
            for _, row in df.iterrows():
                raw_code = pick(row, ("stock_code", "code", "股票代码", "symbol", "代码"))
                if raw_code is None:
                    continue
                code = "".join(ch for ch in str(raw_code) if ch.isdigit()).zfill(6)[:6]
                if not code.isdigit() or code == "000000":
                    continue
                result[code] = {
                    "close": self._safe_float(pick(row, ("price", "最新价", "现价", "close"))),
                    "pct_chg": self._safe_float(
                        pick(row, ("change_pct", "涨跌幅", "pct_chg", "涨幅"))
                    ),
                    "amount": self._safe_float(pick(row, ("amount", "成交额"))),
                    "volume": self._safe_float(pick(row, ("volume", "成交量"))),
                    "open": self._safe_float(pick(row, ("open", "今开", "开盘"))),
                    "high": self._safe_float(pick(row, ("high", "最高"))),
                    "low": self._safe_float(pick(row, ("low", "最低"))),
                    "pre_close": self._safe_float(pick(row, ("pre_close", "昨收", "昨收价"))),
                }
            return result or None
        except Exception as e:
            logger.error(f"AData: Failed to fetch realtime quotes: {e}")
            return None

    @staticmethod
    def _fetch_tencent_current(codes: List[str]) -> Optional[pd.DataFrame]:
        """直接调用 adata 使用的腾讯简版行情接口（兼容 pandas 3.x）。"""
        try:
            import requests

            query = ",".join(
                f"s_{'sh' if c.startswith(('5', '6', '9')) else 'bj' if c.startswith(('4', '8')) else 'sz'}{c}"
                for c in codes
            )
            response = requests.get(
                f"https://qt.gtimg.cn/r=0.5979076524724433&q={query},", timeout=10
            )
            if response.status_code != 200 or not response.text:
                return None
            rows = []
            for chunk in response.text.split(";"):
                if "=" not in chunk:
                    continue
                payload = chunk.split("=", 1)[1].strip().strip('"')
                parts = payload.split("~")
                # v_s_sz000001="51~平安银行~000001~11.91~-0.05~-0.42~970232~115893~~2311.24~GP-A"
                if len(parts) < 8 or not parts[2].isdigit():
                    continue
                rows.append({
                    "stock_code": parts[2],
                    "short_name": parts[1],
                    "price": parts[3],
                    "change": parts[4],
                    "change_pct": parts[5],
                    "volume": float(parts[6] or 0) * 100,
                    "amount": float(parts[7] or 0) * 10000,
                })
            return pd.DataFrame(rows) if rows else None
        except Exception as e:
            logger.debug(f"AData: Tencent realtime fallback failed: {e}")
            return None

    def get_kline(self, code: str, period: str = "day", limit: int = 120, adj: Optional[str] = None):
        adata = self._load()
        if adata is None or period not in ("day", "week", "month"):
            return None
        try:
            k_type = {"day": 1, "week": 2, "month": 3}[period]
            df = adata.stock.market.get_market(
                stock_code=str(code).zfill(6), k_type=k_type
            )
            if df is None or getattr(df, "empty", True):
                return None
            items = []
            for _, row in df.tail(limit).iterrows():
                items.append(
                    {
                        "time": str(row.get("trade_date") or row.get("trade_time") or row.get("date") or row.get("日期") or ""),
                        "open": self._safe_float(row.get("open") or row.get("开盘")),
                        "high": self._safe_float(row.get("high") or row.get("最高")),
                        "low": self._safe_float(row.get("low") or row.get("最低")),
                        "close": self._safe_float(row.get("close") or row.get("收盘")),
                        "volume": self._safe_float(row.get("volume") or row.get("成交量")),
                        "amount": self._safe_float(row.get("amount") or row.get("成交额")),
                    }
                )
            return items or None
        except Exception as e:
            logger.error(f"AData get_kline failed: {e}")
            return None

    def get_news(self, code: str, days: int = 2, limit: int = 50, include_announcements: bool = True):
        return None

    @staticmethod
    def _safe_float(value) -> Optional[float]:
        try:
            if value is None or value == "" or value == "None":
                return None
            result = float(value)
            return result if result == result else None
        except (TypeError, ValueError):
            return None
