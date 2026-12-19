"""
监控与报表

基于模拟盘的账户 / 持仓 / 成交 / 订单，计算：

一、账户概览
    - 净值、现金、持仓市值、已实现/未实现盈亏

二、净值曲线
    - 按日重建成交后的净值序列（初始资金 + 累计已实现盈亏 + 当日持仓市值）
    - 由于模拟盘不逐日快照，这里用“成交日”作为采样点，并在末尾追加当日实时净值

三、绩效指标
    - 总收益、年化、波动、夏普、最大回撤、胜率、盈亏比（复用回测指标实现）

四、持仓与成交分析
    - 按标的汇总的盈亏贡献、成交次数、手续费合计

五、资产分布
    - 按市场/货币/个股的市值占比

所有指标都基于 paper_* 集合，读写分离，不修改模拟盘数据。
"""
from __future__ import annotations

import logging
from collections import defaultdict
from datetime import datetime
from typing import Any, Dict, List, Optional, Sequence

from app.core.database import get_mongo_db
from app.services.performance_metrics import summarize
from app.utils.timezone import now_tz

logger = logging.getLogger(__name__)

PAPER_ACCOUNTS = "paper_accounts"
PAPER_POSITIONS = "paper_positions"
PAPER_TRADES = "paper_trades"
PAPER_ORDERS = "paper_orders"


def _date_of(value: Any) -> Optional[str]:
    """把各种时间表示统一成 YYYY-MM-DD"""
    if not value:
        return None
    if isinstance(value, str):
        return value[:10]
    if isinstance(value, (datetime,)):
        return value.strftime("%Y-%m-%d")
    try:
        return str(value)[:10]
    except Exception:
        return None


class MonitoringReportService:
    """模拟盘监控报表"""

    def __init__(self):
        self.db = None

    async def initialize(self):
        if self.db is None:
            self.db = get_mongo_db()

    # ------------------------------------------------------------------ #
    # 账户概览
    # ------------------------------------------------------------------ #
    async def get_overview(self, user_id: str) -> Dict[str, Any]:
        await self.initialize()
        account = await self.db[PAPER_ACCOUNTS].find_one({"user_id": user_id}, {"_id": 0}) or {}
        positions = await self.db[PAPER_POSITIONS].find({"user_id": user_id}, {"_id": 0}).to_list(None)

        cash_map = account.get("cash") or {}
        if not isinstance(cash_map, dict):
            cash_map = {"CNY": float(cash_map or 0)}
        realized_map = account.get("realized_pnl") or {}
        if not isinstance(realized_map, dict):
            realized_map = {"CNY": float(realized_map or 0)}

        market_value_map: Dict[str, float] = defaultdict(float)
        unrealized = 0.0
        detail: List[Dict[str, Any]] = []
        for p in positions:
            currency = p.get("currency", "CNY")
            qty = int(p.get("quantity", 0))
            cost = float(p.get("avg_cost", 0) or 0)
            last = p.get("last_price")
            last = float(last) if last else cost
            mv = last * qty
            market_value_map[currency] += mv
            pnl = (last - cost) * qty
            unrealized += pnl
            detail.append({
                "symbol": p.get("code"),
                "market": p.get("market"),
                "currency": currency,
                "quantity": qty,
                "avg_cost": cost,
                "last_price": last,
                "market_value": round(mv, 2),
                "unrealized_pnl": round(pnl, 2),
                "return_pct": round((last / cost - 1) if cost else 0.0, 6),
            })

        currencies = sorted(set(list(cash_map) + list(market_value_map)))
        equity_map = {
            c: round(float(cash_map.get(c, 0) or 0) + market_value_map.get(c, 0.0), 2)
            for c in currencies
        }

        return {
            "cash": {c: round(float(cash_map.get(c, 0) or 0), 2) for c in currencies},
            "market_value": {c: round(v, 2) for c, v in market_value_map.items()},
            "equity": equity_map,
            "realized_pnl": {c: round(float(realized_map.get(c, 0) or 0), 2) for c in currencies},
            "unrealized_pnl": round(unrealized, 2),
            "position_count": len(positions),
            "positions": sorted(detail, key=lambda x: x["market_value"], reverse=True),
            "updated_at": account.get("updated_at"),
        }

    # ------------------------------------------------------------------ #
    # 净值曲线
    # ------------------------------------------------------------------ #
    async def get_equity_curve(
        self,
        user_id: str,
        start_date: Optional[str] = None,
        end_date: Optional[str] = None,
        initial_cash: float = 1_000_000.0,
    ) -> Dict[str, Any]:
        """按成交日重建净值曲线。

        算法：
            以成交记录为基础，逐日累计已实现盈亏与手续费，
            再叠加该日持仓的收盘市值（用成交价近似，模拟盘无每日快照）。
        这是“可解释的近似”，返回值里会明确标注 approximation=True。
        """
        await self.initialize()

        query: Dict[str, Any] = {"user_id": user_id}
        if start_date or end_date:
            rng: Dict[str, Any] = {}
            if start_date:
                rng["$gte"] = start_date
            if end_date:
                rng["$lte"] = end_date + "T23:59:59"
            query["timestamp"] = rng

        trades = await self.db[PAPER_TRADES].find(query, {"_id": 0}).sort("timestamp", 1).to_list(None)

        # 按日聚合
        daily: Dict[str, Dict[str, float]] = defaultdict(lambda: {"realized": 0.0, "fee": 0.0, "trades": 0})
        holdings: Dict[str, Dict[str, Any]] = {}
        for t in trades:
            d = _date_of(t.get("timestamp"))
            if not d:
                continue
            qty = int(t.get("quantity", 0))
            price = float(t.get("price", 0) or 0)
            fee = float(t.get("commission", 0) or 0)
            pnl = float(t.get("pnl", 0) or 0)
            side = t.get("side")
            symbol = t.get("code")

            daily[d]["realized"] += pnl
            daily[d]["fee"] += fee
            daily[d]["trades"] += 1

            pos = holdings.setdefault(symbol, {"qty": 0, "cost": 0.0})
            if side == "buy":
                new_qty = pos["qty"] + qty
                pos["cost"] = (pos["cost"] * pos["qty"] + price * qty) / new_qty if new_qty else price
                pos["qty"] = new_qty
            else:
                pos["qty"] = max(0, pos["qty"] - qty)
                if pos["qty"] == 0:
                    pos["cost"] = 0.0
            pos["last_price"] = price

        # 当前持仓（用于最后一点的真实市值）
        current_positions = await self.db[PAPER_POSITIONS].find({"user_id": user_id}, {"_id": 0}).to_list(None)
        current_value = sum(float(p.get("last_price") or p.get("avg_cost") or 0) * int(p.get("quantity", 0)) for p in current_positions)

        curve: List[Dict[str, Any]] = []
        cumulative = 0.0
        for d in sorted(daily):
            cumulative += daily[d]["realized"] - daily[d]["fee"]

            # 当日收盘近似持仓市值
            mv = 0.0
            for symbol, pos in holdings.items():
                if pos["qty"] > 0:
                    mv += pos["qty"] * float(pos.get("last_price") or pos.get("cost") or 0)

            curve.append({
                "date": d,
                "equity": round(initial_cash + cumulative + mv, 2),
                "realized_pnl": round(daily[d]["realized"], 2),
                "fee": round(daily[d]["fee"], 2),
                "trades": int(daily[d]["trades"]),
            })

        # 追加当日实时点
        today = now_tz().strftime("%Y-%m-%d")
        if not curve or curve[-1]["date"] != today:
            curve.append({
                "date": today,
                "equity": round(initial_cash + cumulative + current_value, 2),
                "realized_pnl": 0.0,
                "fee": 0.0,
                "trades": 0,
            })

        equity_values = [initial_cash] + [p["equity"] for p in curve]
        dates = [curve[0]["date"] if curve else today] + [p["date"] for p in curve] if curve else [today]
        metrics = summarize(equity_values, dates, [], initial_cash)

        return {
            "approximation": True,
            "note": "模拟盘不逐日快照，曲线按成交日重建，持仓市值用最近成交价近似。",
            "initial_cash": initial_cash,
            "points": curve,
            "metrics": metrics,
        }

    # ------------------------------------------------------------------ #
    # 绩效与归因
    # ------------------------------------------------------------------ #
    async def get_performance(self, user_id: str, days: int = 90) -> Dict[str, Any]:
        await self.initialize()
        from datetime import timedelta

        since = (now_tz() - timedelta(days=days)).strftime("%Y-%m-%d")

        trades = await self.db[PAPER_TRADES].find(
            {"user_id": user_id, "timestamp": {"$gte": since}}, {"_id": 0}
        ).to_list(None)

        by_symbol: Dict[str, Dict[str, float]] = defaultdict(
            lambda: {"pnl": 0.0, "trades": 0, "fee": 0.0, "turnover": 0.0}
        )
        total_fee = 0.0
        total_turnover = 0.0
        for t in trades:
            symbol = t.get("code") or "unknown"
            pnl = float(t.get("pnl", 0) or 0)
            fee = float(t.get("commission", 0) or 0)
            amount = float(t.get("amount", 0) or 0)
            by_symbol[symbol]["pnl"] += pnl
            by_symbol[symbol]["trades"] += 1
            by_symbol[symbol]["fee"] += fee
            by_symbol[symbol]["turnover"] += amount
            total_fee += fee
            total_turnover += amount

        contributions = sorted(
            [
                {
                    "symbol": s,
                    "pnl": round(v["pnl"], 2),
                    "trades": int(v["trades"]),
                    "fee": round(v["fee"], 2),
                    "turnover": round(v["turnover"], 2),
                }
                for s, v in by_symbol.items()
            ],
            key=lambda x: x["pnl"],
            reverse=True,
        )

        stats = summarize(
            [1.0, 1.0 + sum(c["pnl"] for c in contributions) / 1_000_000.0],
            [since, now_tz().strftime("%Y-%m-%d")],
            [{"side": "sell", "pnl": c["pnl"]} for c in contributions if c["trades"]],
            1_000_000.0,
        )

        return {
            "days": days,
            "since": since,
            "trade_count": len(trades),
            "total_fee": round(total_fee, 2),
            "total_turnover": round(total_turnover, 2),
            "contributions": contributions,
            "win_rate": stats.get("win_rate"),
            "profit_factor": stats.get("profit_factor"),
        }

    # ------------------------------------------------------------------ #
    # 资产分布
    # ------------------------------------------------------------------ #
    async def get_allocation(self, user_id: str) -> Dict[str, Any]:
        overview = await self.get_overview(user_id)
        positions = overview["positions"]

        by_market: Dict[str, float] = defaultdict(float)
        by_symbol: List[Dict[str, Any]] = []
        for p in positions:
            by_market[p.get("market") or "CN"] += p["market_value"]
            by_symbol.append({"symbol": p["symbol"], "market_value": p["market_value"]})

        total_mv = sum(by_market.values()) or 0.0
        return {
            "by_market": [
                {"market": m, "market_value": round(v, 2),
                 "pct": round(v / total_mv, 4) if total_mv else 0.0}
                for m, v in sorted(by_market.items(), key=lambda x: x[1], reverse=True)
            ],
            "by_symbol": sorted(by_symbol, key=lambda x: x["market_value"], reverse=True),
            "total_market_value": round(total_mv, 2),
            "cash": overview["cash"],
        }

    # ------------------------------------------------------------------ #
    # 汇总报表
    # ------------------------------------------------------------------ #
    async def get_dashboard(
        self, user_id: str, days: int = 90, initial_cash: float = 1_000_000.0
    ) -> Dict[str, Any]:
        """一次返回报表页需要的全部数据"""
        overview = await self.get_overview(user_id)
        curve = await self.get_equity_curve(user_id, initial_cash=initial_cash)
        performance = await self.get_performance(user_id, days)
        allocation = await self.get_allocation(user_id)

        risk_stats: Dict[str, Any] = {}
        try:
            from app.services.risk_engine_service import get_risk_engine_service

            risk_service = await get_risk_engine_service()
            risk_stats = await risk_service.get_stats(user_id, days)
        except Exception as e:
            logger.debug(f"风控统计不可用: {e}")

        return {
            "overview": overview,
            "curve": curve,
            "performance": performance,
            "allocation": allocation,
            "risk": risk_stats,
            "generated_at": now_tz().isoformat(),
        }


_service: Optional[MonitoringReportService] = None


async def get_monitoring_service() -> MonitoringReportService:
    global _service
    if _service is None:
        _service = MonitoringReportService()
        await _service.initialize()
    return _service
