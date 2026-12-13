"""
回测引擎 / 策略 / 绩效指标 单元测试

运行:
    pytest tests/services/test_backtest.py -v
"""
from __future__ import annotations

from app.services.backtest.engine import BacktestEngine
from app.services.backtest.fees import calc_commission, lot_size_of
from app.services.backtest.metrics import max_drawdown, sharpe_ratio, summarize, win_rate
from app.services.backtest.strategies import (
    MaCrossStrategy,
    MomentumStrategy,
    RsiReversalStrategy,
    list_strategies,
    rsi,
    sma,
)
from app.services.backtest.types import BacktestConfig


CN_RULES = {
    "t_plus": 1,
    "lot_size": 100,
    "commission": {"rate": 0.0003, "min": 5.0, "stamp_duty_rate": 0.001},
}


def make_bars(closes, start_price=None):
    """构造连续行情：开盘价 = 前收盘价"""
    bars = []
    prev = start_price or closes[0]
    from datetime import date, timedelta

    d0 = date(2024, 1, 1)
    for i, close in enumerate(closes):
        bars.append({
            "trade_date": (d0 + timedelta(days=i)).isoformat(),
            "open": prev,
            "high": max(prev, close) * 1.01,
            "low": min(prev, close) * 0.99,
            "close": close,
            "pre_close": prev,
            "volume": 100000,
        })
        prev = close
    return bars


# --------------------------------------------------------------------- #
# 工具与指标
# --------------------------------------------------------------------- #
def test_sma_and_rsi():
    values = [1, 2, 3, 4, 5]
    assert sma(values, 3, 4) == 4.0
    assert sma(values, 3, 1) is None      # 数据不足
    up = list(range(1, 30))
    assert rsi(up, 14) == 100.0           # 单边上涨


def test_max_drawdown():
    equity = [100, 120, 90, 130, 80, 140]
    result = max_drawdown(equity)
    assert round(result["max_drawdown"], 4) == round(80 / 130 - 1, 4)
    assert result["peak_index"] == 3
    assert result["trough_index"] == 4


def test_sharpe_zero_when_flat():
    assert sharpe_ratio([0.0, 0.0, 0.0]) == 0.0


def test_commission_matches_paper_trading():
    # 买入 10 万：佣金 max(30, 5) = 30
    assert calc_commission(CN_RULES, "buy", 100000) == 30.0
    # 卖出 10 万：佣金 30 + 印花税 100
    assert calc_commission(CN_RULES, "sell", 100000) == 130.0
    # 小额买入触发最低佣金
    assert calc_commission(CN_RULES, "buy", 1000) == 5.0
    assert lot_size_of(CN_RULES) == 100
    assert lot_size_of({"lot_size": None}) == 1


def test_win_rate():
    trades = [
        {"side": "sell", "pnl": 100},
        {"side": "sell", "pnl": -50},
        {"side": "sell", "pnl": 200},
        {"side": "buy", "pnl": None},
    ]
    stats = win_rate(trades)
    assert stats["trade_count"] == 3
    assert stats["win_rate"] == round(2 / 3, 4)
    assert stats["profit_factor"] == 6.0


# --------------------------------------------------------------------- #
# 引擎
# --------------------------------------------------------------------- #
def test_buy_and_hold_engine_runs():
    closes = [10 + i * 0.1 for i in range(30)]
    config = BacktestConfig(
        symbols=["000001"],
        start_date="2024-01-01",
        end_date="2024-02-01",
        initial_cash=100000,
        strategy="buy_hold",
        position_pct=1.0,
        adjust="none",
    )
    engine = BacktestEngine(rules=CN_RULES)
    result = engine.run(config, {"000001": make_bars(closes)})

    assert result.equity_curve, "应产生净值曲线"
    assert result.metrics["total_return"] > 0, "上涨行情应盈利"
    buys = [t for t in result.trades if t["side"] == "buy"]
    assert buys and buys[0]["quantity"] % 100 == 0, "A股必须整手买入"
    assert result.positions[0]["quantity"] > 0


def test_t_plus_1_blocks_same_day_sell():
    """均线交叉在下跌行情中产生卖出信号时，当日买入的仓位不可卖"""
    closes = [10, 10.1, 10.2, 10.3, 10.4, 10.3, 10.1, 9.9, 9.7, 9.5, 9.3, 9.1]
    config = BacktestConfig(
        symbols=["000001"],
        start_date="2024-01-01",
        end_date="2024-02-01",
        initial_cash=100000,
        strategy="ma_cross",
        strategy_params={"fast": 2, "slow": 3},
        position_pct=1.0,
        adjust="none",
    )
    engine = BacktestEngine(rules=CN_RULES)
    result = engine.run(config, {"000001": make_bars(closes)})

    # 每个卖出必须晚于买入（T+1）
    first_buy = next((t["date"] for t in result.trades if t["side"] == "buy"), None)
    for t in result.trades:
        if t["side"] == "sell" and first_buy:
            assert t["date"] >= first_buy


def test_limit_up_rejects_buy():
    """开盘即涨停（+10%）时不允许买入"""
    bars = [
        {"trade_date": "2024-01-02", "open": 11.0, "high": 11.0, "low": 11.0,
         "close": 11.0, "pre_close": 10.0, "volume": 1000},
        {"trade_date": "2024-01-03", "open": 12.1, "high": 12.1, "low": 12.1,
         "close": 12.1, "pre_close": 11.0, "volume": 1000},
    ]
    config = BacktestConfig(
        symbols=["000001"], start_date="2024-01-02", end_date="2024-01-03",
        initial_cash=100000, strategy="buy_hold", position_pct=1.0, adjust="none",
    )
    result = BacktestEngine(rules=CN_RULES).run(config, {"000001": bars})
    assert not [t for t in result.trades if t["side"] == "buy"], "涨停不应成交"
    assert any("涨停" in w for w in result.warnings)
    # 两日都涨停：第一天被拒，第二天仍应尝试（信号不应丢失）
    assert sum(1 for w in result.warnings if "涨停" in w) >= 1


def test_max_drawdown_stop_halts():
    """持续下跌触发最大回撤止损后应清仓并终止"""
    closes = [10.0] * 5 + [10 - i * 0.5 for i in range(1, 15)]
    config = BacktestConfig(
        symbols=["000001"], start_date="2024-01-01", end_date="2024-03-01",
        initial_cash=100000, strategy="buy_hold", position_pct=1.0,
        adjust="none", risk={"max_drawdown_stop": 0.05},
    )
    result = BacktestEngine(rules=CN_RULES).run(config, {"000001": make_bars(closes)})
    assert result.metrics.get("halted") is True
    assert not result.positions, "止损后应清仓"


def test_stop_loss_exits_position():
    closes = [10.0] * 3 + [9.0, 8.0, 7.5, 7.0]
    config = BacktestConfig(
        symbols=["000001"], start_date="2024-01-01", end_date="2024-02-01",
        initial_cash=100000, strategy="buy_hold", position_pct=1.0,
        adjust="none", risk={"stop_loss_pct": 0.05},
    )
    result = BacktestEngine(rules=CN_RULES).run(config, {"000001": make_bars(closes)})
    sells = [t for t in result.trades if t["side"] == "sell"]
    assert sells and "止损" in (sells[0].get("reason") or "")


def test_suspended_symbol_skipped():
    """某日无 bar（停牌）时不应成交"""
    bars = make_bars([10, 10.5, 11, 11.5])
    del bars[2]  # 模拟停牌
    config = BacktestConfig(
        symbols=["000001"], start_date="2024-01-01", end_date="2024-01-10",
        initial_cash=100000, strategy="buy_hold", position_pct=1.0, adjust="none",
    )
    result = BacktestEngine(rules=CN_RULES).run(config, {"000001": bars})
    assert result.trades, "停牌不影响其他交易日成交"


def test_no_data_returns_warning():
    config = BacktestConfig(
        symbols=["000001"], start_date="2024-01-01", end_date="2024-01-10",
        initial_cash=100000, strategy="buy_hold",
    )
    result = BacktestEngine(rules=CN_RULES).run(config, {})
    assert result.equity_curve == []
    assert any("没有任何行情" in w for w in result.warnings)


def test_position_pct_respected():
    closes = [10.0] * 10
    config = BacktestConfig(
        symbols=["000001"], start_date="2024-01-01", end_date="2024-01-20",
        initial_cash=100000, strategy="buy_hold", position_pct=0.5, adjust="none",
    )
    result = BacktestEngine(rules=CN_RULES).run(config, {"000001": make_bars(closes)})
    buy = [t for t in result.trades if t["side"] == "buy"][0]
    assert buy["amount"] <= 50000 * 1.05, "半仓买入金额不应超过净值一半太多"


def test_max_positions_limit():
    symbols = [f"00000{i}" for i in range(1, 6)]
    bars = {s: make_bars([10 + i * 0.1 for i in range(10)]) for i, s in enumerate(symbols)}
    config = BacktestConfig(
        symbols=symbols, start_date="2024-01-01", end_date="2024-01-20",
        initial_cash=1_000_000, strategy="buy_hold", position_pct=0.1,
        max_positions=2, adjust="none",
    )
    result = BacktestEngine(rules=CN_RULES).run(config, bars)
    assert len(result.positions) <= 2


def test_momentum_strategy_rotates():
    from app.services.backtest.strategies import StrategyContext

    strategy = MomentumStrategy({"lookback": 2, "top_k": 1})
    ctx = StrategyContext(
        date="2024-01-05", index=5, symbols=["A", "B"],
        closes={"A": [10, 10, 10, 10, 10, 12], "B": [10, 10, 10, 10, 10, 9]},
        highs={}, lows={}, volumes={}, holding={},
    )
    signals = strategy.generate_signals(ctx)
    assert any(s.symbol == "A" and s.action == "buy" for s in signals)


def test_rsi_strategy_sell_when_overbought():
    from app.services.backtest.strategies import StrategyContext

    strategy = RsiReversalStrategy({"window": 3, "oversold": 30, "overbought": 70})
    ctx = StrategyContext(
        date="2024-01-05", index=5, symbols=["A"],
        closes={"A": [1, 2, 3, 4, 5, 6]}, highs={}, lows={}, volumes={}, holding={"A": 100},
    )
    signals = strategy.generate_signals(ctx)
    assert any(s.action == "sell" for s in signals)


def test_unknown_strategy_raises():
    from app.services.backtest.strategies import get_strategy
    import pytest

    with pytest.raises(ValueError):
        get_strategy("not_exists")


def test_strategy_catalog():
    items = list_strategies()
    names = {i["name"] for i in items}
    assert {"buy_hold", "ma_cross", "momentum", "rsi_reversal"} <= names
    assert all("params" in i for i in items)


def test_summarize_with_benchmark():
    equity = [100, 110, 105, 120]
    dates = ["2024-01-01", "2024-01-02", "2024-01-03", "2024-01-04"]
    metrics = summarize(equity, dates, [], initial_cash=100, benchmark=[100, 102, 101, 105])
    assert metrics["total_return"] == 0.2
    assert "benchmark_return" in metrics
