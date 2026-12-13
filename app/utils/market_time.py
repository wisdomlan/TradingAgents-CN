"""
市场时间与证券代码工具

统一处理 A 股场景下的日期格式（YYYY-MM-DD / YYYYMMDD / date / datetime）
以及 6 位代码与 Tushare ts_code（000001.SZ）之间的转换。

这些函数刻意保持纯函数、无数据库依赖，便于在服务层与测试中复用。
"""
from __future__ import annotations

import re
from datetime import date, datetime
from typing import Optional, Tuple

_DATE_RE = re.compile(r"^(\d{4})[-/]?(\d{2})[-/]?(\d{2})")

# 交易所后缀
SH_EXCHANGES = ("SSE",)
SZ_EXCHANGES = ("SZSE",)
BJ_EXCHANGES = ("BSE",)


def normalize_trade_date(value) -> Optional[str]:
    """把各种日期表示统一为 YYYY-MM-DD。

    支持:
        - "20240105" / "2024-01-05" / "2024/01/05" / "2024-01-05 15:00:00"
        - datetime.date / datetime.datetime / pandas.Timestamp（任何带 strftime 的对象）

    无法识别时返回 None。
    """
    if value is None:
        return None

    if isinstance(value, str):
        s = value.strip()
        if not s:
            return None
        match = _DATE_RE.match(s)
        if match:
            return f"{match.group(1)}-{match.group(2)}-{match.group(3)}"
        # 纯 8 位数字（YYYYMMDD）已被上面的正则覆盖；其它格式视为无法识别
        return None

    if isinstance(value, (datetime, date)):
        return value.strftime("%Y-%m-%d")

    # pandas.Timestamp / numpy.datetime64 等
    if hasattr(value, "strftime"):
        try:
            return value.strftime("%Y-%m-%d")
        except Exception:
            return None

    return None


def to_compact_date(value) -> Optional[str]:
    """转换为 YYYYMMDD（Tushare 接口常用格式）。"""
    normalized = normalize_trade_date(value)
    if normalized is None:
        return None
    return normalized.replace("-", "")


def to_ts_code(symbol: str) -> str:
    """6 位代码转 Tushare ts_code；已带后缀的原样返回。

    >>> to_ts_code("600000")
    '600000.SH'
    >>> to_ts_code("000001")
    '000001.SZ'
    >>> to_ts_code("000001.SZ")
    '000001.SZ'
    """
    s = str(symbol or "").strip().upper()
    if not s:
        return s
    if "." in s:
        return s
    code = s.zfill(6)
    if code.startswith(("6", "9")):
        return f"{code}.SH"
    if code.startswith(("4", "8")):
        return f"{code}.BJ"
    return f"{code}.SZ"


def split_ts_code(ts_code: str) -> Tuple[str, str]:
    """拆分 ts_code 为 (6 位代码, 交易所后缀)。

    >>> split_ts_code("600000.SH")
    ('600000', 'SH')
    """
    s = str(ts_code or "").strip().upper()
    if "." in s:
        code, suffix = s.split(".", 1)
        return code.zfill(6), suffix
    return s.zfill(6), ""


def exchange_of_symbol(symbol: str) -> str:
    """返回交易所代码（SSE/SZSE/BSE）。"""
    _, suffix = split_ts_code(to_ts_code(symbol))
    return {"SH": "SSE", "SZ": "SZSE", "BJ": "BSE"}.get(suffix, "SZSE")
