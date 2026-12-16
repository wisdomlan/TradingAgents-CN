"""
Data source manager that orchestrates multiple adapters with priority and optional consistency checks
"""
import asyncio
import inspect
from typing import List, Optional, Tuple, Dict, Any
import logging
from datetime import datetime, timedelta
import pandas as pd

from .base import DataSourceAdapter
from .tushare_adapter import TushareAdapter
from .akshare_adapter import AKShareAdapter
from .baostock_adapter import BaoStockAdapter
from .adata_adapter import ADataAdapter

logger = logging.getLogger(__name__)

# 同一进程内共享串行锁，防止不同 DataSourceManager 实例并发调用同一个有状态 SDK
_ADAPTER_LOCKS: Dict[str, asyncio.Lock] = {}


class DataSourceManager:
    """
    数据源管理器
    - 管理多个适配器，基于优先级排序
    - 提供 fallback 获取能力
    - 可选：一致性检查（若依赖存在）
    """

    def __init__(self):
        self.adapters: List[DataSourceAdapter] = [
            TushareAdapter(),
            AKShareAdapter(),
            BaoStockAdapter(),
            ADataAdapter(),
        ]

        # 从数据库加载优先级配置
        self._load_priority_from_database()

        # 按优先级排序（数字越大优先级越高，所以降序排列）
        self.adapters.sort(key=lambda x: x.priority, reverse=True)

        try:
            from .data_consistency_checker import DataConsistencyChecker  # type: ignore
            self.consistency_checker = DataConsistencyChecker()
        except Exception:
            logger.warning("⚠️ 数据一致性检查器不可用")
            self.consistency_checker = None

    def _load_priority_from_database(self):
        """从数据库加载数据源优先级配置（从 datasource_groupings 集合读取 A股市场的优先级）"""
        try:
            from app.core.database import get_mongo_db_sync
            db = get_mongo_db_sync()
            groupings_collection = db.datasource_groupings

            # 查询 A股市场的数据源分组配置
            groupings = list(groupings_collection.find({
                "market_category_id": "a_shares",
                "enabled": True
            }))

            if groupings:
                # 创建名称到优先级的映射（数据源名称需要转换为小写）
                priority_map = {}
                for grouping in groupings:
                    data_source_name = grouping.get('data_source_name', '').lower()
                    priority = grouping.get('priority')
                    if data_source_name and priority is not None:
                        priority_map[data_source_name] = priority
                        logger.info(f"📊 从数据库读取 {data_source_name} 在 A股市场的优先级: {priority}")

                # 更新各个 Adapter 的优先级
                for adapter in self.adapters:
                    if adapter.name in priority_map:
                        # 动态设置优先级
                        adapter._priority = priority_map[adapter.name]
                        logger.info(f"✅ 设置 {adapter.name} 优先级: {adapter._priority}")
                    else:
                        # 使用默认优先级
                        adapter._priority = adapter._get_default_priority()
                        logger.info(f"⚠️ 数据库中未找到 {adapter.name} 配置，使用默认优先级: {adapter._priority}")
            else:
                logger.info("⚠️ 数据库中未找到 A股市场的数据源配置，使用默认优先级")
                # 使用默认优先级
                for adapter in self.adapters:
                    adapter._priority = adapter._get_default_priority()
        except Exception as e:
            logger.warning(f"⚠️ 从数据库加载优先级失败: {e}，使用默认优先级")
            import traceback
            logger.warning(f"堆栈跟踪:\n{traceback.format_exc()}")
            # 使用默认优先级
            for adapter in self.adapters:
                adapter._priority = adapter._get_default_priority()

    def get_available_adapters(self) -> List[DataSourceAdapter]:
        available: List[DataSourceAdapter] = []
        for adapter in self.adapters:
            if adapter.is_available():
                available.append(adapter)
                logger.info(
                    f"Data source {adapter.name} is available (priority: {adapter.priority})"
                )
            else:
                logger.warning(f"Data source {adapter.name} is not available")
        return available

    @staticmethod
    def _serial_adapter_names() -> set:
        """存在全局会话/连接状态、不适合并发调用的适配器。"""
        return {"baostock", "tushare"}

    @classmethod
    async def _call_adapter(cls, method, *args, adapter_name: str = "", **kwargs):
        """在线程池中执行同步适配器调用；原生 async 适配器直接等待。

        非阻塞的核心是 asyncio.gather；这里把传统同步 SDK 放进线程池，避免阻塞事件循环。
        """
        if inspect.iscoroutinefunction(method):
            return await method(*args, **kwargs)
        if adapter_name in cls._serial_adapter_names():
            lock = _ADAPTER_LOCKS.setdefault(adapter_name, asyncio.Lock())
            async with lock:
                return await asyncio.to_thread(method, *args, **kwargs)
        return await asyncio.to_thread(method, *args, **kwargs)

    async def _fetch_candidates_async(
        self,
        *,
        sources: Optional[List[str]],
        kind: str,
        cross_check: bool,
        min_sources: int,
        extract,
        **fetch_kwargs,
    ) -> Tuple[List[Tuple[str, Any]], List[Dict[str, str]]]:
        """并行拉取所有候选数据源，按原始优先级保序返回结果。"""
        candidates = self._ordered_adapters(sources)
        # cross_check=False 时只需要首个成功结果，但仍使用全部候选做容错兜底。
        results = await asyncio.gather(
            *(
                self._call_adapter(
                    extract(adapter),
                    **fetch_kwargs,
                )
                for adapter in candidates
            ),
            return_exceptions=True,
        )

        fetched: List[Tuple[str, Any]] = []
        failures: List[Dict[str, str]] = []
        for adapter, result in zip(candidates, results):
            if isinstance(result, BaseException):
                failures.append({"source": adapter.name, "error": str(result)})
                continue
            if result:
                fetched.append((adapter.name, result if kind == "realtime" else self._sanitize_bars(result)))
            else:
                failures.append({"source": adapter.name, "error": "返回空数据"})

        if cross_check:
            # 校准至少需要 min_sources 个成功结果，才认为具备交叉验证条件。
            if len(fetched) < min_sources:
                failures.append({
                    "source": "consensus",
                    "error": f"有效数据源不足 {min_sources} 个",
                })
        return fetched, failures

    def get_stock_list_with_fallback(self, preferred_sources: Optional[List[str]] = None) -> Tuple[Optional[pd.DataFrame], Optional[str]]:
        """
        获取股票列表，支持指定优先数据源

        Args:
            preferred_sources: 优先使用的数据源列表，例如 ['akshare', 'baostock']
                             如果为 None，则按照默认优先级顺序

        Returns:
            (DataFrame, source_name) 或 (None, None)
        """
        available_adapters = self.get_available_adapters()

        # 如果指定了优先数据源，重新排序
        if preferred_sources:
            logger.info(f"Using preferred data sources: {preferred_sources}")
            # 创建优先级映射
            priority_map = {name: idx for idx, name in enumerate(preferred_sources)}
            # 将指定的数据源排在前面，其他的保持原顺序
            preferred = [a for a in available_adapters if a.name in priority_map]
            others = [a for a in available_adapters if a.name not in priority_map]
            # 按照 preferred_sources 的顺序排序
            preferred.sort(key=lambda a: priority_map.get(a.name, 999))
            available_adapters = preferred + others
            logger.info(f"Reordered adapters: {[a.name for a in available_adapters]}")

        for adapter in available_adapters:
            try:
                logger.info(f"Trying to fetch stock list from {adapter.name}")
                df = adapter.get_stock_list()
                if df is not None and not df.empty:
                    return df, adapter.name
            except Exception as e:
                logger.error(f"Failed to fetch stock list from {adapter.name}: {e}")
                continue
        return None, None

    def get_daily_basic_with_fallback(self, trade_date: str, preferred_sources: Optional[List[str]] = None) -> Tuple[Optional[pd.DataFrame], Optional[str]]:
        """
        获取每日基础数据，支持指定优先数据源

        Args:
            trade_date: 交易日期
            preferred_sources: 优先使用的数据源列表

        Returns:
            (DataFrame, source_name) 或 (None, None)
        """
        available_adapters = self.get_available_adapters()

        # 如果指定了优先数据源，重新排序
        if preferred_sources:
            priority_map = {name: idx for idx, name in enumerate(preferred_sources)}
            preferred = [a for a in available_adapters if a.name in priority_map]
            others = [a for a in available_adapters if a.name not in priority_map]
            preferred.sort(key=lambda a: priority_map.get(a.name, 999))
            available_adapters = preferred + others

        for adapter in available_adapters:
            try:
                logger.info(f"Trying to fetch daily basic data from {adapter.name}")
                df = adapter.get_daily_basic(trade_date)
                if df is not None and not df.empty:
                    return df, adapter.name
            except Exception as e:
                logger.error(f"Failed to fetch daily basic data from {adapter.name}: {e}")
                continue
        return None, None

    def find_latest_trade_date_with_fallback(self, preferred_sources: Optional[List[str]] = None) -> Optional[str]:
        """
        查找最新交易日期，支持指定优先数据源

        Args:
            preferred_sources: 优先使用的数据源列表

        Returns:
            交易日期字符串（YYYYMMDD格式）或 None
        """
        available_adapters = self.get_available_adapters()

        # 如果指定了优先数据源，重新排序
        if preferred_sources:
            priority_map = {name: idx for idx, name in enumerate(preferred_sources)}
            preferred = [a for a in available_adapters if a.name in priority_map]
            others = [a for a in available_adapters if a.name not in priority_map]
            preferred.sort(key=lambda a: priority_map.get(a.name, 999))
            available_adapters = preferred + others

        for adapter in available_adapters:
            try:
                trade_date = adapter.find_latest_trade_date()
                if trade_date:
                    return trade_date
            except Exception as e:
                logger.error(f"Failed to find trade date from {adapter.name}: {e}")
                continue
        return (datetime.now() - timedelta(days=1)).strftime("%Y%m%d")

    async def get_realtime_quotes_with_fallback(self) -> Tuple[Optional[Dict], Optional[str]]:
        """
        获取全市场实时快照，按适配器优先级依次尝试，返回首个成功结果
        Returns: (quotes_dict, source_name)
        quotes_dict 形如 { '000001': {'close': 10.0, 'pct_chg': 1.2, 'amount': 1.2e8}, ... }
        """
        available_adapters = self._ordered_adapters(None)
        for adapter in available_adapters:
            try:
                logger.info(f"Trying to fetch realtime quotes from {adapter.name}")
                data = await self._call_adapter(
                    adapter.get_realtime_quotes,
                    adapter_name=adapter.name,
                )
                if data:
                    return data, adapter.name
            except Exception as e:
                logger.error(f"Failed to fetch realtime quotes from {adapter.name}: {e}")
                continue
        return None, None


    def get_daily_basic_with_consistency_check(
        self, trade_date: str
    ) -> Tuple[Optional[pd.DataFrame], Optional[str], Optional[Dict]]:
        """
        使用一致性检查获取每日基础数据

        Returns:
            Tuple[DataFrame, source_name, consistency_report]
        """
        available_adapters = self.get_available_adapters()
        if len(available_adapters) < 2:
            df, source = self.get_daily_basic_with_fallback(trade_date)
            return df, source, None
        primary_adapter = available_adapters[0]
        secondary_adapter = available_adapters[1]
        try:
            logger.info(
                f"🔍 获取数据进行一致性检查: {primary_adapter.name} vs {secondary_adapter.name}"
            )
            primary_data = primary_adapter.get_daily_basic(trade_date)
            secondary_data = secondary_adapter.get_daily_basic(trade_date)
            if primary_data is None or primary_data.empty:
                logger.warning(f"⚠️ 主数据源{primary_adapter.name}失败，使用fallback")
                df, source = self.get_daily_basic_with_fallback(trade_date)
                return df, source, None
            if secondary_data is None or secondary_data.empty:
                logger.warning(f"⚠️ 次数据源{secondary_adapter.name}失败，使用主数据源")
                return primary_data, primary_adapter.name, None
            if self.consistency_checker:
                consistency_result = self.consistency_checker.check_daily_basic_consistency(
                    primary_data,
                    secondary_data,
                    primary_adapter.name,
                    secondary_adapter.name,
                )
                final_data, resolution_strategy = self.consistency_checker.resolve_data_conflicts(
                    primary_data, secondary_data, consistency_result
                )
                consistency_report = {
                    'is_consistent': consistency_result.is_consistent,
                    'confidence_score': consistency_result.confidence_score,
                    'recommended_action': consistency_result.recommended_action,
                    'resolution_strategy': resolution_strategy,
                    'differences': consistency_result.differences,
                    'primary_source': primary_adapter.name,
                    'secondary_source': secondary_adapter.name,
                }
                logger.info(
                    f"📊 数据一致性检查完成: 置信度={consistency_result.confidence_score:.2f}, 策略={consistency_result.recommended_action}"
                )
                return final_data, primary_adapter.name, consistency_report
            else:
                logger.warning("⚠️ 一致性检查器不可用，使用主数据源")
                return primary_data, primary_adapter.name, None
        except Exception as e:
            logger.error(f"❌ 一致性检查失败: {e}")
            df, source = self.get_daily_basic_with_fallback(trade_date)
            return df, source, None



    def _sanitize_bars(self, items: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        """清洗数值字段，移除 NaN/inf/非数字，避免污染比较和入库。"""
        out = []
        for bar in items or []:
            row = dict(bar)
            for key in ("open", "high", "low", "close", "volume", "amount", "pre_close"):
                if key in row and not self._is_number(row[key]):
                    row.pop(key, None)
            out.append(row)
        return out

    @staticmethod
    def _is_number(value: Any) -> bool:
        if isinstance(value, bool):
            return False
        if isinstance(value, (int, float)):
            return value == value and value not in (float("inf"), float("-inf"))
        return False

    @staticmethod
    def _rel_diff(a: float, b: float) -> float:
        scale = max(abs(a), abs(b), 1e-12)
        return abs(a - b) / scale

    def _compare_bars(self, left: List[Dict[str, Any]], right: List[Dict[str, Any]],
                      absolute_tolerance: float, relative_tolerance: float,
                      min_sources: int) -> List[Dict[str, Any]]:
        """按交易日对比两源的 OHLCV，返回逐字段差异。"""
        if not left or not right:
            return []

        def index_bars(bars: List[Dict[str, Any]]) -> Dict[str, Dict[str, Any]]:
            result: Dict[str, Dict[str, Any]] = {}
            for bar in bars:
                raw = str(bar.get("time") or bar.get("trade_date") or "").strip()
                digits = "".join(ch for ch in raw if ch.isdigit())
                if len(digits) == 8:
                    day = f"{digits[:4]}-{digits[4:6]}-{digits[6:]}"
                elif len(raw) >= 10:
                    day = raw[:10]
                else:
                    continue
                result[day] = bar
            return result

        left_map = index_bars(left)
        right_map = index_bars(right)
        common = sorted(set(left_map) & set(right_map))
        if not common:
            return []

        differences: List[Dict[str, Any]] = []
        fields = ("open", "high", "low", "close", "volume", "amount")
        for day in common:
            for field in fields:
                a = self._to_float(left_map[day].get(field))
                b = self._to_float(right_map[day].get(field))
                if a is None or b is None:
                    continue
                diff = abs(a - b)
                allowed = absolute_tolerance + relative_tolerance * max(abs(a), abs(b))
                if diff > allowed:
                    differences.append({
                        "trade_date": day,
                        "field": field,
                        "primary_value": a,
                        "secondary_value": b,
                        "difference": round(diff, 6),
                        "relative_difference": round(self._rel_diff(a, b), 6),
                    })
        return differences

    @staticmethod
    def _to_float(value: Any) -> Optional[float]:
        try:
            if value is None or value == "" or value == "None":
                return None
            result = float(value)
            return result if result == result else None
        except (TypeError, ValueError):
            return None

    async def get_kline_with_consensus(self, code: str, period: str = "day", limit: int = 120,
                                 adj: Optional[str] = None,
                                 sources: Optional[List[str]] = None,
                                 absolute_tolerance: float = 1e-4,
                                 relative_tolerance: float = 2e-4,
                                 min_sources: int = 2,
                                 cross_check: bool = True,
                                 ) -> Tuple[Optional[List[Dict]], Optional[str], Dict[str, Any]]:
        """多源获取 K 线，交叉校准后返回可用结果。

        返回 (最终数据, 实际使用的数据源, 校准报告)。校准报告不参与业务数据，
        仅用于审计、告警和后续修正决策。
        """
        fetched, failures = await self._fetch_candidates_async(
            sources=sources,
            kind="kline",
            cross_check=cross_check,
            min_sources=min_sources,
            extract=lambda adapter: adapter.get_kline,
            code=code,
            period=period,
            limit=limit,
            adj=adj,
        )
        if not fetched:
            return None, None, {
                "status": "failed", "sources": [], "failures": failures,
                "selected_source": None, "differences": [], "usable": False,
            }

        source_names = [name for name, _ in fetched]
        selected_source, selected_items = fetched[0]
        differences: List[Dict[str, Any]] = []
        status = "single_source"

        if cross_check and len(fetched) >= min_sources:
            differences = self._compare_bars(
                selected_items, fetched[1][1], absolute_tolerance, relative_tolerance, min_sources
            )
            status = "consistent" if not differences else "conflict"

        report = {
            "status": status,
            "sources": source_names,
            "selected_source": selected_source,
            "differences": differences[:200],
            "difference_count": len(differences),
            "failures": failures,
            "usable": status in ("consistent", "single_source"),
        }
        if status == "conflict":
            logger.warning(
                "⚠️ K线多源校准发现差异 %s %s: %d 处 (%s)",
                code, period, len(differences), "/".join(source_names),
            )
        return selected_items, selected_source, report

    async def get_realtime_quotes_with_consensus(
        self, sources: Optional[List[str]] = None,
        absolute_tolerance: float = 1e-4,
        relative_tolerance: float = 2e-4,
        min_sources: int = 2,
        cross_check: bool = True,
    ) -> Tuple[Optional[Dict], Optional[str], Dict[str, Any]]:
        """多源获取全市场实时快照，交叉校准后返回主源数据。"""
        fetched, failures = await self._fetch_candidates_async(
            sources=sources,
            kind="realtime",
            cross_check=cross_check,
            min_sources=min_sources,
            extract=lambda adapter: adapter.get_realtime_quotes,
        )

        if not fetched:
            return None, None, {
                "status": "failed", "sources": [], "failures": failures,
                "selected_source": None, "differences": [], "usable": False,
            }

        source_names = [name for name, _ in fetched]
        selected_source, selected_data = fetched[0]
        differences: List[Dict[str, Any]] = []
        status = "single_source"
        if cross_check and len(fetched) >= min_sources:
            primary, secondary = fetched[0][1], fetched[1][1]
            for code in sorted(set(primary) & set(secondary))[:5000]:
                for field in ("close", "pct_chg", "volume", "amount"):
                    a = self._to_float(primary[code].get(field))
                    b = self._to_float(secondary[code].get(field))
                    if a is None or b is None:
                        continue
                    allowed = absolute_tolerance + relative_tolerance * max(abs(a), abs(b))
                    if abs(a - b) > allowed:
                        differences.append({
                            "code": code, "field": field,
                            "primary_value": a, "secondary_value": b,
                            "relative_difference": round(self._rel_diff(a, b), 6),
                        })
            status = "consistent" if not differences else "conflict"

        report = {
            "status": status,
            "sources": source_names,
            "selected_source": selected_source,
            "differences": differences[:200],
            "difference_count": len(differences),
            "failures": failures,
            "usable": status in ("consistent", "single_source"),
        }
        if status == "conflict":
            logger.warning(
                "⚠️ 实时行情多源校准发现差异: %d 处 (%s)",
                len(differences), "/".join(source_names),
            )
        return selected_data, selected_source, report

    def _ordered_adapters(self, sources: Optional[List[str]] = None) -> List[DataSourceAdapter]:
        """按指定顺序返回可用适配器，未指定的按默认优先级排列。"""
        available = self.get_available_adapters()
        if not sources:
            return available
        wanted = [s.lower() for s in sources if s]
        priority = {name: idx for idx, name in enumerate(wanted)}
        preferred = [a for a in available if a.name in priority]
        others = [a for a in available if a.name not in priority]
        preferred.sort(key=lambda a: priority.get(a.name, 999))
        return preferred + others

    def get_kline_with_fallback(self, code: str, period: str = "day", limit: int = 120, adj: Optional[str] = None) -> Tuple[Optional[List[Dict]], Optional[str]]:
        """按优先级尝试获取K线，返回(items, source)"""
        available_adapters = self.get_available_adapters()
        for adapter in available_adapters:
            try:
                logger.info(f"Trying to fetch kline from {adapter.name}")
                items = adapter.get_kline(code=code, period=period, limit=limit, adj=adj)
                if items:
                    return items, adapter.name
            except Exception as e:
                logger.error(f"Failed to fetch kline from {adapter.name}: {e}")
                continue
        return None, None

    def get_news_with_fallback(self, code: str, days: int = 2, limit: int = 50, include_announcements: bool = True) -> Tuple[Optional[List[Dict]], Optional[str]]:
        """按优先级尝试获取新闻与公告，返回(items, source)"""
        available_adapters = self.get_available_adapters()
        for adapter in available_adapters:
            try:
                logger.info(f"Trying to fetch news from {adapter.name}")
                items = adapter.get_news(code=code, days=days, limit=limit, include_announcements=include_announcements)
                if items:
                    return items, adapter.name
            except Exception as e:
                logger.error(f"Failed to fetch news from {adapter.name}: {e}")
                continue
        return None, None
