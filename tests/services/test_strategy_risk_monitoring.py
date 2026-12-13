"""
策略引擎 / 风控引擎 / 监控报表 单元测试（不依赖网络与真实数据库）

运行:
    pytest tests/services/test_strategy_risk_monitoring.py -v
"""
from __future__ import annotations

from typing import Any, Dict, List

import pytest

from app.services.monitoring_service import MonitoringReportService, _date_of
from app.services.risk_engine_service import DEFAULT_RULES, RiskEngineService
from app.services.strategy_engine.service import StrategyEngineService


# --------------------------------------------------------------------- #
# 极简内存集合
# --------------------------------------------------------------------- #
def _match(doc: Dict[str, Any], query: Dict[str, Any]) -> bool:
    for key, cond in query.items():
        if key == "$or":
            if not any(_match(doc, sub) for sub in cond):
                return False
            continue
        if key == "$and":
            if not all(_match(doc, sub) for sub in cond):
                return False
            continue
        value = doc.get(key)
        if isinstance(cond, dict):
            for op, operand in cond.items():
                if op == "$gte" and not (value is not None and value >= operand):
                    return False
                if op == "$lte" and not (value is not None and value <= operand):
                    return False
                if op == "$in" and value not in operand:
                    return False
                if op == "$ne" and value == operand:
                    return False
                if op == "$regex" and not (value and str(operand).lower() in str(value).lower()):
                    return False
                if op == "$options":
                    continue
        elif value != cond:
            return False
    return True


class _Cursor:
    def __init__(self, docs: List[Dict[str, Any]]):
        self._docs = [dict(d) for d in docs]

    def sort(self, field, direction=1):
        if isinstance(field, str):
            self._docs.sort(key=lambda x: (x.get(field) is None, x.get(field)), reverse=direction < 0)
        return self

    def skip(self, n):
        self._docs = self._docs[n:]
        return self

    def limit(self, n):
        self._docs = self._docs[:n]
        return self

    async def to_list(self, length=None):
        return self._docs

    def __aiter__(self):
        self._it = iter(self._docs)
        return self

    async def __anext__(self):
        try:
            return next(self._it)
        except StopIteration:
            raise StopAsyncIteration


class _Result:
    def __init__(self, deleted=1, upserted=0, modified=1):
        self.deleted_count = deleted
        self.upserted_count = upserted
        self.modified_count = modified


class _Collection:
    def __init__(self):
        self.docs: List[Dict[str, Any]] = []

    async def create_index(self, *a, **k):
        return "idx"

    async def insert_one(self, doc):
        self.docs.append(dict(doc))
        return _Result()

    async def find_one(self, query, projection=None, sort=None):
        for d in self.docs:
            if _match(d, query):
                return dict(d)
        return None

    async def find_one_and_update(self, query, update, projection=None, return_document=True):
        for i, d in enumerate(self.docs):
            if _match(d, query):
                self.docs[i] = {**d, **update.get("$set", {})}
                return dict(self.docs[i])
        return None

    async def update_one(self, query, update, upsert=False):
        for i, d in enumerate(self.docs):
            if _match(d, query):
                self.docs[i] = {**d, **update.get("$set", {})}
                return _Result()
        if upsert:
            self.docs.append(dict(update.get("$set", {})))
        return _Result(upserted=1 if upsert else 0)

    async def delete_one(self, query):
        for i, d in enumerate(self.docs):
            if _match(d, query):
                self.docs.pop(i)
                return _Result()
        return _Result(deleted=0)

    async def delete_many(self, query):
        before = len(self.docs)
        self.docs = [d for d in self.docs if not _match(d, query)]
        return _Result(deleted=before - len(self.docs))

    async def count_documents(self, query):
        return sum(1 for d in self.docs if _match(d, query))

    def find(self, query=None, projection=None):
        return _Cursor([d for d in self.docs if _match(d, query or {})])

    def aggregate(self, pipeline):
        # 仅支持 get_stats 用到的分组管道
        docs = [d for d in self.docs if _match(d, pipeline[0]["$match"])]
        counts: Dict[str, int] = {}
        for d in docs:
            for v in d.get("violations", []) or []:
                counts[v.get("rule")] = counts.get(v.get("rule"), 0) + 1
        rows = [{"_id": k, "count": v} for k, v in counts.items()]

        class _A:
            async def to_list(self, length=None):
                return rows

        return _A()


class _DB:
    def __init__(self):
        self._c: Dict[str, _Collection] = {}

    def __getitem__(self, name):
        return self._c.setdefault(name, _Collection())


@pytest.fixture
def strategy_service():
    svc = StrategyEngineService()
    svc.db = _DB()
    svc.strategies = svc.db["strategies"]
    svc.runs = svc.db["strategy_runs"]
    return svc


@pytest.fixture
def risk_service():
    svc = RiskEngineService()
    svc.db = _DB()
    svc.rules = svc.db["risk_rules"]
    svc.checks = svc.db["risk_checks"]
    return svc


@pytest.fixture
def monitoring_service():
    svc = MonitoringReportService()
    svc.db = _DB()
    return svc


# --------------------------------------------------------------------- #
# 策略引擎
# --------------------------------------------------------------------- #
BASE_STRATEGY = {
    "name": "均线回测",
    "strategy_type": "ma_cross",
    "symbols": ["000001"],
    "params": {"fast": 5, "slow": 20},
}


@pytest.mark.asyncio
async def test_create_strategy(strategy_service):
    doc = await strategy_service.create(BASE_STRATEGY, "u1")
    assert doc["strategy_id"].startswith("st_")
    assert doc["mode"] == "backtest"
    assert doc["risk"]["stop_loss_pct"] is None
    assert doc["last_run_id"] is None


@pytest.mark.asyncio
async def test_create_strategy_invalid_type(strategy_service):
    with pytest.raises(ValueError):
        await strategy_service.create({**BASE_STRATEGY, "strategy_type": "nope"}, "u1")


@pytest.mark.asyncio
async def test_create_strategy_requires_symbols(strategy_service):
    with pytest.raises(ValueError):
        await strategy_service.create({**BASE_STRATEGY, "symbols": []}, "u1")


@pytest.mark.asyncio
async def test_create_strategy_position_pct_range(strategy_service):
    with pytest.raises(ValueError):
        await strategy_service.create({**BASE_STRATEGY, "position_pct": 1.5}, "u1")


@pytest.mark.asyncio
async def test_list_and_get_strategy(strategy_service):
    doc = await strategy_service.create(BASE_STRATEGY, "u1")
    await strategy_service.create({**BASE_STRATEGY, "name": "动量", "strategy_type": "momentum"}, "u1")
    await strategy_service.create({**BASE_STRATEGY, "name": "别人的"}, "u2")

    listed = await strategy_service.list("u1")
    assert listed["total"] == 2

    fetched = await strategy_service.get(doc["strategy_id"], "u1")
    assert fetched["name"] == "均线回测"

    # 用户隔离
    assert await strategy_service.get(doc["strategy_id"], "u2") is None


@pytest.mark.asyncio
async def test_update_strategy(strategy_service):
    doc = await strategy_service.create(BASE_STRATEGY, "u1")
    updated = await strategy_service.update(doc["strategy_id"], "u1", {"name": "改名", "capital": 500000})
    assert updated["name"] == "改名"
    assert updated["capital"] == 500000


@pytest.mark.asyncio
async def test_update_strategy_rejects_bad_mode(strategy_service):
    doc = await strategy_service.create(BASE_STRATEGY, "u1")
    with pytest.raises(ValueError):
        await strategy_service.update(doc["strategy_id"], "u1", {"mode": "invalid"})


@pytest.mark.asyncio
async def test_toggle_strategy(strategy_service):
    doc = await strategy_service.create(BASE_STRATEGY, "u1")
    toggled = await strategy_service.toggle(doc["strategy_id"], "u1", False)
    assert toggled["enabled"] is False


@pytest.mark.asyncio
async def test_delete_strategy_removes_runs(strategy_service):
    doc = await strategy_service.create(BASE_STRATEGY, "u1")
    await strategy_service.runs.insert_one({"strategy_id": doc["strategy_id"], "user_id": "u1"})
    deleted = await strategy_service.delete(doc["strategy_id"], "u1")
    assert deleted == 1
    assert await strategy_service.list_runs(doc["strategy_id"], "u1") == []


@pytest.mark.asyncio
async def test_list_strategies_filters(strategy_service):
    await strategy_service.create(BASE_STRATEGY, "u1")
    await strategy_service.create({**BASE_STRATEGY, "name": "实盘策略", "mode": "paper"}, "u1")

    by_mode = await strategy_service.list("u1", mode="paper")
    assert by_mode["total"] == 1

    by_keyword = await strategy_service.list("u1", keyword="均线")
    assert by_keyword["total"] == 1


# --------------------------------------------------------------------- #
# 风控引擎
# --------------------------------------------------------------------- #
@pytest.mark.asyncio
async def test_default_rules_when_empty(risk_service):
    rules = await risk_service.get_rules("u1")
    assert rules["max_positions"] == DEFAULT_RULES["max_positions"]
    assert rules["enabled"] is True


@pytest.mark.asyncio
async def test_update_rules_validation(risk_service):
    with pytest.raises(ValueError):
        await risk_service.update_rules("u1", {"max_position_pct": 2.0})

    rules = await risk_service.update_rules("u1", {"max_positions": 3, "blacklist": ["600519"]})
    assert rules["max_positions"] == 3
    assert rules["blacklist"] == ["600519"]


@pytest.mark.asyncio
async def test_check_order_passes(risk_service):
    result = await risk_service.check_order(
        user_id="u1", symbol="000001", side="buy", quantity=100, price=10.0,
        equity=1_000_000, position_value=0, position_count=0,
    )
    assert result["passed"] is True
    assert result["violations"] == []


@pytest.mark.asyncio
async def test_check_order_blocks_blacklist(risk_service):
    await risk_service.update_rules("u1", {"blacklist": ["000001"]})
    result = await risk_service.check_order(
        user_id="u1", symbol="000001", side="buy", quantity=100, price=10.0, equity=1_000_000,
    )
    assert result["passed"] is False
    assert any(v["rule"] == "blacklist" for v in result["violations"])


@pytest.mark.asyncio
async def test_check_order_blocks_large_amount(risk_service):
    await risk_service.update_rules("u1", {"max_order_amount": 1000})
    result = await risk_service.check_order(
        user_id="u1", symbol="000001", side="buy", quantity=1000, price=10.0, equity=1_000_000,
    )
    assert any(v["rule"] == "max_order_amount" for v in result["violations"])


@pytest.mark.asyncio
async def test_check_order_blocks_position_pct(risk_service):
    await risk_service.update_rules("u1", {"max_position_pct": 0.1})
    result = await risk_service.check_order(
        user_id="u1", symbol="000001", side="buy", quantity=1000, price=100.0,
        equity=100_000, position_value=0,
    )
    assert any(v["rule"] == "max_position_pct" for v in result["violations"])


@pytest.mark.asyncio
async def test_check_order_blocks_max_positions(risk_service):
    await risk_service.update_rules("u1", {"max_positions": 2})
    result = await risk_service.check_order(
        user_id="u1", symbol="000001", side="buy", quantity=100, price=10.0,
        equity=1_000_000, position_value=0, position_count=2,
    )
    assert any(v["rule"] == "max_positions" for v in result["violations"])


@pytest.mark.asyncio
async def test_check_order_blocks_daily_limits(risk_service):
    await risk_service.update_rules("u1", {"max_daily_orders": 5, "max_daily_amount": 10000})
    result = await risk_service.check_order(
        user_id="u1", symbol="000001", side="buy", quantity=100, price=10.0,
        equity=1_000_000, daily_orders=5, daily_amount=9500,
    )
    rules_hit = {v["rule"] for v in result["violations"]}
    assert "max_daily_orders" in rules_hit
    assert "max_daily_amount" in rules_hit


@pytest.mark.asyncio
async def test_check_order_sell_not_limited_by_position(risk_service):
    """卖出不受单票仓位与持仓数限制"""
    await risk_service.update_rules("u1", {"max_position_pct": 0.01, "max_positions": 1})
    result = await risk_service.check_order(
        user_id="u1", symbol="000001", side="sell", quantity=100, price=10.0,
        equity=1_000_000, position_value=100000, position_count=5,
    )
    assert result["passed"] is True


@pytest.mark.asyncio
async def test_check_order_skipped_when_disabled(risk_service):
    await risk_service.update_rules("u1", {"enabled": False, "max_order_amount": 1})
    result = await risk_service.check_order(
        user_id="u1", symbol="000001", side="buy", quantity=1000, price=100.0,
    )
    assert result["passed"] is True
    assert result.get("skipped") is True


@pytest.mark.asyncio
async def test_check_order_persists_audit(risk_service):
    await risk_service.check_order(
        user_id="u1", symbol="000001", side="buy", quantity=100, price=10.0, equity=1_000_000,
    )
    assert len(risk_service.checks.docs) == 1
    assert risk_service.checks.docs[0]["check_type"] == "order"


@pytest.mark.asyncio
async def test_check_account_drawdown(risk_service):
    await risk_service.update_rules("u1", {"max_drawdown_stop": 0.1})
    result = await risk_service.check_account(
        user_id="u1", equity=850_000, peak_equity=1_000_000, prev_equity=900_000,
    )
    assert result["passed"] is False
    assert any(v["rule"] == "max_drawdown_stop" for v in result["violations"])
    assert any(a["action"] == "liquidate_all" for a in result["actions"])


@pytest.mark.asyncio
async def test_check_account_daily_loss(risk_service):
    await risk_service.update_rules("u1", {"daily_loss_limit": 0.05, "max_drawdown_stop": 0.5})
    result = await risk_service.check_account(
        user_id="u1", equity=940_000, peak_equity=1_000_000, prev_equity=1_000_000,
    )
    assert any(v["rule"] == "daily_loss_limit" for v in result["violations"])


@pytest.mark.asyncio
async def test_check_account_stop_loss_position(risk_service):
    await risk_service.update_rules("u1", {"stop_loss_pct": 0.08})
    positions = [{"symbol": "000001", "quantity": 100, "avg_cost": 10.0, "last_price": 9.0, "market_value": 900}]
    result = await risk_service.check_account(
        user_id="u1", equity=100_000, peak_equity=100_000, prev_equity=100_000, positions=positions,
    )
    assert any(v["rule"] == "stop_loss_pct" for v in result["violations"])
    assert any(a["action"] == "sell" for a in result["actions"])
    # 止损是警告，不阻断
    assert result["passed"] is True


@pytest.mark.asyncio
async def test_check_account_take_profit(risk_service):
    await risk_service.update_rules("u1", {"take_profit_pct": 0.2})
    positions = [{"symbol": "000001", "quantity": 100, "avg_cost": 10.0, "last_price": 13.0, "market_value": 1300}]
    result = await risk_service.check_account(
        user_id="u1", equity=100_000, peak_equity=100_000, prev_equity=100_000, positions=positions,
    )
    assert any(v["rule"] == "take_profit_pct" for v in result["violations"])


@pytest.mark.asyncio
async def test_list_checks_and_stats(risk_service):
    await risk_service.update_rules("u1", {"blacklist": ["000001"]})
    await risk_service.check_order(user_id="u1", symbol="000001", side="buy", quantity=100, price=10.0)
    await risk_service.check_order(user_id="u1", symbol="000002", side="buy", quantity=100, price=10.0)

    listed = await risk_service.list_checks("u1")
    assert listed["total"] == 2

    blocked = await risk_service.list_checks("u1", passed=False)
    assert blocked["total"] == 1

    stats = await risk_service.get_stats("u1")
    assert stats["total_checks"] == 2
    assert stats["blocked_count"] == 1
    assert stats["pass_rate"] == 0.5
    assert any(r["rule"] == "blacklist" for r in stats["by_rule"])


# --------------------------------------------------------------------- #
# 监控报表
# --------------------------------------------------------------------- #
def test_date_of():
    assert _date_of("2024-01-05T10:00:00") == "2024-01-05"
    assert _date_of(None) is None


@pytest.mark.asyncio
async def test_overview_empty(monitoring_service):
    overview = await monitoring_service.get_overview("u1")
    assert overview["position_count"] == 0
    assert overview["unrealized_pnl"] == 0


@pytest.mark.asyncio
async def test_overview_with_positions(monitoring_service):
    db = monitoring_service.db
    await db["paper_accounts"].insert_one({"user_id": "u1", "cash": {"CNY": 100_000.0}, "realized_pnl": {"CNY": 500.0}})
    await db["paper_positions"].insert_one({
        "user_id": "u1", "code": "000001", "market": "CN", "currency": "CNY",
        "quantity": 1000, "avg_cost": 10.0, "last_price": 11.0,
    })
    overview = await monitoring_service.get_overview("u1")
    assert overview["equity"]["CNY"] == 111_000.0
    assert overview["unrealized_pnl"] == 1000.0
    assert overview["positions"][0]["return_pct"] == 0.1


@pytest.mark.asyncio
async def test_equity_curve_rebuilds_from_trades(monitoring_service):
    db = monitoring_service.db
    await db["paper_trades"].insert_one({
        "user_id": "u1", "code": "000001", "side": "buy", "quantity": 100,
        "price": 10.0, "amount": 1000.0, "commission": 5.0, "pnl": 0.0,
        "timestamp": "2024-01-02T09:30:00",
    })
    await db["paper_trades"].insert_one({
        "user_id": "u1", "code": "000001", "side": "sell", "quantity": 100,
        "price": 12.0, "amount": 1200.0, "commission": 6.0, "pnl": 194.0,
        "timestamp": "2024-01-05T14:00:00",
    })

    curve = await monitoring_service.get_equity_curve("u1", initial_cash=100_000)
    assert curve["approximation"] is True
    assert len(curve["points"]) >= 2
    dates = [p["date"] for p in curve["points"]]
    assert "2024-01-02" in dates and "2024-01-05" in dates
    # 最后一点包含累计已实现盈亏
    assert curve["metrics"]["initial_cash"] == 100_000


@pytest.mark.asyncio
async def test_performance_contributions(monitoring_service):
    db = monitoring_service.db
    from app.utils.timezone import now_tz
    from datetime import timedelta

    recent = (now_tz() - timedelta(days=1)).strftime("%Y-%m-%dT14:00:00")
    for pnl, code in ((100.0, "000001"), (-50.0, "600519"), (30.0, "000001")):
        await db["paper_trades"].insert_one({
            "user_id": "u1", "code": code, "side": "sell", "quantity": 100,
            "price": 10.0, "amount": 1000.0, "commission": 5.0, "pnl": pnl,
            "timestamp": recent,
        })

    perf = await monitoring_service.get_performance("u1")
    assert perf["trade_count"] == 3
    assert perf["total_fee"] == 15.0
    assert perf["total_turnover"] == 3000.0
    assert perf["contributions"][0]["symbol"] == "000001"
    assert perf["contributions"][0]["pnl"] == 130.0


@pytest.mark.asyncio
async def test_allocation(monitoring_service):
    db = monitoring_service.db
    await db["paper_accounts"].insert_one({"user_id": "u1", "cash": {"CNY": 1000.0}})
    await db["paper_positions"].insert_one({
        "user_id": "u1", "code": "000001", "market": "CN", "currency": "CNY",
        "quantity": 100, "avg_cost": 10.0, "last_price": 20.0,
    })
    alloc = await monitoring_service.get_allocation("u1")
    assert alloc["total_market_value"] == 2000.0
    assert alloc["by_market"][0]["market"] == "CN"
    assert alloc["by_market"][0]["pct"] == 1.0


@pytest.mark.asyncio
async def test_dashboard_aggregates(monitoring_service):
    db = monitoring_service.db
    from app.utils.timezone import now_tz
    from datetime import timedelta

    recent = (now_tz() - timedelta(days=1)).strftime("%Y-%m-%dT14:00:00")
    await db["paper_accounts"].insert_one({"user_id": "u1", "cash": {"CNY": 5000.0}})
    await db["paper_trades"].insert_one({
        "user_id": "u1", "code": "000001", "side": "sell", "quantity": 100,
        "price": 10.0, "amount": 1000.0, "commission": 5.0, "pnl": 50.0,
        "timestamp": recent,
    })

    dash = await monitoring_service.get_dashboard("u1")
    assert set(["overview", "curve", "performance", "allocation", "generated_at"]) <= set(dash)
    assert dash["performance"]["trade_count"] == 1
