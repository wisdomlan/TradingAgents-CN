"""
a-stock-data 16 层数据域 MongoDB 集合与索引定义。

设计原则
--------
1. 按上游 `a-stock-data` 的 16 个数据层建立 16 个集合，避免为 105 个端点碎片化建表。
2. 每个集合内通过 `dataset` 字段区分具体数据集（端点），并使用唯一键
   `(dataset, record_key)` 实现幂等 upsert：
   - `record_key` 由数据源 + 数据集主键字段确定性哈希而来；
   - 同一份数据重复同步不会产生重复文档，数据变化则原地更新。
3. 统一规范化字段 `symbol` / `trade_date`，统一索引 `(dataset, symbol, trade_date)`
   与 `(dataset, trade_date)`，支持按标的、按日期区间和跨数据集查询。
4. 所有文档附带元数据：`dataset` / `dataset_label` / `layer` / `collection` /
   `endpoint` / `source` / `fetched_at` / `updated_at`。
"""
from __future__ import annotations

from typing import Any, Dict, List, Tuple

# 层号 -> (集合名, 中文域说明)
ASTOCK_LAYER_COLLECTIONS: Dict[int, Tuple[str, str]] = {
    1: ("astock_market", "L1 行情 / K线 / 逐笔 / 复权因子"),
    2: ("astock_research", "L2 研报 / EPS一致预期 / 问财"),
    3: ("astock_sentiment", "L3 热点 / 北向 / 概念板块 / 资金流 / 龙虎榜 / 解禁 / 行业"),
    4: ("astock_margin", "L4 两融 / 大宗交易 / 股东户数 / 分红 / ETF份额与PCF"),
    5: ("astock_news", "L5 新闻资讯"),
    6: ("astock_fundamentals", "L6 财务 / 估值 / 基本面 / ST / 停复牌 / 申万行业"),
    7: ("astock_announcements", "L7 公告"),
    8: ("astock_limit_up", "L8 涨停池 / 情绪 / 监控 / 异动"),
    9: ("astock_options", "L9 ETF期权"),
    10: ("astock_interaction", "L10 互动问答 / 舆情"),
    11: ("astock_macro", "L11 宏观经济 / 利率 / 汇率"),
    12: ("astock_index", "L12 指数成分 / 权重 / 估值 / 日线 / 交易日历"),
    13: ("astock_futures", "L13 期货 / 商品期权 / 现货"),
    14: ("astock_events", "L14 业绩预告 / 调研 / 增减持 / 回购 / 质押 / IPO"),
    15: ("astock_convertibles", "L15 可转债"),
    16: ("astock_funds", "L16 基金列表 / 净值 / 持仓 / 排行"),
}

ASTOCK_COLLECTIONS: List[str] = [name for name, _ in ASTOCK_LAYER_COLLECTIONS.values()]
ASTOCK_COLLECTION_LAYER: Dict[str, int] = {
    name: layer for layer, (name, _) in ASTOCK_LAYER_COLLECTIONS.items()
}


def layer_collection(layer: int) -> str:
    """根据层号返回集合名。"""
    if layer not in ASTOCK_LAYER_COLLECTIONS:
        raise KeyError(f"未知的 a-stock-data 数据层: {layer}")
    return ASTOCK_LAYER_COLLECTIONS[layer][0]


def collection_label(collection: str) -> str:
    """返回集合对应的中文域说明。"""
    layer = ASTOCK_COLLECTION_LAYER.get(collection)
    return ASTOCK_LAYER_COLLECTIONS[layer][1] if layer is not None else collection


def index_specs(collection: str) -> List[Tuple[List[Tuple[str, int]], str, bool]]:
    """返回单个集合的索引规格：(keys, name, unique)。"""
    return [
        (
            [("dataset", 1), ("record_key", 1)],
            f"{collection}_dataset_record_unique",
            True,
        ),
        (
            [("dataset", 1), ("symbol", 1), ("trade_date", 1)],
            f"{collection}_dataset_symbol_date",
            False,
        ),
        (
            [("dataset", 1), ("trade_date", -1)],
            f"{collection}_dataset_date",
            False,
        ),
        (
            [("dataset", 1), ("fetched_at", -1)],
            f"{collection}_dataset_fetched",
            False,
        ),
    ]


def build_index_plan() -> Dict[str, List[Tuple[List[Tuple[str, int]], str, bool]]]:
    """返回全部 16 个集合的索引计划。"""
    return {name: index_specs(name) for name in ASTOCK_COLLECTIONS}


def astock_collection_summary() -> List[Dict[str, Any]]:
    """供 API / 文档展示的集合清单。"""
    return [
        {
            "layer": layer,
            "collection": name,
            "label": label,
            "indexes": [idx_name for _, idx_name, _ in index_specs(name)],
        }
        for layer, (name, label) in ASTOCK_LAYER_COLLECTIONS.items()
    ]


async def ensure_astock_collections(db, logger=None) -> Dict[str, Any]:
    """在给定 MongoDB 数据库上创建 16 个集合及索引（幂等）。"""
    created = {}
    for collection_name, specs in build_index_plan().items():
        collection = db[collection_name]
        ok = 0
        for keys, idx_name, unique in specs:
            try:
                await collection.create_index(keys, name=idx_name, unique=unique, background=True)
                ok += 1
            except Exception as e:  # noqa: BLE001
                if logger is not None:
                    logger.warning(f"⚠️ a-stock-data 集合 {collection_name} 索引 {idx_name} 创建失败: {e}")
        created[collection_name] = ok
    if logger is not None:
        logger.info(f"✅ a-stock-data 集合索引初始化完成: {len(created)} 个集合")
    return created
