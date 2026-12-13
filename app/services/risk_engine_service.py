"""
风控引擎

在“下单前”与“账户级”两个层面做约束，独立于 LLM 分析里的 risk_manager Agent。

一、下单前检查（pre-trade）
    - 单笔金额上限          max_order_amount
    - 单票仓位上限          max_position_pct
    - 最大持仓数            max_positions
    - 单日成交次数上限      max_daily_orders
    - 单日成交金额上限      max_daily_amount
    - 黑名单                blacklist
    - 涨跌停/停牌拦截       （由模拟盘撮合逻辑负责，这里只做提示）

二、账户级检查（account-level）
    - 单日亏损上限          daily_loss_limit
    - 组合最大回撤          max_drawdown_stop
    - 单票止损/止盈         stop_loss_pct / take_profit_pct

三、审计
    所有检查结果写入 risk_checks 集合，便于事后追溯与报表统计。

规则配置存于 risk_rules 集合，按 user_id 区分，未配置时使用 DEFAULT_RULES。
"""
from __future__ import annotations

import logging
import math
from typing import Any, Dict, List, Optional, Sequence

from app.core.database import get_mongo_db
from app.utils.timezone import now_tz

logger = logging.getLogger(__name__)

RISK_RULES = "risk_rules"
RISK_CHECKS = "risk_checks"

# 默认规则：全部为“宽松”值，避免阻塞已有功能
DEFAULT_RULES: Dict[str, Any] = {
    "max_order_amount": 500_000.0,       # 单笔最大金额
    "max_position_pct": 0.3,             # 单票最大仓位占净值
    "max_positions": 10,                # 最大持仓数
    "max_daily_orders": 100,            # 单日最大成交笔数
    "max_daily_amount": 5_000_000.0,    # 单日最大成交金额
    "daily_loss_limit": 0.05,           # 单日亏损上限（净值比例）
    "max_drawdown_stop": 0.2,           # 组合最大回撤
    "stop_loss_pct": None,              # 单票止损（默认不启用）
    "take_profit_pct": None,            # 单票止盈（默认不启用）
    "blacklist": [],                   # 禁止交易的代码
    "enabled": True,
}

SEVERITY_BLOCK = "block"
SEVERITY_WARN = "warn"


class RiskEngineService:
    """风控规则与检查"""

    def __init__(self):
        self.db = None
        self.rules = None
        self.checks = None

    async def initialize(self):
        if self.db is None:
            self.db = get_mongo_db()
            self.rules = self.db[RISK_RULES]
            self.checks = self.db[RISK_CHECKS]
            await self._ensure_indexes()

    async def _ensure_indexes(self):
        try:
            await self.rules.create_index([("user_id", 1)], unique=True, name="user_unique", background=True)
            await self.checks.create_index(
                [("user_id", 1), ("created_at", -1)], name="user_created", background=True
            )
        except Exception as e:
            logger.warning(f"⚠️ 风控索引创建告警: {e}")

    # ------------------------------------------------------------------ #
    # 规则
    # ------------------------------------------------------------------ #
    async def get_rules(self, user_id: str) -> Dict[str, Any]:
        await self.initialize()
        doc = await self.rules.find_one({"user_id": user_id}, {"_id": 0})
        if not doc:
            return dict(DEFAULT_RULES)
        merged = dict(DEFAULT_RULES)
        merged.update({k: v for k, v in doc.items() if v is not None and k != "user_id"})
        return merged

    async def update_rules(self, user_id: str, payload: Dict[str, Any]) -> Dict[str, Any]:
        """校验并保存规则"""
        await self.initialize()
        cleaned = self._validate_rules(payload)
        cleaned["user_id"] = user_id
        cleaned["updated_at"] = now_tz().isoformat()
        await self.rules.update_one({"user_id": user_id}, {"$set": cleaned}, upsert=True)
        return await self.get_rules(user_id)

    def _validate_rules(self, payload: Dict[str, Any]) -> Dict[str, Any]:
        cleaned: Dict[str, Any] = {}
        positive_amounts = ("max_order_amount", "max_daily_amount")
        ratios = ("max_position_pct", "daily_loss_limit", "max_drawdown_stop", "stop_loss_pct", "take_profit_pct")
        counts = ("max_positions", "max_daily_orders")

        for key in positive_amounts:
            if key in payload and payload[key] is not None:
                value = float(payload[key])
                if value <= 0:
                    raise ValueError(f"{key} 必须大于 0")
                cleaned[key] = value

        for key in ratios:
            if key in payload:
                if payload[key] is None:
                    cleaned[key] = None
                    continue
                value = float(payload[key])
                if not 0 < value <= 1:
                    raise ValueError(f"{key} 必须在 (0, 1] 区间")
                cleaned[key] = value

        for key in counts:
            if key in payload and payload[key] is not None:
                value = int(payload[key])
                if value < 1:
                    raise ValueError(f"{key} 必须 >= 1")
                cleaned[key] = value

        if "blacklist" in payload and payload["blacklist"] is not None:
            cleaned["blacklist"] = [str(s).strip() for s in payload["blacklist"] if str(s).strip()]

        if "enabled" in payload:
            cleaned["enabled"] = bool(payload["enabled"])

        return cleaned

    # ------------------------------------------------------------------ #
    # 下单前检查
    # ------------------------------------------------------------------ #
    async def check_order(
        self,
        user_id: str,
        symbol: str,
        side: str,
        quantity: int,
        price: float,
        equity: Optional[float] = None,
        position_value: float = 0.0,
        position_count: int = 0,
        daily_orders: int = 0,
        daily_amount: float = 0.0,
        persist: bool = True,
    ) -> Dict[str, Any]:
        """下单前风控检查。

        Returns:
            {passed, violations: [{rule, severity, message}], rules}
        """
        rules = await self.get_rules(user_id)
        amount = float(quantity) * float(price)
        violations: List[Dict[str, Any]] = []

        def add(rule: str, severity: str, message: str):
            violations.append({"rule": rule, "severity": severity, "message": message})

        if not rules.get("enabled", True):
            result = {"passed": True, "violations": [], "rules": rules, "skipped": True}
            if persist:
                await self._persist_check(user_id, "order", symbol, result, amount)
            return result

        # 1. 黑名单
        if symbol in (rules.get("blacklist") or []):
            add("blacklist", SEVERITY_BLOCK, f"{symbol} 在黑名单中，禁止交易")

        # 2. 单笔金额
        max_amount = rules.get("max_order_amount")
        if max_amount and amount > max_amount:
            add("max_order_amount", SEVERITY_BLOCK,
                f"单笔金额 {amount:,.0f} 超过上限 {max_amount:,.0f}")

        # 3. 单票仓位（仅买入）
        if side == "buy" and equity and rules.get("max_position_pct"):
            new_pct = (position_value + amount) / equity if equity > 0 else math.inf
            if new_pct > float(rules["max_position_pct"]):
                add("max_position_pct", SEVERITY_BLOCK,
                    f"买入后单票仓位 {new_pct:.1%} 超过上限 {float(rules['max_position_pct']):.1%}")

        # 4. 最大持仓数（仅新开仓）
        if side == "buy" and position_value <= 0 and rules.get("max_positions"):
            if position_count >= int(rules["max_positions"]):
                add("max_positions", SEVERITY_BLOCK,
                    f"持仓数 {position_count} 已达上限 {rules['max_positions']}")

        # 5. 单日成交次数/金额
        if rules.get("max_daily_orders") and daily_orders >= int(rules["max_daily_orders"]):
            add("max_daily_orders", SEVERITY_BLOCK,
                f"当日成交次数 {daily_orders} 已达上限 {rules['max_daily_orders']}")

        if rules.get("max_daily_amount") and daily_amount + amount > float(rules["max_daily_amount"]):
            add("max_daily_amount", SEVERITY_BLOCK,
                f"当日成交金额将达 {daily_amount + amount:,.0f}，超过上限 {float(rules['max_daily_amount']):,.0f}")

        passed = not any(v["severity"] == SEVERITY_BLOCK for v in violations)
        result = {"passed": passed, "violations": violations, "rules": rules}

        if persist:
            await self._persist_check(user_id, "order", symbol, result, amount)
        return result

    # ------------------------------------------------------------------ #
    # 账户级检查
    # ------------------------------------------------------------------ #
    async def check_account(
        self,
        user_id: str,
        equity: float,
        peak_equity: float,
        prev_equity: Optional[float],
        positions: Sequence[Dict[str, Any]] = (),
        persist: bool = True,
    ) -> Dict[str, Any]:
        """账户级风控：回撤 / 单日亏损 / 个股止损止盈。

        positions 元素需含 symbol, quantity, avg_cost, last_price, market_value。
        """
        rules = await self.get_rules(user_id)
        violations: List[Dict[str, Any]] = []
        actions: List[Dict[str, Any]] = []

        def add(rule: str, severity: str, message: str, symbol: Optional[str] = None, action: Optional[str] = None):
            item = {"rule": rule, "severity": severity, "message": message}
            if symbol:
                item["symbol"] = symbol
            violations.append(item)
            if action:
                actions.append({"symbol": symbol, "action": action, "reason": message})

        # 1. 组合回撤
        if peak_equity and peak_equity > 0 and rules.get("max_drawdown_stop"):
            drawdown = equity / peak_equity - 1.0
            if drawdown <= -abs(float(rules["max_drawdown_stop"])):
                add("max_drawdown_stop", SEVERITY_BLOCK,
                    f"组合回撤 {drawdown:.2%} 触发止损阈值 {float(rules['max_drawdown_stop']):.0%}",
                    action="liquidate_all")

        # 2. 单日亏损
        if prev_equity and prev_equity > 0 and rules.get("daily_loss_limit"):
            day_ret = equity / prev_equity - 1.0
            if day_ret <= -abs(float(rules["daily_loss_limit"])):
                add("daily_loss_limit", SEVERITY_BLOCK,
                    f"单日亏损 {day_ret:.2%} 触发上限 {float(rules['daily_loss_limit']):.0%}",
                    action="halt_today")

        # 3. 个股止损 / 止盈
        for pos in positions:
            symbol = pos.get("symbol")
            cost = float(pos.get("avg_cost") or 0)
            last = float(pos.get("last_price") or 0)
            if not symbol or cost <= 0 or last <= 0:
                continue
            ret = last / cost - 1.0

            if rules.get("stop_loss_pct") and ret <= -abs(float(rules["stop_loss_pct"])):
                add("stop_loss_pct", SEVERITY_WARN,
                    f"{symbol} 浮亏 {ret:.2%}，触发止损 {float(rules['stop_loss_pct']):.0%}",
                    symbol=symbol, action="sell")
            elif rules.get("take_profit_pct") and ret >= abs(float(rules["take_profit_pct"])):
                add("take_profit_pct", SEVERITY_WARN,
                    f"{symbol} 浮盈 {ret:.2%}，触发止盈 {float(rules['take_profit_pct']):.0%}",
                    symbol=symbol, action="sell")

        summary = {
            "equity": round(equity or 0.0, 2),
            "peak_equity": round(peak_equity or 0.0, 2),
            "drawdown": round((equity / peak_equity - 1.0) if peak_equity else 0.0, 6),
            "position_count": len(positions),
        }
        passed = not any(v["severity"] == SEVERITY_BLOCK for v in violations)
        result = {"passed": passed, "violations": violations, "actions": actions, "summary": summary, "rules": rules}

        if persist:
            await self._persist_check(user_id, "account", None, result, equity)
        return result

    # ------------------------------------------------------------------ #
    # 审计与统计
    # ------------------------------------------------------------------ #
    async def _persist_check(
        self, user_id: str, check_type: str, symbol: Optional[str], result: Dict[str, Any], amount: float
    ) -> None:
        try:
            await self.checks.insert_one({
                "user_id": user_id,
                "check_type": check_type,
                "symbol": symbol,
                "passed": result.get("passed"),
                "violations": result.get("violations", []),
                "amount": amount,
                "created_at": now_tz().isoformat(),
            })
        except Exception as e:
            logger.debug(f"风控审计写入失败: {e}")

    async def list_checks(
        self,
        user_id: str,
        passed: Optional[bool] = None,
        check_type: Optional[str] = None,
        symbol: Optional[str] = None,
        limit: int = 50,
        offset: int = 0,
    ) -> Dict[str, Any]:
        await self.initialize()
        query: Dict[str, Any] = {"user_id": user_id}
        if passed is not None:
            query["passed"] = passed
        if check_type:
            query["check_type"] = check_type
        if symbol:
            query["symbol"] = symbol

        total = await self.checks.count_documents(query)
        cursor = self.checks.find(query, {"_id": 0}).sort("created_at", -1).skip(offset).limit(limit)
        items = await cursor.to_list(length=limit)
        return {"total": total, "items": items}

    async def get_stats(self, user_id: str, days: int = 30) -> Dict[str, Any]:
        """风控检查统计（供报表页）"""
        await self.initialize()
        from datetime import timedelta

        since = (now_tz() - timedelta(days=days)).isoformat()
        pipeline = [
            {"$match": {"user_id": user_id, "created_at": {"$gte": since}}},
            {"$unwind": {"path": "$violations", "preserveNullAndEmptyArrays": True}},
            {"$group": {"_id": "$violations.rule", "count": {"$sum": 1}}},
            {"$sort": {"count": -1}},
        ]
        by_rule = await self.checks.aggregate(pipeline).to_list(None)

        total = await self.checks.count_documents({"user_id": user_id, "created_at": {"$gte": since}})
        blocked = await self.checks.count_documents(
            {"user_id": user_id, "created_at": {"$gte": since}, "passed": False}
        )

        return {
            "days": days,
            "total_checks": total,
            "blocked_count": blocked,
            "pass_rate": round(1 - blocked / total, 4) if total else 1.0,
            "by_rule": [
                {"rule": item["_id"] or "unknown", "count": item["count"]}
                for item in by_rule
                if item.get("_id")
            ],
        }


_service: Optional[RiskEngineService] = None


async def get_risk_engine_service() -> RiskEngineService:
    global _service
    if _service is None:
        _service = RiskEngineService()
        await _service.initialize()
    return _service
