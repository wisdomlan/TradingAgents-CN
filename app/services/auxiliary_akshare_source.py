#!/usr/bin/env python3
"""
AKShare 辅助行情适配层

把 AKShare 各接口的输出统一转换成与 Tushare 同名的列，
这样 app/services/market_auxiliary_service.py 里的文档构造器可以原样复用。

每个 fetch 函数返回 SourceResult:
    df      pandas.DataFrame（Tushare 列名，可能为空）
    failed  失败的代码列表
    errors  错误信息列表（最多保留若干条）

设计要点：
- 优先使用新浪系接口（_sina），东方财富系（_em）共用 push2 行情服务器，容易触发 IP 限流。
- 单个代码失败不影响其它代码。
- 这里只做「取数 + 列名对齐」，落库仍由 market_auxiliary_service 负责。
"""
from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass, field
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

import pandas as pd

from app.utils.market_time import normalize_trade_date, to_compact_date

logger = logging.getLogger(__name__)

# 国债逆回购常用代码（沪市 20400x / 深市 1318xx）
REPO_CODES = ["204001", "204002", "204003", "204004", "204007", "131810"]

# 单次同步最多处理的标的数量，避免一次请求打满接口
MAX_QUOTE_CODES = 50
MAX_MARGIN_DAYS = 30


@dataclass
class SourceResult:
    df: pd.DataFrame = field(default_factory=lambda: pd.DataFrame())
    failed: List[str] = field(default_factory=list)
    errors: List[str] = field(default_factory=list)

    @property
    def empty(self) -> bool:
        return self.df is None or self.df.empty


def _ak():
    import akshare as ak

    return ak


# ------------------------------------------------------------------ #
# 代码 / 日期转换
# ------------------------------------------------------------------ #
def to_sina_symbol(ts_code: str) -> str:
    """000001.SH -> sh000001；已带前缀的原样返回。"""
    s = str(ts_code or "").strip()
    if "." in s:
        num, suffix = s.split(".", 1)
        prefix = {"SH": "sh", "SZ": "sz", "BJ": "bj"}.get(suffix.upper(), "sh")
        return f"{prefix}{num.zfill(6)}"
    if len(s) > 2 and s[:2].lower() in {"sh", "sz", "bj"}:
        return s.lower()
    return s.zfill(6)


def from_sina_symbol(symbol: str) -> Optional[str]:
    """sh510050 -> 510050.SH。"""
    s = str(symbol or "").strip().lower()
    if len(s) > 2 and s[:2] in {"sh", "sz", "bj"}:
        return f"{s[2:].zfill(6)}.{s[:2].upper()}"
    if s.isdigit():
        return s.zfill(6)
    return None


def _date_col(series: pd.Series) -> pd.Series:
    return series.map(normalize_trade_date)


def _filter_range(df: pd.DataFrame, start: Optional[str], end: Optional[str]) -> pd.DataFrame:
    """按 trade_date（YYYYMMDD）区间过滤。"""
    if df is None or df.empty or "trade_date" not in df.columns:
        return df
    s = to_compact_date(start) if start else None
    e = to_compact_date(end) if end else None
    result = df
    if s:
        result = result[result["trade_date"] >= s]
    if e:
        result = result[result["trade_date"] <= e]
    return result


def _ohlc_frame(
    raw: pd.DataFrame,
    ts_code: str,
    mapping: Dict[str, str],
    date_field: str,
) -> pd.DataFrame:
    """把 AKShare 的 OHLC 表转换并补齐 Tushare 需要的派生列。"""
    if raw is None or raw.empty:
        return pd.DataFrame()
    df = raw.rename(columns=mapping).copy()
    if date_field not in df.columns:
        return pd.DataFrame()
    df["ts_code"] = ts_code
    df["trade_date"] = _date_col(df[date_field])
    df = df.dropna(subset=["trade_date"])
    for col in ("open", "high", "low", "close", "vol", "amount"):
        if col not in df.columns:
            df[col] = None
    df = df.sort_values("trade_date")
    df["pre_close"] = df["close"].shift(1)
    df["change"] = df["close"] - df["pre_close"]
    df["pct_chg"] = (df["change"] / df["pre_close"] * 100).round(4)
    return df


# ------------------------------------------------------------------ #
# 指数行情
# ------------------------------------------------------------------ #
async def index_quotes(
    index_codes: Sequence[str], start_date: Optional[str], end_date: Optional[str]
) -> SourceResult:
    ak = _ak()
    result = SourceResult()
    frames: List[pd.DataFrame] = []
    for code in index_codes:
        try:
            raw = await asyncio.to_thread(ak.index_zh_daily_sina, symbol=to_sina_symbol(code))
            df = _ohlc_frame(
                raw, code, {"date": "trade_date", "volume": "vol"}, "trade_date"
            )
            df = _filter_range(df, start_date, end_date)
            if not df.empty:
                frames.append(df)
        except Exception as e:  # noqa: BLE001
            logger.debug(f"AKShare 指数 {code} 同步失败: {e}")
            result.failed.append(code)
            result.errors.append(f"{code}: {e}")

    if frames:
        result.df = pd.concat(frames, ignore_index=True)
    return result


# ------------------------------------------------------------------ #
# 概念板块 / 成分股
# ------------------------------------------------------------------ #
async def concepts() -> SourceResult:
    ak = _ak()
    raw = await asyncio.to_thread(ak.stock_board_concept_name_ths)
    if raw is None or raw.empty:
        return SourceResult()
    df = raw.rename(columns={"code": "code", "name": "name"}).copy()
    df["source_detail"] = "akshare.ths_index"
    return SourceResult(df=df)


async def concept_members(
    concepts: Sequence[Dict[str, Any]], trade_date: str, limit: int = 200
) -> SourceResult:
    """concepts: [{concept_code, name}]，AKShare 用板块名称查询成分股。"""
    ak = _ak()
    result = SourceResult()
    frames: List[pd.DataFrame] = []
    for item in list(concepts)[:limit]:
        code = item.get("concept_code")
        name = item.get("name")
        if not name:
            continue
        try:
            raw = await asyncio.to_thread(ak.stock_board_concept_cons_em, symbol=name)
            if raw is None or raw.empty:
                continue
            part = pd.DataFrame(
                {
                    "concept_code": code,
                    "con_code": raw.get("代码"),
                    "name": raw.get("名称"),
                }
            )
            part["trade_date"] = trade_date
            frames.append(part)
        except Exception as e:  # noqa: BLE001
            logger.debug(f"AKShare 概念 {code}/{name} 成分同步失败: {e}")
            result.failed.append(str(code))
            result.errors.append(f"{code}: {e}")

    if frames:
        result.df = pd.concat(frames, ignore_index=True)
    return result


# ------------------------------------------------------------------ #
# 两融
# ------------------------------------------------------------------ #
def _margin_sse_df(raw: pd.DataFrame) -> pd.DataFrame:
    if raw is None or raw.empty:
        return pd.DataFrame()
    df = raw.rename(
        columns={
            "信用交易日期": "trade_date",
            "融资余额": "rzye",
            "融资买入额": "rzmre",
            "融券余量": "rqmcl",
            "融券余量金额": "rqye",
            "融资融券余额": "rzrqye",
        }
    ).copy()
    df["trade_date"] = _date_col(df["trade_date"])
    df["exchange_id"] = "SSE"
    return df.dropna(subset=["trade_date"])


def _margin_szse_df(raw: pd.DataFrame, trade_date: str) -> pd.DataFrame:
    if raw is None or raw.empty:
        return pd.DataFrame()
    df = raw.rename(
        columns={
            "融资余额": "rzye",
            "融资买入额": "rzmre",
            "融券卖出量": "rqmcl",
            "融券余额": "rqye",
            "融资融券余额": "rzrqye",
        }
    ).copy()
    df["trade_date"] = trade_date
    df["exchange_id"] = "SZSE"
    return df


async def margin(start_date: Optional[str], end_date: Optional[str]) -> SourceResult:
    ak = _ak()
    result = SourceResult()
    start = to_compact_date(start_date) or "20100331"
    end = to_compact_date(end_date) or to_compact_date(normalize_trade_date(None)) or ""

    frames: List[pd.DataFrame] = []
    sse = pd.DataFrame()
    try:
        raw = await asyncio.to_thread(ak.stock_margin_sse, start_date=start, end_date=end)
        sse = _margin_sse_df(raw)
        if not sse.empty:
            frames.append(sse)
    except Exception as e:  # noqa: BLE001
        logger.debug(f"AKShare 沪市两融同步失败: {e}")
        result.errors.append(f"SSE: {e}")

    # 深市接口按单日查询，只用沪市返回的交易日回查，避免无意义的循环
    days = list(sse["trade_date"].dropna().unique())[-MAX_MARGIN_DAYS:] if not sse.empty else [end]
    for day in days:
        try:
            raw = await asyncio.to_thread(ak.stock_margin_szse, date=to_compact_date(day))
            szse = _margin_szse_df(raw, day)
            if not szse.empty:
                frames.append(szse)
        except Exception as e:  # noqa: BLE001
            logger.debug(f"AKShare 深市两融 {day} 同步失败: {e}")
            result.errors.append(f"SZSE {day}: {e}")

    if frames:
        result.df = pd.concat(frames, ignore_index=True)
    return result


async def margin_detail(start_date: Optional[str], end_date: Optional[str]) -> SourceResult:
    ak = _ak()
    result = SourceResult()
    start = to_compact_date(start_date) or "20100331"
    end = to_compact_date(end_date) or ""

    days: List[str] = []
    try:
        raw = await asyncio.to_thread(ak.stock_margin_sse, start_date=start, end_date=end)
        sse = _margin_sse_df(raw)
        days = list(sse["trade_date"].dropna().unique())[-MAX_MARGIN_DAYS:]
    except Exception as e:  # noqa: BLE001
        result.errors.append(f"SSE 日历: {e}")

    frames: List[pd.DataFrame] = []
    for day in days:
        compact = to_compact_date(day)
        for exchange, fn, suffix in (
            ("SSE", ak.stock_margin_detail_sse, "SH"),
            ("SZSE", ak.stock_margin_detail_szse, "SZ"),
        ):
            try:
                raw = await asyncio.to_thread(fn, date=compact)
                if raw is None or raw.empty:
                    continue
                code_col = "标的证券代码" if "标的证券代码" in raw.columns else "证券代码"
                name_col = "标的证券简称" if "标的证券简称" in raw.columns else "证券简称"
                part = pd.DataFrame(
                    {
                        "ts_code": raw[code_col].astype(str).str.zfill(6) + f".{suffix}",
                        "trade_date": day,
                        "name": raw.get(name_col),
                        "rzye": raw.get("融资余额"),
                        "rqye": raw.get("融券余额"),
                        "rzrqye": raw.get("融资融券余额"),
                        "rzmre": raw.get("融资买入额"),
                    }
                )
                frames.append(part)
            except Exception as e:  # noqa: BLE001
                logger.debug(f"AKShare 两融明细 {exchange} {day} 失败: {e}")
                result.errors.append(f"{exchange} {day}: {e}")

    if frames:
        result.df = pd.concat(frames, ignore_index=True)
    return result


# ------------------------------------------------------------------ #
# 北向资金
# ------------------------------------------------------------------ #
async def northbound(start_date: Optional[str], end_date: Optional[str]) -> SourceResult:
    ak = _ak()
    result = SourceResult()
    mapping = {
        "北向资金": "north_money",
        "南向资金": "south_money",
        "沪股通": "hgt",
        "深股通": "sgt",
    }
    merged: Optional[pd.DataFrame] = None
    for symbol, column in mapping.items():
        try:
            raw = await asyncio.to_thread(ak.stock_hsgt_hist_em, symbol=symbol)
            if raw is None or raw.empty:
                continue
            part = pd.DataFrame(
                {
                    "trade_date": _date_col(raw["日期"]),
                    column: pd.to_numeric(raw.get("当日成交净买额"), errors="coerce"),
                }
            ).dropna(subset=["trade_date"])
            merged = part if merged is None else merged.merge(part, on="trade_date", how="outer")
        except Exception as e:  # noqa: BLE001
            logger.debug(f"AKShare 北向资金 {symbol} 同步失败: {e}")
            result.errors.append(f"{symbol}: {e}")

    if merged is not None:
        merged["trade_date"] = merged["trade_date"].map(to_compact_date)
        result.df = _filter_range(merged, start_date, end_date)
    return result


# ------------------------------------------------------------------ #
# ETF
# ------------------------------------------------------------------ #
async def etf_basics() -> SourceResult:
    ak = _ak()
    raw = await asyncio.to_thread(ak.fund_etf_category_sina, symbol="ETF基金")
    if raw is None or raw.empty:
        return SourceResult()

    fund_type: Dict[str, str] = {}
    try:
        names = await asyncio.to_thread(ak.fund_name_em)
        if names is not None and not names.empty:
            fund_type = dict(
                zip(names["基金代码"].astype(str).str.zfill(6), names["基金类型"])
            )
    except Exception as e:  # noqa: BLE001
        logger.debug(f"AKShare 基金类型获取失败（忽略）: {e}")

    rows = []
    for _, row in raw.iterrows():
        ts_code = from_sina_symbol(row.get("代码"))
        if not ts_code:
            continue
        symbol = ts_code.split(".")[0]
        rows.append(
            {
                "ts_code": ts_code,
                "name": row.get("名称"),
                "fund_type": fund_type.get(symbol),
                "status": "L",
            }
        )
    return SourceResult(df=pd.DataFrame(rows))


async def etf_quotes(
    etf_codes: Sequence[str], start_date: Optional[str], end_date: Optional[str]
) -> SourceResult:
    ak = _ak()
    result = SourceResult()
    frames: List[pd.DataFrame] = []
    for code in list(etf_codes)[:MAX_QUOTE_CODES]:
        try:
            raw = await asyncio.to_thread(ak.fund_etf_hist_sina, symbol=to_sina_symbol(code))
            df = _ohlc_frame(
                raw,
                code,
                {
                    "date": "trade_date",
                    "prevclose": "pre_close",
                    "volume": "vol",
                },
                "trade_date",
            )
            df = _filter_range(df, start_date, end_date)
            if not df.empty:
                frames.append(df)
        except Exception as e:  # noqa: BLE001
            logger.debug(f"AKShare ETF {code} 行情失败: {e}")
            result.failed.append(code)
            result.errors.append(f"{code}: {e}")

    if frames:
        result.df = pd.concat(frames, ignore_index=True)
    return result


# ------------------------------------------------------------------ #
# 可转债
# ------------------------------------------------------------------ #
async def convertible_basics() -> SourceResult:
    ak = _ak()
    raw = await asyncio.to_thread(ak.bond_cb_realtime_sina)
    if raw is None or raw.empty:
        return SourceResult()
    rows = []
    for _, row in raw.iterrows():
        ts_code = from_sina_symbol(row.get("symbol"))
        if not ts_code:
            continue
        rows.append(
            {
                "ts_code": ts_code,
                "bond_short_name": row.get("name"),
            }
        )
    return SourceResult(df=pd.DataFrame(rows))


async def convertible_quotes(
    cb_codes: Sequence[str], start_date: Optional[str], end_date: Optional[str]
) -> SourceResult:
    ak = _ak()
    result = SourceResult()
    frames: List[pd.DataFrame] = []
    for code in list(cb_codes)[:MAX_QUOTE_CODES]:
        try:
            raw = await asyncio.to_thread(ak.bond_cb_daily_sina, symbol=to_sina_symbol(code))
            df = _ohlc_frame(
                raw, code, {"date": "trade_date", "volume": "vol"}, "trade_date"
            )
            df = _filter_range(df, start_date, end_date)
            if not df.empty:
                frames.append(df)
        except Exception as e:  # noqa: BLE001
            logger.debug(f"AKShare 可转债 {code} 行情失败: {e}")
            result.failed.append(code)
            result.errors.append(f"{code}: {e}")

    if frames:
        result.df = pd.concat(frames, ignore_index=True)
    return result


# ------------------------------------------------------------------ #
# 国债逆回购
# ------------------------------------------------------------------ #
async def repo(trade_date: Optional[str]) -> SourceResult:
    ak = _ak()
    result = SourceResult()
    frames: List[pd.DataFrame] = []
    for code in REPO_CODES:
        try:
            raw = await asyncio.to_thread(ak.bond_repo_hist_em, symbol=code)
            if raw is None or raw.empty:
                continue
            df = _ohlc_frame(
                raw,
                f"{code}.SH",
                {
                    "日期": "trade_date",
                    "开盘": "open",
                    "收盘": "close",
                    "最高": "high",
                    "最低": "low",
                    "成交量": "vol",
                    "成交额": "amount",
                },
                "trade_date",
            )
            frames.append(df)
        except Exception as e:  # noqa: BLE001
            logger.debug(f"AKShare 逆回购 {code} 行情失败: {e}")
            result.failed.append(code)
            result.errors.append(f"{code}: {e}")

    if not frames:
        return result

    df = pd.concat(frames, ignore_index=True)
    target = to_compact_date(trade_date)
    if target:
        picked = df[df["trade_date"] == target]
        if not picked.empty:
            df = picked
        else:
            latest = df["trade_date"].max()
            df = df[df["trade_date"] == latest]
    result.df = df
    return result
