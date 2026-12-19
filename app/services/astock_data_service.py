"""
a-stock-data 持久化服务。

把上游 `tradingagents.dataflows.providers.china.astock_data` 的 105 个数据端点
统一落库到按 16 层数据域划分的 MongoDB 集合（见 app/core/astock_schema.py）。

核心能力
--------
- 声明式数据集注册表 `DATASETS`：每个端点 -> 目标集合 / 主键字段 / 参数字典 /
  归一化策略，并列出不落库的工具/派生端点 `NON_PERSISTED_ENDPOINTS`，
  自动校验 124 个公开端点 100% 有归属。
- `sync_dataset()`：调用上游端点（在线程池中执行阻塞 HTTP），抽取结果，
  规范化 `symbol`/`trade_date`，生成确定性 `record_key`，批量幂等 upsert。
- `query()`：按数据集 / 标的 / 日期区间查询，额外过滤条件直通 MongoDB。
- `get_status()`：集合、数据集、文档数与最近同步时间统计。
"""
from __future__ import annotations

import asyncio
import hashlib
import inspect
import json
import logging
import math
import re
from dataclasses import dataclass, field
from datetime import date as date_cls, datetime, timedelta, timezone
from typing import Any, Callable, Dict, Iterable, List, Optional, Sequence, Tuple

from app.core.astock_schema import (
    ASTOCK_COLLECTION_LAYER,
    ASTOCK_LAYER_COLLECTIONS,
    ASTOCK_COLLECTIONS,
    astock_collection_summary,
    ensure_astock_collections,
    layer_collection,
)

logger = logging.getLogger(__name__)

try:  # 上海时区
    from zoneinfo import ZoneInfo

    _SH_TZ = ZoneInfo("Asia/Shanghai")
except Exception:  # pragma: no cover
    _SH_TZ = timezone(timedelta(hours=8))


DEFAULT_DATE_FIELDS: Tuple[str, ...] = (
    "trade_date",
    "date",
    "day",
    "publishDate",
    "publish_time",
    "time",
    "datetime",
    "notice_date",
    "report_date",
    "survey_date",
    "start_date",
    "ask_time",
    "latest_notice",
    "month",
    "period",
    "年度",
    "报告期",
    "报告日",
)

DEFAULT_SYMBOL_FIELDS: Tuple[str, ...] = (
    "symbol",
    "code",
    "stockCode",
    "stock_code",
    "instrument",
    "index_code",
)


@dataclass(frozen=True)
class DatasetSpec:
    """单个 a-stock-data 数据集的落库声明。"""

    key: str
    label: str
    layer: int
    endpoint: str
    description: str = ""
    symbol_fields: Tuple[str, ...] = DEFAULT_SYMBOL_FIELDS
    date_fields: Tuple[str, ...] = DEFAULT_DATE_FIELDS
    key_fields: Tuple[str, ...] = ("symbol", "trade_date")
    defaults: Dict[str, Any] = field(default_factory=dict)
    date_style: str = "dash"  # dash=YYYY-MM-DD / compact=YYYYMMDD
    start_style: str = ""  # 空表示按调用方原样传递
    end_style: str = ""
    default_lookback_days: int = 30
    extract: str = "auto"

    @property
    def collection(self) -> str:
        return layer_collection(self.layer)


def _spec(**kwargs: Any) -> DatasetSpec:
    return DatasetSpec(**kwargs)


# --------------------------------------------------------------------------- #
# 105 个数据端点声明
# --------------------------------------------------------------------------- #
DATASETS: Dict[str, DatasetSpec] = {
    # ---------------- L1 行情 / K线 / 逐笔 / 复权因子 ----------------
    "tencent_quote": _spec(
        key="tencent_quote", label="腾讯实时行情快照", layer=1, endpoint="tencent_quote",
        description="实时价/PE/PB/市值/换手/涨跌停（{code: fields}）",
        symbol_fields=("code",), key_fields=("symbol",), extract="tencent_quote",
    ),
    "market_snapshot": _spec(
        key="market_snapshot", label="全市场实时快照", layer=1, endpoint="market_snapshot",
        description="沪深北全市场行情/估值/主力净流入快照",
        symbol_fields=("code",), key_fields=("symbol",),
    ),
    "bse_quote_backup": _spec(
        key="bse_quote_backup", label="北交所行情快照", layer=1, endpoint="bse_quote_backup",
        description="北交所全板/单票当前快照（含五档盘口）",
        symbol_fields=("code",), date_fields=("date",),
        key_fields=("symbol", "trade_date"),
    ),
    "tencent_kline": _spec(
        key="tencent_kline", label="腾讯K线", layer=1, endpoint="tencent_kline",
        description="日/周/月前后复权 + 1~60 分钟 K 线（沪深）",
        symbol_fields=("code",), date_fields=("date",),
        key_fields=("symbol", "period", "adjust", "trade_date"),
        defaults={"period": "day"},
    ),
    "ths_kline": _spec(
        key="ths_kline", label="同花顺K线", layer=1, endpoint="ths_kline",
        description="含北交所/指数/ETF/可转债的日周月与分钟 K 线",
        symbol_fields=("code",), date_fields=("date",),
        key_fields=("symbol", "period", "adjust", "trade_date"),
        defaults={"period": "day"},
    ),
    "baidu_kline_with_ma": _spec(
        key="baidu_kline_with_ma", label="百度K线(带均线)", layer=1, endpoint="baidu_kline_with_ma",
        description="日 K 线附带 MA5/MA10/MA20",
        symbol_fields=("@ctx", "code"), key_fields=("symbol", "trade_date"),
        defaults={"period": "day"}, extract="baidu_kline",
    ),
    "sse_daily_kline": _spec(
        key="sse_daily_kline", label="上交所官方日K", layer=1, endpoint="sse_daily_kline",
        description="上交所官方日 K 线备胎源",
        symbol_fields=("code",), date_fields=("date",), key_fields=("symbol", "trade_date"),
    ),
    "tdx_daily_package": _spec(
        key="tdx_daily_package", label="通达信全市场日线", layer=1, endpoint="tdx_daily_package",
        description="某交易日沪深北全部证券日线（含成交额）",
        symbol_fields=("code",), date_fields=("date",), key_fields=("symbol", "trade_date"),
    ),
    "tencent_ticks": _spec(
        key="tencent_ticks", label="腾讯分笔成交", layer=1, endpoint="tencent_ticks",
        description="最近一个交易日分笔成交（价/量/主动买卖）",
        symbol_fields=("code",), date_fields=("date",),
        key_fields=("symbol", "trade_date", "time", "seq"),
    ),
    "sina_adjust_factor": _spec(
        key="sina_adjust_factor", label="新浪复权因子", layer=1, endpoint="sina_adjust_factor",
        description="新浪 qfq/hfq 复权因子序列",
        symbol_fields=("@ctx",), date_fields=("date",),
        key_fields=("symbol", "trade_date", "kind"), defaults={"kind": "qfq"},
    ),

    # ---------------- L2 研报 / EPS 预期 / 问财 ----------------
    "eastmoney_reports": _spec(
        key="eastmoney_reports", label="东财个股研报", layer=2, endpoint="eastmoney_reports",
        description="个股研报 + 评级 + 三年 EPS 预测",
        symbol_fields=("stockCode", "code"), date_fields=("publishDate",),
        key_fields=("symbol", "infoCode", "publishDate", "title"),
    ),
    "eastmoney_industry_reports": _spec(
        key="eastmoney_industry_reports", label="东财行业研报", layer=2, endpoint="eastmoney_industry_reports",
        description="行业研报列表",
        symbol_fields=("stockCode", "code"), date_fields=("publishDate",),
        key_fields=("symbol", "infoCode", "publishDate", "title"),
        defaults={"industry_code": "*"},
    ),
    "sina_research_reports": _spec(
        key="sina_research_reports", label="新浪研报", layer=2, endpoint="sina_research_reports",
        description="研报列表：标题/类型/机构/研究员",
        symbol_fields=("@ctx",), date_fields=("date",),
        key_fields=("symbol", "report_id", "trade_date", "title"),
    ),
    "ths_eps_forecast": _spec(
        key="ths_eps_forecast", label="同花顺一致预期EPS", layer=2, endpoint="ths_eps_forecast",
        description="机构一致预期 EPS（年度/机构数/最小/均值/最大）",
        symbol_fields=("@ctx",), date_fields=("年度",),
        key_fields=("symbol", "年度"),
    ),
    "iwencai_query": _spec(
        key="iwencai_query", label="问财语义查询", layer=2, endpoint="iwencai_query",
        description="NL 语义搜索（需 IWENCAI_API_KEY）",
        symbol_fields=("symbol", "code"), key_fields=("query", "record_index"),
        extract="iwencai",
    ),
    "iwencai_search": _spec(
        key="iwencai_search", label="问财研报选股", layer=2, endpoint="iwencai_search",
        description="NL 语义搜研报/选股（需 IWENCAI_API_KEY）",
        symbol_fields=("symbol", "code"), key_fields=("query", "channel", "record_index"),
        defaults={"channel": "report"}, extract="iwencai",
    ),

    # ---------------- L3 热点 / 北向 / 概念 / 资金流 / 龙虎榜 / 解禁 / 行业 ----------------
    "ths_hot_reason": _spec(
        key="ths_hot_reason", label="同花顺强势股题材归因", layer=3, endpoint="ths_hot_reason",
        description="当日强势股 + 题材归因",
        symbol_fields=("代码", "code"), date_fields=("date",),
        key_fields=("id", "symbol", "trade_date"),
    ),
    "hsgt_realtime": _spec(
        key="hsgt_realtime", label="北向资金分钟流向", layer=3, endpoint="hsgt_realtime",
        description="沪深股通分钟级实时净流入",
        symbol_fields=(), date_fields=("time",), key_fields=("trade_date", "time"),
    ),
    "eastmoney_concept_blocks": _spec(
        key="eastmoney_concept_blocks", label="个股板块概念归属", layer=3, endpoint="eastmoney_concept_blocks",
        description="个股所属行业/概念/地域板块与涨跌幅",
        symbol_fields=("@ctx",), key_fields=("symbol", "board_code"),
        extract="concept_blocks",
    ),
    "eastmoney_fund_flow_minute": _spec(
        key="eastmoney_fund_flow_minute", label="个股资金流(分钟)", layer=3, endpoint="eastmoney_fund_flow_minute",
        description="个股分钟级主力/超大/大/中/小单净流入",
        symbol_fields=("@ctx",), date_fields=(),
        key_fields=("symbol", "trade_date", "time"),
    ),
    "stock_fund_flow_120d": _spec(
        key="stock_fund_flow_120d", label="个股资金流(120日)", layer=3, endpoint="stock_fund_flow_120d",
        description="个股 120 日日级资金流",
        symbol_fields=("@ctx",), date_fields=("date",), key_fields=("symbol", "trade_date"),
    ),
    "fund_flow_tencent": _spec(
        key="fund_flow_tencent", label="腾讯资金流", layer=3, endpoint="fund_flow_tencent",
        description="腾讯个股日级资金流备胎",
        symbol_fields=("@ctx",), date_fields=("date",), key_fields=("symbol", "trade_date"),
    ),
    "fund_flow_backup": _spec(
        key="fund_flow_backup", label="新浪资金流备胎", layer=3, endpoint="fund_flow_backup",
        description="新浪个股资金流历史备胎",
        symbol_fields=("@ctx",), date_fields=("date",), key_fields=("symbol", "trade_date"),
    ),
    "dragon_tiger_board": _spec(
        key="dragon_tiger_board", label="个股龙虎榜+席位", layer=3, endpoint="dragon_tiger_board",
        description="个股龙虎榜记录 + 买卖席位 TOP5 + 机构净额",
        symbol_fields=("@ctx",), date_fields=("date",),
        key_fields=("symbol", "trade_date", "reason", "record_type"),
        extract="dragon_tiger_board",
    ),
    "daily_dragon_tiger": _spec(
        key="daily_dragon_tiger", label="全市场龙虎榜", layer=3, endpoint="daily_dragon_tiger",
        description="全市场龙虎榜 + 净买额排名",
        symbol_fields=("code",), date_fields=("date",),
        key_fields=("symbol", "trade_date", "reason"), extract="daily_dragon_tiger",
    ),
    "dragon_tiger_backup": _spec(
        key="dragon_tiger_backup", label="交易所官方龙虎榜", layer=3, endpoint="dragon_tiger_backup",
        description="上交所+深交所官方龙虎榜备胎",
        symbol_fields=("code",), date_fields=("date",),
        key_fields=("symbol", "trade_date", "record_type", "reason", "amount"),
        extract="dragon_tiger_backup",
    ),
    "dragon_tiger_tdx": _spec(
        key="dragon_tiger_tdx", label="通达信龙虎榜席位", layer=3, endpoint="dragon_tiger_tdx",
        description="区间内每次上榜席位明细备胎",
        symbol_fields=("code",), date_fields=("date",),
        key_fields=("symbol", "trade_date", "side", "rank", "list_type", "branch"),
    ),
    "lockup_expiry": _spec(
        key="lockup_expiry", label="限售解禁日历", layer=3, endpoint="lockup_expiry",
        description="解禁历史 + 未来 90 天待解禁",
        symbol_fields=("@ctx",), date_fields=("date",),
        key_fields=("symbol", "trade_date", "_section", "type"), extract="lockup",
    ),
    "industry_comparison": _spec(
        key="industry_comparison", label="行业涨跌排名", layer=3, endpoint="industry_comparison",
        description="东财行业板块涨跌幅排名",
        symbol_fields=("code",), date_fields=(), key_fields=("trade_date", "_section", "symbol"),
        extract="industry_comparison",
    ),
    "board_fund_flow": _spec(
        key="board_fund_flow", label="板块资金流向", layer=3, endpoint="board_fund_flow",
        description="行业/概念/地域板块资金流排名",
        symbol_fields=("code",), date_fields=(),
        key_fields=("board_type", "period", "trade_date", "symbol"),
        defaults={"board_type": "industry", "period": "today"}, extract="board_fund_flow",
    ),
    "board_rank_tencent": _spec(
        key="board_rank_tencent", label="腾讯板块排行", layer=3, endpoint="board_rank_tencent",
        description="腾讯行业/概念/地域板块涨跌与资金流",
        symbol_fields=("code",), date_fields=(), key_fields=("kind", "trade_date", "symbol"),
        defaults={"kind": "industry"},
    ),
    "stock_boards_tencent": _spec(
        key="stock_boards_tencent", label="腾讯个股所属板块", layer=3, endpoint="stock_boards_tencent",
        description="个股所属地域/行业/概念板块备胎",
        symbol_fields=("code",), date_fields=(), key_fields=("symbol", "kind", "board_code"),
    ),
    "ths_hot_list": _spec(
        key="ths_hot_list", label="同花顺热榜", layer=3, endpoint="ths_hot_list",
        description="同花顺人气热榜",
        symbol_fields=("code",), date_fields=(), key_fields=("symbol", "trade_date"),
    ),
    "em_hot_rank": _spec(
        key="em_hot_rank", label="东财人气榜", layer=3, endpoint="em_hot_rank",
        description="东财人气榜排名",
        symbol_fields=("code",), date_fields=(), key_fields=("symbol", "trade_date"),
    ),
    "em_hot_concept": _spec(
        key="em_hot_concept", label="东财个股概念命中", layer=3, endpoint="em_hot_concept",
        description="个股命中的热门概念",
        symbol_fields=("@ctx",), date_fields=(), key_fields=("symbol", "trade_date", "concept"),
    ),

    # ---------------- L4 两融 / 大宗 / 股东户数 / 分红 / ETF ----------------
    "margin_trading": _spec(
        key="margin_trading", label="个股融资融券", layer=4, endpoint="margin_trading",
        description="个股融资融券明细（历史）",
        symbol_fields=("@ctx",), date_fields=("date",), key_fields=("symbol", "trade_date"),
    ),
    "margin_trading_backup": _spec(
        key="margin_trading_backup", label="交易所官方两融", layer=4, endpoint="margin_trading_backup",
        description="上交所/深交所官方两融明细备胎",
        symbol_fields=("code",), date_fields=("date",),
        key_fields=("symbol", "trade_date", "exchange"), defaults={"exchange": "SH"},
    ),
    "block_trade": _spec(
        key="block_trade", label="大宗交易", layer=4, endpoint="block_trade",
        description="个股大宗交易 + 营业部",
        symbol_fields=("@ctx",), date_fields=("date",),
        key_fields=("symbol", "trade_date", "buyer", "seller", "price"),
    ),
    "block_trade_tdx": _spec(
        key="block_trade_tdx", label="全市场大宗交易", layer=4, endpoint="block_trade_tdx",
        description="通达信全市场大宗交易备胎",
        symbol_fields=("code",), date_fields=("date",),
        key_fields=("symbol", "trade_date", "buyer", "seller", "price"),
    ),
    "holder_num_change": _spec(
        key="holder_num_change", label="股东户数变化", layer=4, endpoint="holder_num_change",
        description="个股股东户数历史变化",
        symbol_fields=("@ctx",), date_fields=("date",), key_fields=("symbol", "trade_date"),
    ),
    "dividend_history": _spec(
        key="dividend_history", label="分红送转历史", layer=4, endpoint="dividend_history",
        description="个股分红送转方案历史",
        symbol_fields=("@ctx",), date_fields=("date",),
        key_fields=("symbol", "trade_date", "plan"),
    ),
    "etf_shares": _spec(
        key="etf_shares", label="ETF份额", layer=4, endpoint="etf_shares",
        description="上交所历史份额/深交所当前份额",
        symbol_fields=("code",), date_fields=("date",),
        key_fields=("symbol", "trade_date", "exchange"), defaults={"exchange": "SH"},
    ),
    "etf_pcf": _spec(
        key="etf_pcf", label="ETF申赎清单", layer=4, endpoint="etf_pcf",
        description="ETF PCF 一篮子成分/现金替代/净值",
        symbol_fields=("etf_code",), date_fields=("trading_day",),
        key_fields=("symbol", "trade_date", "code"),
    ),

    # ---------------- L5 新闻资讯 ----------------
    "eastmoney_stock_news": _spec(
        key="eastmoney_stock_news", label="东财个股新闻", layer=5, endpoint="eastmoney_stock_news",
        description="个股新闻列表",
        symbol_fields=("@ctx",), date_fields=("time",), key_fields=("symbol", "trade_date", "title"),
    ),
    "cls_telegraph": _spec(
        key="cls_telegraph", label="财联社电报", layer=5, endpoint="cls_telegraph",
        description="财联社 7×24 电报（零 key）",
        symbol_fields=(), date_fields=("time",), key_fields=("trade_date", "title"),
    ),
    "eastmoney_global_news": _spec(
        key="eastmoney_global_news", label="东财全球资讯", layer=5, endpoint="eastmoney_global_news",
        description="东财 7×24 全球资讯",
        symbol_fields=(), date_fields=("time",), key_fields=("trade_date", "title"),
    ),
    "wallstreetcn_lives": _spec(
        key="wallstreetcn_lives", label="华尔街见闻快讯", layer=5, endpoint="wallstreetcn_lives",
        description="华尔街见闻 7×24 快讯",
        symbol_fields=(), date_fields=("time",), key_fields=("id",),
    ),
    "cctv_news": _spec(
        key="cctv_news", label="新闻联播", layer=5, endpoint="cctv_news",
        description="新闻联播条目与文字稿",
        symbol_fields=(), date_fields=("date",), key_fields=("trade_date", "title"),
    ),

    # ---------------- L6 财务 / 估值 / 基本面 / ST / 停复牌 / 申万 ----------------
    "eastmoney_stock_info": _spec(
        key="eastmoney_stock_info", label="东财个股基本面", layer=6, endpoint="eastmoney_stock_info",
        description="行业/总股本/流通股本/市值/上市日期",
        symbol_fields=("code",), date_fields=(), key_fields=("symbol",),
    ),
    "sina_financial_report": _spec(
        key="sina_financial_report", label="新浪财报三表", layer=6, endpoint="sina_financial_report",
        description="资产负债表/利润表/现金流量表（含同比）",
        symbol_fields=("@ctx",), date_fields=("报告期",),
        key_fields=("symbol", "report_type", "trade_date"), defaults={"report_type": "lrb"},
    ),
    "baostock_valuation_history": _spec(
        key="baostock_valuation_history", label="估值历史(baostock)", layer=6, endpoint="baostock_valuation_history",
        description="PE/PB/PS/PCF + 换手率 + 停牌 + ST 历史",
        symbol_fields=("code",), date_fields=("date",), key_fields=("symbol", "trade_date"),
    ),
    "baostock_stock_basic": _spec(
        key="baostock_stock_basic", label="证券基本资料(baostock)", layer=6, endpoint="baostock_stock_basic",
        description="上市日/退市日/证券类型/状态",
        symbol_fields=("code",), date_fields=("ipoDate",), key_fields=("symbol",),
    ),
    "sw_industry_history": _spec(
        key="sw_industry_history", label="申万行业变迁史", layer=6, endpoint="sw_industry_history",
        description="每只股票每次行业调整记录（消除前视偏差）",
        symbol_fields=("code",), date_fields=("start_date",),
        key_fields=("symbol", "trade_date", "industry_code"),
    ),
    "st_stock_list": _spec(
        key="st_stock_list", label="ST/*ST名单", layer=6, endpoint="st_stock_list",
        description="沪深京当日 ST/*ST 名单",
        symbol_fields=("code",), date_fields=(), key_fields=("symbol", "trade_date"),
    ),
    "suspension_list": _spec(
        key="suspension_list", label="停复牌日历", layer=6, endpoint="suspension_list",
        description="某日停牌股票、原因、预计复牌日",
        symbol_fields=("code",), date_fields=("date",), key_fields=("symbol", "trade_date"),
    ),

    # ---------------- L7 公告 ----------------
    "cninfo_announcements": _spec(
        key="cninfo_announcements", label="巨潮公告", layer=7, endpoint="cninfo_announcements",
        description="巨潮资讯公告检索",
        symbol_fields=("@ctx",), date_fields=("date",), key_fields=("symbol", "trade_date", "title"),
    ),
    "announcements_backup": _spec(
        key="announcements_backup", label="公告备胎", layer=7, endpoint="announcements_backup",
        description="交易所/新浪/东财公告备胎",
        symbol_fields=("@ctx",), date_fields=("time",), key_fields=("symbol", "trade_date", "title"),
    ),

    # ---------------- L8 涨停池 / 情绪 / 监控 / 异动 ----------------
    "em_zt_pool": _spec(
        key="em_zt_pool", label="东财涨停池", layer=8, endpoint="em_zt_pool",
        description="涨停池明细",
        symbol_fields=("code",), date_fields=(), key_fields=("symbol", "trade_date"),
        date_style="compact",
    ),
    "em_zb_pool": _spec(
        key="em_zb_pool", label="东财炸板池", layer=8, endpoint="em_zb_pool",
        description="炸板池明细",
        symbol_fields=("code",), date_fields=(), key_fields=("symbol", "trade_date"),
        date_style="compact",
    ),
    "em_dt_pool": _spec(
        key="em_dt_pool", label="东财跌停池", layer=8, endpoint="em_dt_pool",
        description="跌停池明细",
        symbol_fields=("code",), date_fields=(), key_fields=("symbol", "trade_date"),
        date_style="compact",
    ),
    "em_yzt_pool": _spec(
        key="em_yzt_pool", label="东财昨日涨停池", layer=8, endpoint="em_yzt_pool",
        description="昨日涨停池明细",
        symbol_fields=("code",), date_fields=(), key_fields=("symbol", "trade_date"),
        date_style="compact",
    ),
    "ths_limit_up_pool": _spec(
        key="ths_limit_up_pool", label="同花顺涨停揭秘", layer=8, endpoint="ths_limit_up_pool",
        description="涨停原因/板型/封板成功率",
        symbol_fields=("code",), date_fields=(), key_fields=("symbol", "trade_date"),
        date_style="compact",
    ),
    "limit_pool_cls": _spec(
        key="limit_pool_cls", label="财联社涨停池", layer=8, endpoint="limit_pool_cls",
        description="财联社涨停/炸板/跌停池备胎",
        symbol_fields=("code",), date_fields=(), key_fields=("symbol", "trade_date"),
        defaults={"kind": "up"},
    ),
    "limit_up_sentiment": _spec(
        key="limit_up_sentiment", label="涨停情绪温度计", layer=8, endpoint="limit_up_sentiment",
        description="炸板率/连板高度/连板梯队",
        symbol_fields=(), date_fields=("date",), key_fields=("trade_date",),
        date_style="compact", extract="single",
    ),
    "em_stock_monitor": _spec(
        key="em_stock_monitor", label="重点监控池", layer=8, endpoint="em_stock_monitor",
        description="风险警示/重点监控名单",
        symbol_fields=("code",), date_fields=(), key_fields=("symbol", "start", "end", "link"),
    ),
    "em_price_anomaly": _spec(
        key="em_price_anomaly", label="严重异常波动明细", layer=8, endpoint="em_price_anomaly",
        description="日内异动明细",
        symbol_fields=("code",), date_fields=("date",),
        key_fields=("symbol", "trade_date", "rule_code"), extract="price_anomaly",
    ),
    "em_price_anomaly_count": _spec(
        key="em_price_anomaly_count", label="异常波动统计", layer=8, endpoint="em_price_anomaly_count",
        description="按标的聚合异动统计",
        symbol_fields=("code",), date_fields=("date",),
        key_fields=("symbol", "trade_date", "days"), extract="price_anomaly_count",
    ),

    # ---------------- L9 ETF期权 ----------------
    "sina_option_codes": _spec(
        key="sina_option_codes", label="期权合约清单", layer=9, endpoint="sina_option_codes",
        description="ETF 期权合约清单（按月份）",
        symbol_fields=("underlying",), date_fields=(), key_fields=("symbol", "month", "code"),
        extract="option_codes",
    ),
    "sina_option_tquote": _spec(
        key="sina_option_tquote", label="期权T型报价", layer=9, endpoint="sina_option_tquote",
        description="期权合约实时 T 型报价",
        symbol_fields=("contract_code",), date_fields=(), key_fields=("symbol",),
        extract="option_single",
    ),
    "sina_option_greeks": _spec(
        key="sina_option_greeks", label="期权希腊字母", layer=9, endpoint="sina_option_greeks",
        description="期权 Delta/Gamma/Theta/Vega/IV",
        symbol_fields=("contract_code",), date_fields=(), key_fields=("symbol",),
        extract="option_single",
    ),

    # ---------------- L10 互动问答 / 舆情 ----------------
    "cninfo_irm": _spec(
        key="cninfo_irm", label="互动易问答", layer=10, endpoint="cninfo_irm",
        description="深市公司互动易问答",
        symbol_fields=("code",), date_fields=("ask_time",),
        key_fields=("symbol", "ask_time", "question"),
    ),
    "sse_e_interaction": _spec(
        key="sse_e_interaction", label="上证e互动", layer=10, endpoint="sse_e_interaction",
        description="沪市公司上证 e 互动问答",
        symbol_fields=("code",), date_fields=("question_time",), key_fields=("id",),
    ),

    # ---------------- L11 宏观经济 / 利率 / 汇率 ----------------
    "pboc_social_financing": _spec(
        key="pboc_social_financing", label="社融增量", layer=11, endpoint="pboc_social_financing",
        description="社会融资规模增量月度 12 项",
        symbol_fields=(), date_fields=("month",), key_fields=("month",),
    ),
    "nbs_pmi": _spec(
        key="nbs_pmi", label="PMI", layer=11, endpoint="nbs_pmi",
        description="制造业/非制造业/综合 PMI 与大中小型企业",
        symbol_fields=(), date_fields=("period",), key_fields=("period",), extract="single",
    ),
    "chinabond_yield_curve": _spec(
        key="chinabond_yield_curve", label="中债收益率曲线", layer=11, endpoint="chinabond_yield_curve",
        description="国债/银行AAA/中短票AAA 收益率曲线",
        symbol_fields=(), date_fields=("date",), key_fields=("trade_date", "curve"),
    ),
    "repo_fixing_rates": _spec(
        key="repo_fixing_rates", label="回购定盘利率", layer=11, endpoint="repo_fixing_rates",
        description="FR/FDR 001/007/014 回购定盘利率",
        symbol_fields=(), date_fields=("date",), key_fields=("trade_date",),
        defaults={"kind": "FR"},
    ),
    "lpr_history": _spec(
        key="lpr_history", label="LPR历史", layer=11, endpoint="lpr_history",
        description="1年/5年期以上 LPR 全历史",
        symbol_fields=(), date_fields=("date",), key_fields=("trade_date",),
    ),
    "macro_calendar": _spec(
        key="macro_calendar", label="全球宏观日历", layer=11, endpoint="macro_calendar",
        description="宏观数据公布值/预期/前值",
        symbol_fields=(), date_fields=("time",), key_fields=("time", "country", "title"),
    ),
    "nbs_catalog": _spec(
        key="nbs_catalog", label="统计局指标目录", layer=11, endpoint="nbs_catalog",
        description="国家统计局指标目录树",
        symbol_fields=(), date_fields=(), key_fields=("name",),
    ),
    "nbs_data": _spec(
        key="nbs_data", label="统计局指标数据", layer=11, endpoint="nbs_data",
        description="CPI/PPI/工业/社零/投资/失业率/M2/进出口/GDP 等",
        symbol_fields=(), date_fields=("period",), key_fields=("period", "indicator", "table"),
        defaults={"indicator": "cpi", "start": "2025-01"},
    ),
    "cny_central_parity": _spec(
        key="cny_central_parity", label="人民币中间价", layer=11, endpoint="cny_central_parity",
        description="人民币兑主要货币中间价",
        symbol_fields=(), date_fields=("date",), key_fields=("trade_date", "pair"),
    ),
    "shibor_rates": _spec(
        key="shibor_rates", label="Shibor利率", layer=11, endpoint="shibor_rates",
        description="Shibor 隔夜~1年 8 档",
        symbol_fields=(), date_fields=("date",), key_fields=("trade_date",),
    ),

    # ---------------- L12 指数 ----------------
    "index_constituents": _spec(
        key="index_constituents", label="指数成分股", layer=12, endpoint="index_constituents",
        description="沪深北指数最新公布成分",
        symbol_fields=("code",), date_fields=("date",),
        key_fields=("index_code", "symbol", "trade_date"), defaults={"index_code": "000300"},
    ),
    "index_weights": _spec(
        key="index_weights", label="指数权重", layer=12, endpoint="index_weights",
        description="指数最新公布权重（百分数）",
        symbol_fields=("code",), date_fields=("date",),
        key_fields=("index_code", "symbol", "trade_date"), defaults={"index_code": "000300"},
    ),
    "index_valuation": _spec(
        key="index_valuation", label="指数估值", layer=12, endpoint="index_valuation",
        description="指数两种口径 PE 与股息率",
        symbol_fields=("index_code",), date_fields=("date",),
        key_fields=("index_code", "trade_date"), defaults={"index_code": "000300"},
    ),
    "trading_calendar": _spec(
        key="trading_calendar", label="官方交易日历", layer=12, endpoint="trading_calendar",
        description="深交所官方整月交易日历",
        symbol_fields=(), date_fields=("date",), key_fields=("trade_date",),
    ),
    "index_daily": _spec(
        key="index_daily", label="指数官方日线", layer=12, endpoint="index_daily",
        description="中证/国证指数官方日线（含滚动 PE）",
        symbol_fields=("code",), date_fields=("date",), key_fields=("symbol", "trade_date"),
        defaults={"index_code": "000300"},
    ),

    # ---------------- L13 期货 / 商品期权 / 现货 ----------------
    "futures_daily": _spec(
        key="futures_daily", label="期货日行情", layer=13, endpoint="futures_daily",
        description="五家期货交易所日行情",
        symbol_fields=("symbol",), date_fields=("date",),
        key_fields=("exchange", "symbol", "trade_date"), defaults={"exchange": "SHFE"},
    ),
    "options_daily": _spec(
        key="options_daily", label="商品/股指期权日行情", layer=13, endpoint="options_daily",
        description="期权日行情 + Delta/IV",
        symbol_fields=("symbol",), date_fields=("date",),
        key_fields=("exchange", "symbol", "trade_date"), defaults={"exchange": "SHFE"},
    ),
    "futures_position_rank": _spec(
        key="futures_position_rank", label="期货持仓排名", layer=13, endpoint="futures_position_rank",
        description="会员成交/持买/持卖前 20 名",
        symbol_fields=("symbol",), date_fields=("date",),
        key_fields=("exchange", "trade_date", "symbol", "level", "rank"),
        defaults={"exchange": "SHFE"},
    ),
    "futures_realtime": _spec(
        key="futures_realtime", label="期货实时行情", layer=13, endpoint="futures_realtime",
        description="新浪实时期货行情（含大商所）",
        symbol_fields=("symbol",), date_fields=("datetime",), key_fields=("symbol",),
    ),
    "a50_futures": _spec(
        key="a50_futures", label="富时A50期指", layer=13, endpoint="a50_futures",
        description="新浪富时中国 A50 期指实时行情",
        symbol_fields=("name",), date_fields=("datetime",), key_fields=("symbol",),
    ),
    "sge_spot": _spec(
        key="sge_spot", label="上海金交所现货", layer=13, endpoint="sge_spot",
        description="黄金/白银/铂金现货日线",
        symbol_fields=("instrument",), date_fields=("date",),
        key_fields=("instrument", "trade_date"),
    ),
    "futures_kline": _spec(
        key="futures_kline", label="期货K线", layer=13, endpoint="futures_kline",
        description="单合约/主力连续逐日序列",
        symbol_fields=("symbol",), date_fields=("date",), key_fields=("symbol", "trade_date"),
    ),

    # ---------------- L14 事件驱动 ----------------
    "earnings_forecast": _spec(
        key="earnings_forecast", label="业绩预告", layer=14, endpoint="earnings_forecast",
        description="业绩预告明细",
        symbol_fields=("code",), date_fields=("notice_date", "report_date"),
        key_fields=("symbol", "trade_date", "report_date", "indicator", "forecast_type"),
    ),
    "institution_survey": _spec(
        key="institution_survey", label="机构调研", layer=14, endpoint="institution_survey",
        description="机构调研汇总/逐机构明细",
        symbol_fields=("code",), date_fields=("survey_date", "notice_date"),
        key_fields=("symbol", "notice_date", "survey_date", "place", "org_count"),
    ),
    "holder_trades": _spec(
        key="holder_trades", label="股东增减持", layer=14, endpoint="holder_trades",
        description="重要股东增减持明细",
        symbol_fields=("code",), date_fields=("notice_date", "start_date"),
        key_fields=("symbol", "holder", "notice_date", "direction", "start_date"),
    ),
    "share_buyback": _spec(
        key="share_buyback", label="股票回购", layer=14, endpoint="share_buyback",
        description="回购方案与进度",
        symbol_fields=("code",),
        date_fields=("latest_notice", "plan_start"),
        key_fields=("symbol", "latest_notice", "progress"),
    ),
    "equity_pledge": _spec(
        key="equity_pledge", label="股权质押", layer=14, endpoint="equity_pledge",
        description="中国结算周度质押比例",
        symbol_fields=("code",), date_fields=("date",), key_fields=("symbol", "trade_date"),
    ),
    "ipo_calendar": _spec(
        key="ipo_calendar", label="新股申购日历", layer=14, endpoint="ipo_calendar",
        description="新股申购/上市日历",
        symbol_fields=("code",), date_fields=("apply_date", "listing_date"),
        key_fields=("symbol", "trade_date"),
    ),

    # ---------------- L15 可转债 ----------------
    "convertible_bonds": _spec(
        key="convertible_bonds", label="可转债", layer=15, endpoint="convertible_bonds",
        description="可转债条款 + 转股价值/溢价率",
        symbol_fields=("code",), date_fields=(), key_fields=("symbol",),
    ),

    # ---------------- L16 基金 ----------------
    "fund_list": _spec(
        key="fund_list", label="公募基金列表", layer=16, endpoint="fund_list",
        description="公募基金代码/名称/类型",
        symbol_fields=("code",), date_fields=(), key_fields=("symbol",),
    ),
    "fund_nav": _spec(
        key="fund_nav", label="基金历史净值", layer=16, endpoint="fund_nav",
        description="基金单位净值/累计净值/申赎状态",
        symbol_fields=("code",), date_fields=("date",), key_fields=("symbol", "trade_date"),
    ),
    "fund_holdings": _spec(
        key="fund_holdings", label="基金季度重仓股", layer=16, endpoint="fund_holdings",
        description="基金季度重仓股明细",
        symbol_fields=("@ctx",), date_fields=("report_date",),
        key_fields=("symbol", "trade_date", "code"),
    ),
    "fund_rank": _spec(
        key="fund_rank", label="基金业绩排行", layer=16, endpoint="fund_rank",
        description="基金各区间收益排行",
        symbol_fields=("code",), date_fields=("date",), key_fields=("symbol", "trade_date"),
    ),
}

# 19 个不落库端点：工具/派生计算/文件或客户端辅助。
# 数据来源：a-stock-data V3.11.2 endpoints.py（124 个公开函数）。
NON_PERSISTED_ENDPOINTS: Dict[str, str] = {
    "apply_adjust": "本地派生计算：把复权因子套用到不复权 K 线",
    "bs_session": "上游内嵌 HTTP 会话辅助",
    "calc_peg": "纯估值公式",
    "chip_distribution": "本地派生计算：由 K 线 DataFrame 计算筹码分布，可现算",
    "cn_today": "日期字符串辅助",
    "dedup_articles": "新闻去重辅助",
    "download_pdf": "文件下载副作用（研报 PDF 落盘），元数据可存 astock_research",
    "eastmoney_datacenter": "东财数据中心底层查询辅助",
    "em_get": "东财 HTTP 请求辅助",
    "em_market_code": "代码 -> 市场编号辅助",
    "em_secid": "代码 -> secid 辅助",
    "forward_pe": "纯估值公式",
    "full_valuation": "组合派生：实时行情 + EPS 一致预期计算估值全景",
    "get_prefix": "代码前缀辅助",
    "norm_ticker": "代码归一化辅助",
    "pe_digestion": "纯估值公式",
    "sw_industry_as_of": "派生查询：基于 sw_industry_history 做 as-of 截断",
    "tdx_client": "mootdx 客户端工厂辅助",
    "to_joinquant": "代码格式转换辅助",
}


# --------------------------------------------------------------------------- #
# 工具函数：日期 / 数值 / 清洗
# --------------------------------------------------------------------------- #
def _sh_now() -> datetime:
    return datetime.now(_SH_TZ)


def _parse_date(value: Any) -> Optional[str]:
    """尽可能把任意日期表示解析为 YYYY-MM-DD。"""
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, datetime):
        return value.strftime("%Y-%m-%d")
    if isinstance(value, date_cls):
        return value.isoformat()
    if isinstance(value, (int, float)):
        if isinstance(value, float) and (math.isnan(value) or math.isinf(value)):
            return None
        iv = int(value)
        s = str(iv)
        if len(s) == 8 and s.startswith("20"):
            return _safe_ymd(s[:4], s[4:6], s[6:])
        if len(s) in (10, 13) and iv > 10**9:
            try:
                ts = iv / 1000 if len(s) == 13 else iv
                return datetime.fromtimestamp(ts, tz=_SH_TZ).strftime("%Y-%m-%d")
            except Exception:
                return None
        return None
    s = str(value).strip()
    if not s:
        return None
    m = re.search(r"(20\d{2})[-/.]?(\d{2})[-/.]?(\d{2})", s)
    if m:
        return _safe_ymd(m.group(1), m.group(2), m.group(3))
    m = re.search(r"(20\d{2})\s*[-/年]\s*(\d{1,2})\s*[月/-]?\s*(\d{1,2})?", s)
    if m and m.group(3):
        return _safe_ymd(m.group(1), m.group(2).zfill(2), m.group(3).zfill(2))
    m = re.search(r"(20\d{2})\s*[-/年]\s*(\d{1,2})", s)
    if m:
        return _safe_ymd(m.group(1), m.group(2).zfill(2), "01")
    m = re.search(r"(20\d{2})\s*[Qq]\s*([1-4])", s)
    if m:
        q = int(m.group(2))
        return _safe_ymd(m.group(1), f"{(q - 1) * 3 + 1:02d}", "01")
    m = re.fullmatch(r"(20\d{2})\s*年?", s)
    if m:
        return _safe_ymd(m.group(1), "01", "01")
    return None


def _safe_ymd(y: str, m: str, d: str) -> Optional[str]:
    try:
        return date_cls(int(y), int(m), int(d)).isoformat()
    except Exception:
        return None


def _format_date_input(value: Any, style: str) -> Any:
    parsed = _parse_date(value)
    if not parsed:
        return value
    return parsed.replace("-", "") if style == "compact" else parsed


def _norm_symbol(value: Any) -> Optional[str]:
    if value is None:
        return None
    s = str(value).strip()
    if not s:
        return None
    if re.fullmatch(r"\d{6}", s):
        return s
    m = re.fullmatch(r"(?:sh|sz|bj|SH|SZ|BJ)[.:]?(\d{6})", s)
    if m:
        return m.group(1)
    m = re.fullmatch(r"(\d{6})\.(?:SH|SZ|BJ|sh|sz|bj)", s)
    if m:
        return m.group(1)
    m = re.search(r"(?<!\d)(\d{6})(?!\d)", s)
    if m:
        return m.group(1)
    return s


def _clean_value(value: Any) -> Any:
    """递归清洗为 BSON 可序列化值。"""
    if value is None:
        return None
    if isinstance(value, bool):
        return value
    if isinstance(value, float):
        if math.isnan(value) or math.isinf(value):
            return None
        return value
    if isinstance(value, int):
        return value
    if isinstance(value, str):
        return value
    if isinstance(value, (datetime, date_cls)):
        return value.isoformat()
    if isinstance(value, dict):
        out: Dict[str, Any] = {}
        for k, v in value.items():
            key = str(k)
            if "." in key:
                key = key.replace(".", "_")
            if key.startswith("$"):
                key = "_usr_" + key[1:]
            out[key] = _clean_value(v)
        return out
    if isinstance(value, (list, tuple, set)):
        return [_clean_value(v) for v in value]
    # pandas / numpy / Decimal 等
    type_name = type(value).__name__
    if type_name == "NAType" or type_name == "NaTType":
        return None
    if hasattr(value, "item") and getattr(type(value), "__module__", "").startswith("numpy"):
        try:
            return _clean_value(value.item())
        except Exception:
            pass
    if type_name == "Decimal":
        try:
            return float(value)
        except Exception:
            return str(value)
    if hasattr(value, "isoformat"):
        try:
            return value.isoformat()
        except Exception:
            pass
    # 兜底：尝试 pd.isna
    try:
        import pandas as pd

        if pd.isna(value):
            return None
    except Exception:
        pass
    return str(value)


def _first_nonempty(doc: Dict[str, Any], fields: Sequence[str]) -> Any:
    for f in fields:
        v = doc.get(f)
        if v is None:
            continue
        if isinstance(v, str) and not v.strip():
            continue
        return v
    return None


def _canonical_json(obj: Any) -> str:
    return json.dumps(obj, ensure_ascii=False, sort_keys=True, default=str, separators=(",", ":"))


# --------------------------------------------------------------------------- #
# 结果抽取
# --------------------------------------------------------------------------- #
def _is_dataframe(obj: Any) -> bool:
    return type(obj).__name__ == "DataFrame" and hasattr(obj, "to_dict")


def _to_rows(result: Any) -> List[Dict[str, Any]]:
    if result is None:
        return []
    if _is_dataframe(result):
        try:
            return result.to_dict("records")
        except Exception:
            return []
    if isinstance(result, list):
        rows = []
        for item in result:
            if isinstance(item, dict):
                rows.append(dict(item))
            else:
                rows.append({"value": item})
        return rows
    if isinstance(result, dict):
        if not result:
            return []
        return [dict(result)]
    return [{"value": result}]


def _extract_tencent_quote(result: Any, ctx: Dict[str, Any], kwargs: Dict[str, Any], fetched_at: str) -> List[Dict[str, Any]]:
    rows: List[Dict[str, Any]] = []
    if isinstance(result, dict):
        for code, payload in result.items():
            if isinstance(payload, dict):
                row = dict(payload)
                row.setdefault("code", code)
                rows.append(row)
    return rows


def _extract_baidu_kline(result: Any, ctx: Dict[str, Any], kwargs: Dict[str, Any], fetched_at: str) -> List[Dict[str, Any]]:
    if not isinstance(result, dict):
        return _to_rows(result)
    keys = result.get("keys") or []
    raw_rows = result.get("rows") or []
    rows: List[Dict[str, Any]] = []
    if isinstance(keys, list) and isinstance(raw_rows, list) and keys and raw_rows:
        for item in raw_rows:
            vals = str(item).split(",")
            if len(vals) >= len(keys):
                row = {str(k): v for k, v in zip(keys, vals)}
                rows.append(row)
    if not rows:
        rows.append({"raw_keys": keys, "raw_rows": raw_rows})
    return rows


def _extract_concept_blocks(result: Any, ctx: Dict[str, Any], kwargs: Dict[str, Any], fetched_at: str) -> List[Dict[str, Any]]:
    if not isinstance(result, dict):
        return _to_rows(result)
    tags = result.get("concept_tags") or []
    rows: List[Dict[str, Any]] = []
    for board in result.get("boards") or []:
        if not isinstance(board, dict):
            continue
        rows.append(
            {
                "board_code": board.get("code"),
                "board_name": board.get("name"),
                "board_change_pct": board.get("change_pct"),
                "lead_stock": board.get("lead_stock"),
                "concept_tags": tags,
            }
        )
    if not rows and tags:
        rows.append({"board_code": None, "concept_tags": tags})
    return rows


def _extract_dragon_tiger_board(result: Any, ctx: Dict[str, Any], kwargs: Dict[str, Any], fetched_at: str) -> List[Dict[str, Any]]:
    if not isinstance(result, dict):
        return _to_rows(result)
    rows = [dict(r) for r in (result.get("records") or []) if isinstance(r, dict)]
    seats = result.get("seats") or {}
    institution = result.get("institution")
    if rows:
        rows[0]["seats"] = seats
        rows[0]["institution"] = institution
        for r in rows:
            r.setdefault("record_type", "record")
    elif seats or institution:
        rows.append(
            {
                "record_type": "aggregate",
                "seats": seats,
                "institution": institution,
            }
        )
    return rows


def _extract_daily_dragon_tiger(result: Any, ctx: Dict[str, Any], kwargs: Dict[str, Any], fetched_at: str) -> List[Dict[str, Any]]:
    if not isinstance(result, dict):
        return _to_rows(result)
    date_val = result.get("date") or ctx.get("date") or ctx.get("trade_date")
    rows = []
    for s in result.get("stocks") or []:
        if isinstance(s, dict):
            row = dict(s)
            if date_val and not row.get("date") and not row.get("trade_date"):
                row["date"] = date_val
            rows.append(row)
    return rows


def _extract_dragon_tiger_backup(result: Any, ctx: Dict[str, Any], kwargs: Dict[str, Any], fetched_at: str) -> List[Dict[str, Any]]:
    if not isinstance(result, dict):
        return _to_rows(result)
    date_val = result.get("date") or _parse_date(ctx.get("date") or ctx.get("trade_date")) or fetched_at[:10]
    rows = []
    for r in result.get("szse") or []:
        if isinstance(r, dict):
            row = dict(r)
            row.setdefault("date", date_val)
            row["record_type"] = "szse"
            row.setdefault("source_exchange", "SZSE")
            rows.append(row)
    sse_raw = result.get("sse_raw")
    if sse_raw:
        rows.append(
            {
                "date": date_val,
                "record_type": "sse_raw",
                "source_exchange": "SSE",
                "sse_raw": sse_raw,
            }
        )
    return rows


def _extract_lockup(result: Any, ctx: Dict[str, Any], kwargs: Dict[str, Any], fetched_at: str) -> List[Dict[str, Any]]:
    if not isinstance(result, dict):
        return _to_rows(result)
    rows: List[Dict[str, Any]] = []
    for section in ("history", "upcoming"):
        for item in result.get(section) or []:
            if isinstance(item, dict):
                row = dict(item)
                row["_section"] = section
                rows.append(row)
    return rows


def _extract_industry_comparison(result: Any, ctx: Dict[str, Any], kwargs: Dict[str, Any], fetched_at: str) -> List[Dict[str, Any]]:
    if not isinstance(result, dict):
        return _to_rows(result)
    rows: List[Dict[str, Any]] = []
    for section in ("top", "bottom"):
        for item in result.get(section) or []:
            if isinstance(item, dict):
                row = dict(item)
                row["_section"] = section
                rows.append(row)
    return rows


def _extract_board_fund_flow(result: Any, ctx: Dict[str, Any], kwargs: Dict[str, Any], fetched_at: str) -> List[Dict[str, Any]]:
    if not isinstance(result, dict):
        return _to_rows(result)
    board_type = result.get("board_type") or ctx.get("board_type") or "industry"
    period = result.get("period") or ctx.get("period") or "today"
    rows = []
    for item in result.get("rows") or []:
        if isinstance(item, dict):
            row = dict(item)
            row["board_type"] = board_type
            row["period"] = period
            rows.append(row)
    return rows


def _extract_price_anomaly(result: Any, ctx: Dict[str, Any], kwargs: Dict[str, Any], fetched_at: str) -> List[Dict[str, Any]]:
    if not isinstance(result, dict):
        return _to_rows(result)
    date_val = result.get("date") or _parse_date(ctx.get("date")) or fetched_at[:10]
    pages = result.get("pages")
    rows = []
    for item in result.get("items") or []:
        if isinstance(item, dict):
            row = dict(item)
            row.setdefault("date", date_val)
            if pages is not None:
                row["pages"] = pages
            rows.append(row)
    return rows


def _extract_option_codes(result: Any, ctx: Dict[str, Any], kwargs: Dict[str, Any], fetched_at: str) -> List[Dict[str, Any]]:
    if not isinstance(result, dict):
        return _to_rows(result)
    underlying = ctx.get("underlying") or ctx.get("symbol") or "510050"
    call = ctx.get("call", True)
    rows = []
    for month, codes in result.items():
        if not isinstance(codes, (list, tuple)):
            continue
        for code in codes:
            rows.append(
                {
                    "underlying": underlying,
                    "call": call,
                    "month": str(month),
                    "code": str(code),
                }
            )
    return rows


def _extract_option_single(result: Any, ctx: Dict[str, Any], kwargs: Dict[str, Any], fetched_at: str) -> List[Dict[str, Any]]:
    if not isinstance(result, dict) or not result:
        return []
    row = dict(result)
    contract = ctx.get("code") or ctx.get("symbol") or ctx.get("contract_code") or kwargs.get("code")
    if contract:
        row["contract_code"] = contract
    return [row]


def _extract_iwencai(result: Any, ctx: Dict[str, Any], kwargs: Dict[str, Any], fetched_at: str) -> List[Dict[str, Any]]:
    rows = _to_rows(result)
    query = ctx.get("query") or kwargs.get("query")
    channel = ctx.get("channel") or kwargs.get("channel")
    for idx, row in enumerate(rows):
        if query is not None:
            row["query"] = query
        if channel is not None:
            row["channel"] = channel
        row["record_index"] = idx
    return rows


EXTRACTORS: Dict[str, Callable[..., List[Dict[str, Any]]]] = {
    "tencent_quote": _extract_tencent_quote,
    "baidu_kline": _extract_baidu_kline,
    "concept_blocks": _extract_concept_blocks,
    "dragon_tiger_board": _extract_dragon_tiger_board,
    "daily_dragon_tiger": _extract_daily_dragon_tiger,
    "dragon_tiger_backup": _extract_dragon_tiger_backup,
    "lockup": _extract_lockup,
    "industry_comparison": _extract_industry_comparison,
    "board_fund_flow": _extract_board_fund_flow,
    "price_anomaly": _extract_price_anomaly,
    "price_anomaly_count": _extract_price_anomaly,
    "option_codes": _extract_option_codes,
    "option_single": _extract_option_single,
    "iwencai": _extract_iwencai,
}


# --------------------------------------------------------------------------- #
# 文档规范化
# --------------------------------------------------------------------------- #
def _endpoint_source(endpoint: str) -> str:
    try:
        from tradingagents.dataflows.providers.china.astock_data.endpoints import (
            ENDPOINT_REGISTRY,
        )

        meta = ENDPOINT_REGISTRY.get(endpoint)
        if meta and len(meta) >= 3 and meta[2]:
            return str(meta[2])
    except Exception:
        pass
    return "a-stock-data"


def _prepare_doc(
    spec: DatasetSpec,
    row: Dict[str, Any],
    ctx: Dict[str, Any],
    fetched_at: str,
    extra: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    doc = _clean_value(row)
    if not isinstance(doc, dict):
        doc = {"value": doc}

    # 规范化 symbol
    sym_fields = spec.symbol_fields
    sym_raw = None
    if sym_fields:
        if sym_fields[0] == "@ctx":
            sym_raw = ctx.get("symbol") or ctx.get("code") or ctx.get("underlying")
        else:
            sym_raw = _first_nonempty(doc, sym_fields)
        if sym_raw is None:
            sym_raw = _first_nonempty(doc, [f for f in sym_fields if f != "@ctx"])
    if sym_raw is None:
        sym_raw = ctx.get("symbol") or ctx.get("code") or ctx.get("underlying")
    doc["symbol"] = _norm_symbol(sym_raw) if sym_raw is not None else None

    # 规范化 trade_date
    date_fields = spec.date_fields or DEFAULT_DATE_FIELDS
    date_raw = _first_nonempty(doc, date_fields) if date_fields else None
    trade_date = _parse_date(date_raw)
    if not trade_date:
        ctx_date = ctx.get("date") or ctx.get("trade_date")
        trade_date = _parse_date(ctx_date)
    if not trade_date:
        trade_date = fetched_at[:10]
    doc["trade_date"] = trade_date

    # 主键字段缺失时从上下文/默认参数注入，并落成顶层字段方便查询
    for kf in spec.key_fields:
        cur = doc.get(kf)
        if cur is None or (isinstance(cur, str) and not cur.strip()):
            if kf in ctx and ctx[kf] not in (None, "", []):
                doc[kf] = _clean_value(ctx[kf])
            elif kf in spec.defaults and spec.defaults[kf] is not None:
                doc[kf] = _clean_value(spec.defaults[kf])

    # 元数据
    if "source" in doc:
        doc["upstream_source"] = doc["source"]
    if "fetched_at" in doc:
        doc["upstream_fetched_at"] = doc["fetched_at"]
    if "updated_at" in doc:
        doc["upstream_updated_at"] = doc["updated_at"]
    doc["dataset"] = spec.key
    doc["dataset_label"] = spec.label
    doc["layer"] = spec.layer
    doc["collection"] = spec.collection
    doc["endpoint"] = spec.endpoint
    doc["source"] = extra.get("source") if extra and extra.get("source") else _endpoint_source(spec.endpoint)
    doc["fetched_at"] = fetched_at
    doc["updated_at"] = fetched_at
    if extra:
        for k, v in extra.items():
            if k != "source":
                doc[k] = _clean_value(v)

    # 计算确定性主键哈希
    parts: List[str] = []
    any_key_value = False
    for kf in spec.key_fields:
        v = doc.get(kf)
        if v is None or (isinstance(v, str) and not v.strip()):
            parts.append(f"{kf}=")
            continue
        any_key_value = True
        if isinstance(v, (dict, list, tuple)):
            v = _canonical_json(v)
        parts.append(f"{kf}={v}")
    if any_key_value:
        raw_key = f"{doc['source']}|{'|'.join(parts)}"
    else:
        payload = {
            k: v
            for k, v in doc.items()
            if k not in {"fetched_at", "updated_at", "dataset", "dataset_label", "layer", "collection", "endpoint", "record_key"}
        }
        raw_key = f"{doc['source']}|payload|{_canonical_json(payload)}"
    doc["record_key"] = hashlib.sha1(raw_key.encode("utf-8")).hexdigest()[:24]
    return doc


def extract_documents(dataset: str, result: Any, ctx: Optional[Dict[str, Any]] = None, kwargs: Optional[Dict[str, Any]] = None, fetched_at: Optional[str] = None) -> List[Dict[str, Any]]:
    """把上游端点返回值转换为待写入 MongoDB 的文档列表（纯函数，便于单测）。"""
    spec = DATASETS[dataset]
    ctx = dict(ctx or {})
    kwargs = dict(kwargs or {})
    fetched_at = fetched_at or _sh_now().isoformat()
    extractor = EXTRACTORS.get(spec.extract)
    if extractor is not None:
        rows = extractor(result, ctx, kwargs, fetched_at)
    elif spec.extract == "single":
        rows = [dict(result)] if isinstance(result, dict) and result else _to_rows(result)
    else:
        rows = _to_rows(result)
    docs: List[Dict[str, Any]] = []
    for row in rows:
        if not isinstance(row, dict):
            row = {"value": row}
        docs.append(_prepare_doc(spec, row, ctx, fetched_at))
    return docs


# --------------------------------------------------------------------------- #
# 参数解析
# --------------------------------------------------------------------------- #
_PARAM_ALIASES: Dict[str, Tuple[str, ...]] = {
    "code": ("symbol", "code"),
    "symbol": ("symbol", "code"),
    "underlying": ("underlying", "symbol", "code"),
    "index_code": ("index_code", "symbol", "code"),
    "symbols": ("symbols", "codes", "symbol"),
    "codes": ("codes", "symbols", "symbol"),
    "date": ("date", "trade_date"),
    "trade_date": ("trade_date", "date"),
    "start": ("start", "start_date"),
    "end": ("end", "end_date"),
    "start_date": ("start_date", "start"),
    "end_date": ("end_date", "end"),
    "query": ("query",),
    "indicator": ("indicator",),
    "year": ("year",),
    "month": ("month",),
    "exchange": ("exchange",),
    "provider": ("provider",),
    "kind": ("kind",),
    "period": ("period",),
    "adjust": ("adjust",),
    "report_type": ("report_type",),
}


def _context_has(ctx: Dict[str, Any], key: str) -> bool:
    v = ctx.get(key)
    return v is not None and v != "" and v != []


def _coerce_value(value: Any, param_name: str, param: inspect.Parameter) -> Any:
    if value is None:
        return None
    if param_name in ("symbols", "codes"):
        if isinstance(value, str):
            items = [x.strip() for x in re.split(r"[,\s]+", value) if x.strip()]
            return items
        if isinstance(value, (list, tuple, set)):
            return [str(x).strip() for x in value if str(x).strip()]
        return [str(value)]
    if param_name == "pairs" and isinstance(value, str):
        return tuple(x.strip() for x in value.split(",") if x.strip())
    ann = param.annotation
    ann_name = str(ann)
    if ann is int or ann_name == "int" or ann_name == "Optional[int]" or "int" in ann_name and "str" not in ann_name and "float" not in ann_name:
        if isinstance(value, bool):
            return int(value)
        try:
            return int(float(value))
        except Exception:
            return value
    if ann is float or ann_name == "float":
        try:
            return float(value)
        except Exception:
            return value
    if ann is bool or ann_name == "bool":
        if isinstance(value, str):
            return value.strip().lower() in ("1", "true", "yes", "on", "y")
        return bool(value)
    return value


def normalize_context(
    spec: DatasetSpec,
    symbol: Optional[str] = None,
    symbols: Optional[Sequence[str]] = None,
    start_date: Optional[str] = None,
    end_date: Optional[str] = None,
    date: Optional[str] = None,
    params: Optional[Dict[str, Any]] = None,
    **extra: Any,
) -> Dict[str, Any]:
    """构造统一上下文字典，并规范化日期参数格式。"""
    ctx: Dict[str, Any] = dict(params or {})
    ctx.update({k: v for k, v in extra.items() if v is not None})
    if symbol is not None:
        ctx.setdefault("symbol", symbol)
        ctx.setdefault("code", symbol)
    if symbols is not None:
        ctx["symbols"] = list(symbols) if not isinstance(symbols, str) else symbols
    if date is not None:
        ctx["date"] = date
    if start_date is not None:
        ctx["start_date"] = start_date
    if end_date is not None:
        ctx["end_date"] = end_date
    # 归一化 symbol：params 里传 code/symbol 均可
    sym = ctx.get("symbol") or ctx.get("code") or ctx.get("underlying")
    if sym is not None and not ctx.get("symbol"):
        ctx["symbol"] = str(sym)
    # 兼容 start/end / trade_date 别名
    if not ctx.get("start_date") and ctx.get("start") is not None:
        ctx["start_date"] = ctx["start"]
    if not ctx.get("end_date") and ctx.get("end") is not None:
        ctx["end_date"] = ctx["end"]
    if not ctx.get("date") and ctx.get("trade_date") is not None:
        ctx["date"] = ctx["trade_date"]
    if not ctx.get("trade_date") and ctx.get("date") is not None:
        ctx["trade_date"] = ctx["date"]
    # date 格式化
    for key in ("date", "trade_date"):
        if _context_has(ctx, key):
            ctx[key] = _format_date_input(ctx[key], spec.date_style)
    for src_key, style in (("start_date", spec.start_style), ("start", spec.start_style), ("end_date", spec.end_style), ("end", spec.end_style)):
        if style and _context_has(ctx, src_key):
            ctx[src_key] = _format_date_input(ctx[src_key], style)
    return ctx


def resolve_kwargs(spec: DatasetSpec, ctx: Dict[str, Any], now: Optional[datetime] = None) -> Tuple[Dict[str, Any], List[str]]:
    """根据函数签名从上下文中解析端点参数；返回 (kwargs, missing)。"""
    from tradingagents.dataflows.providers.china.astock_data import api

    fn = getattr(api, spec.endpoint)
    sig = inspect.signature(fn)
    now = now or _sh_now()
    today = now.strftime("%Y-%m-%d")
    kwargs: Dict[str, Any] = {}
    missing: List[str] = []
    for pname, param in sig.parameters.items():
        if param.kind in (inspect.Parameter.VAR_POSITIONAL, inspect.Parameter.VAR_KEYWORD):
            continue
        value: Any = None
        # 1) 上下文（含别名）
        for key in _PARAM_ALIASES.get(pname, (pname,)):
            if _context_has(ctx, key):
                value = ctx[key]
                break
        # 2) 数据集固定默认值
        if value is None and pname in spec.defaults and spec.defaults[pname] is not None:
            value = spec.defaults[pname]
        # 3) 必填参数的通用兜底
        if value is None and param.default is inspect.Parameter.empty:
            if pname in ("date", "trade_date"):
                value = today
            elif pname in ("start", "start_date"):
                value = (now.date() - timedelta(days=spec.default_lookback_days)).strftime("%Y-%m-%d")
            elif pname in ("end", "end_date"):
                value = today
            elif pname == "year":
                value = now.year
            elif pname == "month":
                value = now.month
            elif pname in ("codes", "symbols"):
                sym = ctx.get("symbol") or ctx.get("code")
                if sym:
                    value = [sym]
            elif pname == "exchange":
                value = "SHFE"
            elif pname == "index_code":
                value = "000300"
        if value is None:
            if param.default is inspect.Parameter.empty:
                missing.append(pname)
            continue
        if pname in ("date", "trade_date"):
            value = _format_date_input(value, spec.date_style)
        elif pname in ("start", "start_date") and spec.start_style:
            value = _format_date_input(value, spec.start_style)
        elif pname in ("end", "end_date") and spec.end_style:
            value = _format_date_input(value, spec.end_style)
        kwargs[pname] = _coerce_value(value, pname, param)
    return kwargs, missing


# --------------------------------------------------------------------------- #
# 服务层
# --------------------------------------------------------------------------- #
class AStockDataService:
    """a-stock-data 统一持久化服务。"""

    def __init__(self):
        self.db = None
        self._initialized = False

    async def initialize(self) -> None:
        if self._initialized and self.db is not None:
            return
        from app.core.database import get_mongo_db

        self.db = get_mongo_db()
        await ensure_astock_collections(self.db, logger=logger)
        self._initialized = True

    def _collection(self, collection_name: str):
        if self.db is None:
            raise RuntimeError("AStockDataService 尚未初始化")
        return self.db[collection_name]

    async def sync_dataset(
        self,
        dataset: str,
        symbol: Optional[str] = None,
        symbols: Optional[Sequence[str]] = None,
        start_date: Optional[str] = None,
        end_date: Optional[str] = None,
        date: Optional[str] = None,
        params: Optional[Dict[str, Any]] = None,
        **extra_params: Any,
    ) -> Dict[str, Any]:
        """同步单个数据集到 MongoDB（幂等 upsert）。"""
        if dataset not in DATASETS:
            raise KeyError(f"未知的 a-stock-data 数据集: {dataset}")
        spec = DATASETS[dataset]
        await self.initialize()
        ctx = normalize_context(
            spec,
            symbol=symbol,
            symbols=symbols,
            start_date=start_date,
            end_date=end_date,
            date=date,
            params=params,
            **extra_params,
        )
        kwargs, missing = resolve_kwargs(spec, ctx)
        if missing:
            raise ValueError(
                f"数据集 {dataset} 缺少必填参数: {', '.join(missing)}"
            )
        from tradingagents.dataflows.providers.china.astock_data import api

        fn = getattr(api, spec.endpoint)
        fetched_at = _sh_now().isoformat()
        result = await asyncio.to_thread(fn, **kwargs)
        docs = extract_documents(dataset, result, ctx=ctx, kwargs=kwargs, fetched_at=fetched_at)
        # 同批次内去重（后出现的覆盖先出现的）
        deduped: Dict[str, Dict[str, Any]] = {}
        for doc in docs:
            deduped[doc["record_key"]] = doc
        docs = list(deduped.values())
        if not docs:
            return {
                "success": True,
                "dataset": dataset,
                "label": spec.label,
                "layer": spec.layer,
                "collection": spec.collection,
                "endpoint": spec.endpoint,
                "params": kwargs,
                "fetched_count": 0,
                "inserted": 0,
                "updated": 0,
                "matched": 0,
                "message": "端点返回空结果（可能是非交易日/无数据或来源未发布）",
            }
        from pymongo import UpdateOne

        collection = self._collection(spec.collection)
        inserted = updated = matched = 0
        chunk_size = 500
        for i in range(0, len(docs), chunk_size):
            chunk = docs[i : i + chunk_size]
            ops = [
                UpdateOne(
                    {"dataset": doc["dataset"], "record_key": doc["record_key"]},
                    {"$set": doc},
                    upsert=True,
                )
                for doc in chunk
            ]
            res = await collection.bulk_write(ops, ordered=False)
            inserted += int(getattr(res, "upserted_count", 0) or 0)
            updated += int(getattr(res, "modified_count", 0) or 0)
            matched += int(getattr(res, "matched_count", 0) or 0)
        return {
            "success": True,
            "dataset": dataset,
            "label": spec.label,
            "layer": spec.layer,
            "collection": spec.collection,
            "endpoint": spec.endpoint,
            "params": kwargs,
            "fetched_count": len(docs),
            "inserted": inserted,
            "updated": updated,
            "matched": matched,
            "message": "同步完成",
        }

    async def query(
        self,
        dataset: Optional[str] = None,
        collection: Optional[str] = None,
        symbol: Optional[str] = None,
        start_date: Optional[str] = None,
        end_date: Optional[str] = None,
        extra_filters: Optional[Dict[str, Any]] = None,
        limit: int = 500,
        skip: int = 0,
        sort: Optional[Sequence[Tuple[str, int]]] = None,
    ) -> List[Dict[str, Any]]:
        """查询已落库的 a-stock-data 数据。"""
        await self.initialize()
        spec = None
        if dataset:
            if dataset not in DATASETS:
                raise KeyError(f"未知的 a-stock-data 数据集: {dataset}")
            spec = DATASETS[dataset]
            collection = spec.collection
        if not collection or collection not in ASTOCK_COLLECTIONS:
            raise KeyError(f"未知的 a-stock-data 集合: {collection}")
        flt: Dict[str, Any] = {}
        if dataset:
            flt["dataset"] = dataset
        if symbol:
            flt["symbol"] = _norm_symbol(symbol)
        if start_date or end_date:
            rng: Dict[str, Any] = {}
            if start_date:
                rng["$gte"] = _parse_date(start_date) or start_date
            if end_date:
                rng["$lte"] = _parse_date(end_date) or end_date
            flt["trade_date"] = rng
        if extra_filters:
            flt.update(extra_filters)
        cursor = self._collection(collection).find(flt, {"_id": 0})
        if sort:
            cursor = cursor.sort(list(sort))
        else:
            cursor = cursor.sort([("trade_date", -1), ("fetched_at", -1)])
        cursor = cursor.skip(max(int(skip or 0), 0)).limit(max(1, min(int(limit or 500), 5000)))
        return [doc async for doc in cursor]

    async def get_status(self) -> Dict[str, Any]:
        """统计集合 / 数据集覆盖情况。"""
        await self.initialize()
        dataset_stats: Dict[str, Dict[str, Any]] = {}
        collection_stats: List[Dict[str, Any]] = []
        total_docs = 0
        for layer, (collection_name, domain_label) in ASTOCK_LAYER_COLLECTIONS.items():
            collection = self._collection(collection_name)
            grouped: Dict[str, Dict[str, Any]] = {}
            try:
                pipeline = [
                    {
                        "$group": {
                            "_id": "$dataset",
                            "count": {"$sum": 1},
                            "last_fetched_at": {"$max": "$fetched_at"},
                        }
                    }
                ]
                rows = await collection.aggregate(pipeline).to_list(length=None)
                for row in rows:
                    grouped[row["_id"]] = {
                        "count": int(row.get("count") or 0),
                        "last_fetched_at": row.get("last_fetched_at"),
                    }
            except Exception as e:  # noqa: BLE001
                logger.warning(f"⚠️ 统计集合 {collection_name} 失败: {e}")
            collection_total = 0
            for key, spec in DATASETS.items():
                if spec.collection != collection_name:
                    continue
                stat = grouped.get(key, {"count": 0, "last_fetched_at": None})
                dataset_stats[key] = {
                    "key": key,
                    "label": spec.label,
                    "layer": spec.layer,
                    "collection": spec.collection,
                    "endpoint": spec.endpoint,
                    "description": spec.description,
                    "key_fields": list(spec.key_fields),
                    **stat,
                }
                collection_total += stat["count"]
            total_docs += collection_total
            collection_stats.append(
                {
                    "layer": layer,
                    "collection": collection_name,
                    "label": domain_label,
                    "count": collection_total,
                    "dataset_count": sum(1 for s in DATASETS.values() if s.collection == collection_name),
                }
            )
        covered = sum(1 for s in dataset_stats.values() if s["count"] > 0)
        return {
            "summary": {
                "collections": len(ASTOCK_COLLECTIONS),
                "datasets": len(DATASETS),
                "non_persisted_endpoints": len(NON_PERSISTED_ENDPOINTS),
                "total_documents": total_docs,
                "datasets_with_data": covered,
                "datasets_without_data": len(DATASETS) - covered,
            },
            "collections": collection_stats,
            "datasets": dataset_stats,
            "layers": astock_collection_summary(),
        }

    @staticmethod
    def list_datasets() -> List[Dict[str, Any]]:
        """返回数据集注册表元数据。"""
        return [
            {
                "key": spec.key,
                "label": spec.label,
                "layer": spec.layer,
                "collection": spec.collection,
                "endpoint": spec.endpoint,
                "description": spec.description,
                "key_fields": list(spec.key_fields),
                "required_params": _required_params(spec),
                "defaults": dict(spec.defaults),
                "date_style": spec.date_style,
            }
            for spec in DATASETS.values()
        ]


def _required_params(spec: DatasetSpec) -> List[str]:
    """计算在通用兜底之后仍需调用方显式提供的参数（近似提示用）。"""
    try:
        from tradingagents.dataflows.providers.china.astock_data import api

        sig = inspect.signature(getattr(api, spec.endpoint))
    except Exception:
        return []
    required: List[str] = []
    auto = {
        "date", "trade_date", "start", "start_date", "end", "end_date",
        "year", "month", "exchange", "index_code", "codes", "symbols",
    }
    for pname, param in sig.parameters.items():
        if param.kind in (inspect.Parameter.VAR_POSITIONAL, inspect.Parameter.VAR_KEYWORD):
            continue
        if param.default is inspect.Parameter.empty and pname not in auto and pname not in spec.defaults:
            required.append(pname)
    return required


_service: Optional[AStockDataService] = None


async def get_astock_data_service() -> AStockDataService:
    global _service
    if _service is None:
        _service = AStockDataService()
    await _service.initialize()
    return _service


def reset_astock_data_service() -> None:
    """测试辅助：重置单例。"""
    global _service
    _service = None


# 自动审计：所有公开端点必须且只能归属一次
def audit_endpoint_coverage() -> Dict[str, Any]:
    from tradingagents.dataflows.providers.china.astock_data.endpoints import (
        ENDPOINT_REGISTRY,
    )

    registered = set(ENDPOINT_REGISTRY.keys())
    persisted = {spec.endpoint for spec in DATASETS.values()}
    non_persisted = set(NON_PERSISTED_ENDPOINTS.keys())
    overlap = persisted & non_persisted
    missing = registered - persisted - non_persisted
    extra = (persisted | non_persisted) - registered
    return {
        "registered_endpoints": len(registered),
        "persisted_datasets": len(DATASETS),
        "persisted_endpoints": len(persisted),
        "non_persisted_endpoints": len(non_persisted),
        "overlap": sorted(overlap),
        "missing": sorted(missing),
        "extra": sorted(extra),
        "complete": not overlap and not missing and not extra,
    }
