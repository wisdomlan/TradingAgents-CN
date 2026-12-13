"""策略存储与执行

集合:
    strategies     策略配置
    strategy_runs  策略运行记录（回测 / 信号快照）
"""
from __future__ import annotations

import logging
import uuid
from datetime import timedelta
from typing import Any, Dict, List, Optional, Sequence

from app.core.database import get_mongo_db
from app.services.backtest.data_loader import load_bars
from app.services.backtest.service import get_backtest_service
from app.services.backtest.strategies import STRATEGIES, StrategyContext, get_strategy
from app.services.backtest.types import BacktestConfig
from app.utils.timezone import now_tz

logger = logging.getLogger(__name__)

STRATEGIES_COLLECTION = "strategies"
STRATEGY_RUNS = "strategy_runs"

VALID_MODES = ("backtest", "paper", "live")

# 策略默认风控（继承回测默认值）
DEFAULT_STRATEGY_RISK: Dict[str, Any] = {
    "stop_loss_pct": None,
    "take_profit_pct": None,
    "max_drawdown_stop": None,
    "max_position_pct": None,
}


class StrategyEngineService:
    """策略的 CRUD、回测与信号生成"""

    def __init__(self):
        self.db = None
        self.strategies = None
        self.runs = None

    async def initialize(self):
        if self.db is None:
            self.db = get_mongo_db()
            self.strategies = self.db[STRATEGIES_COLLECTION]
            self.runs = self.db[STRATEGY_RUNS]
            await self._ensure_indexes()

    async def _ensure_indexes(self):
        try:
            await self.strategies.create_index(
                [("strategy_id", 1)], unique=True, name="strategy_id_unique", background=True
            )
            await self.strategies.create_index(
                [("user_id", 1), ("updated_at", -1)], name="user_updated", background=True
            )
            await self.runs.create_index(
                [("strategy_id", 1), ("created_at", -1)], name="strategy_created", background=True
            )
        except Exception as e:
            logger.warning(f"⚠️ 策略索引创建告警: {e}")

    # ------------------------------------------------------------------ #
    # 校验
    # ------------------------------------------------------------------ #
    def _validate(self, payload: Dict[str, Any], partial: bool = False) -> Dict[str, Any]:
        """校验并规整策略配置"""
        cleaned: Dict[str, Any] = {}

        if "name" in payload or not partial:
            name = str(payload.get("name") or "").strip()
            if not name:
                raise ValueError("策略名称不能为空")
            if len(name) > 64:
                raise ValueError("策略名称不能超过 64 个字符")
            cleaned["name"] = name

        if "strategy_type" in payload or not partial:
            stype = str(payload.get("strategy_type") or "").strip()
            if stype not in STRATEGIES:
                raise ValueError(f"未知策略类型: {stype}，可选: {', '.join(STRATEGIES)}")
            cleaned["strategy_type"] = stype

        if "symbols" in payload or not partial:
            symbols = [str(s).strip() for s in (payload.get("symbols") or []) if str(s).strip()]
            if not symbols:
                raise ValueError("至少需要一个股票代码")
            if len(symbols) > 100:
                raise ValueError("单个策略最多 100 个标的")
            cleaned["symbols"] = symbols

        if "mode" in payload:
            mode = str(payload.get("mode") or "backtest")
            if mode not in VALID_MODES:
                raise ValueError(f"mode 必须是 {VALID_MODES} 之一")
            cleaned["mode"] = mode

        for key in ("params", "risk"):
            if key in payload and payload[key] is not None:
                if not isinstance(payload[key], dict):
                    raise ValueError(f"{key} 必须是对象")
                cleaned[key] = payload[key]

        for key in ("position_pct",):
            if key in payload and payload[key] is not None:
                value = float(payload[key])
                if not 0 < value <= 1:
                    raise ValueError("position_pct 必须在 (0, 1] 区间")
                cleaned[key] = value

        for key in ("max_positions",):
            if key in payload and payload[key] is not None:
                value = int(payload[key])
                if value < 1:
                    raise ValueError("max_positions 必须 >= 1")
                cleaned[key] = value

        for key in ("capital",):
            if key in payload and payload[key] is not None:
                value = float(payload[key])
                if value <= 0:
                    raise ValueError("capital 必须大于 0")
                cleaned[key] = value

        for key in ("enabled",):
            if key in payload:
                cleaned[key] = bool(payload[key])

        for key in ("adjust", "period", "market", "note"):
            if key in payload and payload[key] is not None:
                cleaned[key] = payload[key]

        if "tags" in payload and payload["tags"] is not None:
            cleaned["tags"] = [str(t) for t in payload["tags"]]

        return cleaned

    # ------------------------------------------------------------------ #
    # CRUD
    # ------------------------------------------------------------------ #
    async def create(self, payload: Dict[str, Any], user_id: str) -> Dict[str, Any]:
        await self.initialize()
        cleaned = self._validate(payload)
        now = now_tz().isoformat()

        doc = {
            "strategy_id": f"st_{uuid.uuid4().hex[:12]}",
            "user_id": user_id,
            "name": cleaned["name"],
            "strategy_type": cleaned["strategy_type"],
            "symbols": cleaned["symbols"],
            "params": cleaned.get("params") or {},
            "risk": {**DEFAULT_STRATEGY_RISK, **(cleaned.get("risk") or {})},
            "mode": cleaned.get("mode", "backtest"),
            "market": cleaned.get("market", "CN"),
            "adjust": cleaned.get("adjust", "hfq"),
            "period": cleaned.get("period", "daily"),
            "capital": cleaned.get("capital", 1_000_000.0),
            "position_pct": cleaned.get("position_pct", 0.2),
            "max_positions": cleaned.get("max_positions", 5),
            "enabled": cleaned.get("enabled", True),
            "tags": cleaned.get("tags", []),
            "note": cleaned.get("note", ""),
            "created_at": now,
            "updated_at": now,
            "last_run_at": None,
            "last_run_id": None,
            "last_run_metrics": None,
        }
        await self.strategies.insert_one(dict(doc))
        return self._clean(doc)

    async def list(
        self,
        user_id: str,
        mode: Optional[str] = None,
        enabled: Optional[bool] = None,
        keyword: Optional[str] = None,
        limit: int = 50,
        offset: int = 0,
    ) -> Dict[str, Any]:
        await self.initialize()
        query: Dict[str, Any] = {"user_id": user_id}
        if mode:
            query["mode"] = mode
        if enabled is not None:
            query["enabled"] = enabled
        if keyword:
            query["name"] = {"$regex": keyword, "$options": "i"}

        total = await self.strategies.count_documents(query)
        cursor = (
            self.strategies.find(query, {"_id": 0})
            .sort("updated_at", -1)
            .skip(offset)
            .limit(limit)
        )
        items = await cursor.to_list(length=limit)
        return {"total": total, "items": items}

    async def get(self, strategy_id: str, user_id: str) -> Optional[Dict[str, Any]]:
        await self.initialize()
        doc = await self.strategies.find_one(
            {"strategy_id": strategy_id, "user_id": user_id}, {"_id": 0}
        )
        return doc

    async def update(self, strategy_id: str, user_id: str, payload: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        await self.initialize()
        cleaned = self._validate(payload, partial=True)
        if not cleaned:
            return await self.get(strategy_id, user_id)
        cleaned["updated_at"] = now_tz().isoformat()
        result = await self.strategies.find_one_and_update(
            {"strategy_id": strategy_id, "user_id": user_id},
            {"$set": cleaned},
            projection={"_id": 0},
            return_document=True,
        )
        return result

    async def delete(self, strategy_id: str, user_id: str) -> int:
        await self.initialize()
        res = await self.strategies.delete_one({"strategy_id": strategy_id, "user_id": user_id})
        await self.runs.delete_many({"strategy_id": strategy_id, "user_id": user_id})
        return int(res.deleted_count)

    async def toggle(self, strategy_id: str, user_id: str, enabled: bool) -> Optional[Dict[str, Any]]:
        return await self.update(strategy_id, user_id, {"enabled": enabled})

    # ------------------------------------------------------------------ #
    # 回测
    # ------------------------------------------------------------------ #
    async def run_backtest(
        self,
        strategy_id: str,
        user_id: str,
        start_date: str,
        end_date: str,
        overrides: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        """用策略配置执行一次回测，并把结果摘要回写到策略上"""
        await self.initialize()
        strategy = await self.get(strategy_id, user_id)
        if not strategy:
            raise ValueError("策略不存在")

        overrides = overrides or {}
        risk = {**(strategy.get("risk") or {}), **(overrides.get("risk") or {})}

        config = BacktestConfig(
            symbols=strategy["symbols"],
            start_date=start_date,
            end_date=end_date,
            initial_cash=float(overrides.get("initial_cash") or strategy.get("capital") or 1_000_000.0),
            strategy=strategy["strategy_type"],
            strategy_params={**(strategy.get("params") or {}), **(overrides.get("params") or {})},
            market=strategy.get("market", "CN"),
            adjust=overrides.get("adjust") or strategy.get("adjust", "hfq"),
            period=strategy.get("period", "daily"),
            position_pct=float(strategy.get("position_pct") or 0.2),
            max_positions=int(strategy.get("max_positions") or 5),
            slippage_bps=float(overrides.get("slippage_bps") or 0.0),
            risk={k: v for k, v in risk.items() if v is not None},
        )

        service = await get_backtest_service()
        result = await service.run_backtest(config, user_id=user_id, save=True)

        summary = {
            "run_id": result["run_id"],
            "start_date": start_date,
            "end_date": end_date,
            "total_return": result["metrics"].get("total_return"),
            "max_drawdown": result["metrics"].get("max_drawdown"),
            "sharpe_ratio": result["metrics"].get("sharpe_ratio"),
            "win_rate": result["metrics"].get("win_rate"),
            "trade_count": result["metrics"].get("trade_count"),
            "final_equity": result["metrics"].get("final_equity"),
        }

        await self.strategies.update_one(
            {"strategy_id": strategy_id, "user_id": user_id},
            {
                "$set": {
                    "last_run_at": now_tz().isoformat(),
                    "last_run_id": result["run_id"],
                    "last_run_metrics": summary,
                    "updated_at": now_tz().isoformat(),
                }
            },
        )
        await self.runs.insert_one({
            "strategy_id": strategy_id,
            "user_id": user_id,
            "run_id": result["run_id"],
            "type": "backtest",
            "created_at": now_tz().isoformat(),
            "summary": summary,
        })

        return result

    # ------------------------------------------------------------------ #
    # 信号
    # ------------------------------------------------------------------ #
    async def generate_signals(
        self, strategy_id: str, user_id: str, lookback_days: int = 240
    ) -> Dict[str, Any]:
        """用最新行情生成当日信号（不成交，仅建议）"""
        await self.initialize()
        strategy = await self.get(strategy_id, user_id)
        if not strategy:
            raise ValueError("策略不存在")

        end = now_tz().strftime("%Y-%m-%d")
        start = (now_tz() - timedelta(days=lookback_days)).strftime("%Y-%m-%d")

        config = BacktestConfig(
            symbols=strategy["symbols"],
            start_date=start,
            end_date=end,
            initial_cash=float(strategy.get("capital") or 1_000_000.0),
            strategy=strategy["strategy_type"],
            strategy_params=strategy.get("params") or {},
            market=strategy.get("market", "CN"),
            adjust=strategy.get("adjust", "hfq"),
            period=strategy.get("period", "daily"),
        )

        bars, warnings = await load_bars(config)
        if not bars:
            return {
                "strategy_id": strategy_id,
                "as_of": end,
                "signals": [],
                "warnings": warnings + ["没有可用的行情数据，无法生成信号。"],
            }

        # 用完整历史构造上下文，取最后一根 bar
        closes = {s: [float(b.get("close") or 0.0) for b in rows] for s, rows in bars.items()}
        highs = {s: [float(b.get("high") or 0.0) for b in rows] for s, rows in bars.items()}
        lows = {s: [float(b.get("low") or 0.0) for b in rows] for s, rows in bars.items()}
        volumes = {s: [float(b.get("volume") or 0.0) for b in rows] for s, rows in bars.items()}

        last_date = max((rows[-1]["trade_date"] for rows in bars.values()), default=end)
        context = StrategyContext(
            date=last_date,
            index=max(len(v) for v in closes.values()) - 1,
            symbols=list(bars.keys()),
            closes=closes,
            highs=highs,
            lows=lows,
            volumes=volumes,
            holding={},  # 信号阶段不感知持仓，前端结合模拟盘持仓自行判断
            today_symbols=list(bars.keys()),
        )

        instance = get_strategy(strategy["strategy_type"], strategy.get("params") or {})
        raw = instance.generate_signals(context) or []

        signals = [
            {
                "symbol": sig.symbol,
                "action": sig.action,
                "reason": sig.reason,
                "strength": sig.strength,
                "price": closes.get(sig.symbol, [None])[-1],
            }
            for sig in raw
        ]

        await self.runs.insert_one({
            "strategy_id": strategy_id,
            "user_id": user_id,
            "type": "signal",
            "created_at": now_tz().isoformat(),
            "as_of": last_date,
            "signals": signals,
        })

        return {
            "strategy_id": strategy_id,
            "as_of": last_date,
            "signals": signals,
            "warnings": warnings,
        }

    # ------------------------------------------------------------------ #
    # 运行历史
    # ------------------------------------------------------------------ #
    async def list_runs(self, strategy_id: str, user_id: str, limit: int = 20) -> List[Dict[str, Any]]:
        await self.initialize()
        cursor = (
            self.runs.find({"strategy_id": strategy_id, "user_id": user_id}, {"_id": 0})
            .sort("created_at", -1)
            .limit(limit)
        )
        return await cursor.to_list(length=limit)

    # ------------------------------------------------------------------ #
    def _clean(self, doc: Dict[str, Any]) -> Dict[str, Any]:
        return {k: v for k, v in doc.items() if k != "_id"}


_service: Optional[StrategyEngineService] = None


async def get_strategy_engine_service() -> StrategyEngineService:
    global _service
    if _service is None:
        _service = StrategyEngineService()
        await _service.initialize()
    return _service
