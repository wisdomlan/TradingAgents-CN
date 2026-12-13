"""回测服务

对外提供：执行回测、保存/查询历史回测记录、导出成交明细。
"""
from __future__ import annotations

import logging
from typing import Any, Dict, List, Optional, Sequence

from app.core.database import get_mongo_db
from app.services.backtest.data_loader import load_bars
from app.services.backtest.engine import BacktestEngine
from app.services.backtest.strategies import get_strategy, list_strategies
from app.services.backtest.types import BacktestConfig
from app.utils.timezone import now_tz

logger = logging.getLogger(__name__)

BACKTEST_RUNS = "backtest_runs"


class BacktestService:
    """回测编排与结果持久化"""

    def __init__(self):
        self.db = None
        self.runs = None

    async def initialize(self):
        if self.db is None:
            self.db = get_mongo_db()
            self.runs = self.db[BACKTEST_RUNS]
            await self._ensure_indexes()

    async def _ensure_indexes(self):
        try:
            await self.runs.create_index([("user_id", 1), ("created_at", -1)], background=True)
            await self.runs.create_index([("run_id", 1)], unique=True, background=True)
        except Exception as e:
            logger.warning(f"⚠️ 回测索引创建告警: {e}")

    async def get_market_rules(self, market: str = "CN") -> Dict[str, Any]:
        """读取模拟盘的市场规则，保证回测与实盘费率一致"""
        if self.db is None:
            self.db = get_mongo_db()
        doc = await self.db["paper_market_rules"].find_one({"market": market})
        if doc:
            return doc.get("rules") or {}
        return {}

    async def run_backtest(
        self,
        config: BacktestConfig,
        user_id: Optional[str] = None,
        save: bool = True,
    ) -> Dict[str, Any]:
        """执行一次回测并（可选）落库"""
        await self.initialize()

        # 参数校验
        if not config.symbols:
            raise ValueError("至少需要一个股票代码")
        if config.start_date > config.end_date:
            raise ValueError("开始日期不能晚于结束日期")
        if config.initial_cash <= 0:
            raise ValueError("初始资金必须大于 0")

        bars, warnings = await load_bars(config)
        rules = await self.get_market_rules(config.market)

        engine = BacktestEngine(rules=rules)
        result = engine.run(config, bars, strategy=get_strategy(config.strategy, config.strategy_params))
        result.warnings = warnings + result.warnings

        payload: Dict[str, Any] = {
            "run_id": f"bt_{int(now_tz().timestamp() * 1000)}",
            "user_id": user_id,
            "created_at": now_tz().isoformat(),
            "config": result.config,
            "metrics": result.metrics,
            "equity_curve": result.equity_curve,
            "trades": result.trades,
            "positions": result.positions,
            "warnings": result.warnings,
            "duration_seconds": result.duration_seconds,
        }

        if save and user_id:
            try:
                await self.runs.insert_one(dict(payload))
            except Exception as e:
                logger.error(f"❌ 回测结果保存失败: {e}")
                payload["warnings"].append(f"结果保存失败: {e}")

        return payload

    async def list_runs(self, user_id: str, limit: int = 20, offset: int = 0) -> Dict[str, Any]:
        await self.initialize()
        query = {"user_id": user_id}
        total = await self.runs.count_documents(query)
        cursor = (
            self.runs.find(query, {"equity_curve": 0, "trades": 0, "positions": 0})
            .sort("created_at", -1)
            .skip(offset)
            .limit(limit)
        )
        items = await cursor.to_list(length=limit)
        return {"total": total, "items": [self._clean(i) for i in items]}

    async def get_run(self, run_id: str, user_id: str) -> Optional[Dict[str, Any]]:
        await self.initialize()
        doc = await self.runs.find_one({"run_id": run_id, "user_id": user_id})
        return self._clean(doc) if doc else None

    async def delete_run(self, run_id: str, user_id: str) -> int:
        await self.initialize()
        res = await self.runs.delete_one({"run_id": run_id, "user_id": user_id})
        return int(res.deleted_count)

    def _clean(self, doc: Optional[Dict[str, Any]]) -> Dict[str, Any]:
        if not doc:
            return {}
        return {k: v for k, v in doc.items() if k != "_id"}

    @staticmethod
    def strategies() -> List[Dict[str, Any]]:
        return list_strategies()


_service: Optional[BacktestService] = None


async def get_backtest_service() -> BacktestService:
    global _service
    if _service is None:
        _service = BacktestService()
        await _service.initialize()
    return _service
