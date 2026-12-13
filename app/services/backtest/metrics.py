"""绩效指标

全部为纯函数，输入净值序列与成交记录，输出可读的指标字典。
无外部依赖（不依赖 numpy/pandas），便于在测试中直接使用。
"""
from __future__ import annotations

import math
from typing import Any, Dict, List, Sequence


TRADING_DAYS_PER_YEAR = 252


def _safe_div(a: float, b: float) -> float:
    return a / b if b else 0.0


def daily_returns(equity: Sequence[float]) -> List[float]:
    """净值序列 -> 日收益率序列"""
    rets: List[float] = []
    for prev, cur in zip(equity, equity[1:]):
        if prev and prev > 0:
            rets.append(cur / prev - 1.0)
        else:
            rets.append(0.0)
    return rets


def max_drawdown(equity: Sequence[float]) -> Dict[str, Any]:
    """最大回撤及其区间"""
    if not equity:
        return {"max_drawdown": 0.0, "peak_index": 0, "trough_index": 0, "recovery_index": None}

    peak = equity[0]
    peak_idx = 0
    worst = 0.0
    worst_peak = 0
    worst_trough = 0

    for i, value in enumerate(equity):
        if value > peak:
            peak = value
            peak_idx = i
        if peak > 0:
            dd = value / peak - 1.0
            if dd < worst:
                worst = dd
                worst_peak = peak_idx
                worst_trough = i

    # 回撤修复点：trough 之后首次回到 peak 净值
    recovery = None
    if worst < 0:
        peak_value = equity[worst_peak]
        for i in range(worst_trough + 1, len(equity)):
            if equity[i] >= peak_value:
                recovery = i
                break

    return {
        "max_drawdown": round(worst, 6),
        "peak_index": worst_peak,
        "trough_index": worst_trough,
        "recovery_index": recovery,
    }


def sharpe_ratio(returns: Sequence[float], risk_free: float = 0.0, periods: int = TRADING_DAYS_PER_YEAR) -> float:
    """年化夏普比率"""
    if not returns:
        return 0.0
    excess = [r - risk_free / periods for r in returns]
    mean = sum(excess) / len(excess)
    var = sum((r - mean) ** 2 for r in excess) / len(excess)
    std = math.sqrt(var)
    if std == 0:
        return 0.0
    return round(mean / std * math.sqrt(periods), 4)


def sortino_ratio(returns: Sequence[float], risk_free: float = 0.0, periods: int = TRADING_DAYS_PER_YEAR) -> float:
    """年化索提诺比率（只惩罚下行波动）"""
    if not returns:
        return 0.0
    excess = [r - risk_free / periods for r in returns]
    mean = sum(excess) / len(excess)
    downside = [r for r in excess if r < 0]
    if not downside:
        return 0.0
    dd = math.sqrt(sum(r ** 2 for r in downside) / len(downside))
    if dd == 0:
        return 0.0
    return round(mean / dd * math.sqrt(periods), 4)


def annualized_return(total_return: float, days: int) -> float:
    """按自然日折算年化收益"""
    if days <= 0:
        return 0.0
    years = days / 365.0
    if years <= 0:
        return 0.0
    base = 1.0 + total_return
    if base <= 0:
        return -1.0
    return round(base ** (1.0 / years) - 1.0, 6)


def annualized_volatility(returns: Sequence[float], periods: int = TRADING_DAYS_PER_YEAR) -> float:
    """年化波动率"""
    if len(returns) < 2:
        return 0.0
    mean = sum(returns) / len(returns)
    var = sum((r - mean) ** 2 for r in returns) / (len(returns) - 1)
    return round(math.sqrt(var) * math.sqrt(periods), 6)


def win_rate(trades: Sequence[Dict[str, Any]]) -> Dict[str, Any]:
    """按“平仓交易”统计胜率与盈亏比"""
    closed = [t for t in trades if t.get("pnl") is not None and t.get("side") == "sell"]
    if not closed:
        return {"trade_count": 0, "win_count": 0, "loss_count": 0, "win_rate": 0.0,
                "avg_win": 0.0, "avg_loss": 0.0, "profit_factor": 0.0}

    wins = [float(t["pnl"]) for t in closed if float(t["pnl"]) > 0]
    losses = [float(t["pnl"]) for t in closed if float(t["pnl"]) < 0]

    gross_win = sum(wins)
    gross_loss = -sum(losses)

    return {
        "trade_count": len(closed),
        "win_count": len(wins),
        "loss_count": len(losses),
        "win_rate": round(_safe_div(len(wins), len(closed)), 4),
        "avg_win": round(_safe_div(gross_win, len(wins)), 2) if wins else 0.0,
        "avg_loss": round(_safe_div(-gross_loss, len(losses)), 2) if losses else 0.0,
        "profit_factor": round(_safe_div(gross_win, gross_loss), 4) if gross_loss else 0.0,
    }


def summarize(
    equity: Sequence[float],
    dates: Sequence[str],
    trades: Sequence[Dict[str, Any]],
    initial_cash: float,
    benchmark: Sequence[float] | None = None,
) -> Dict[str, Any]:
    """汇总全部指标"""
    if not equity:
        return {"total_return": 0.0, "final_equity": initial_cash}

    final = equity[-1]
    total_return = _safe_div(final - initial_cash, initial_cash)
    rets = daily_returns(equity)
    dd = max_drawdown(equity)

    days = 0
    if len(dates) >= 2:
        from datetime import date
        try:
            d0 = date.fromisoformat(str(dates[0])[:10])
            d1 = date.fromisoformat(str(dates[-1])[:10])
            days = max(1, (d1 - d0).days)
        except Exception:
            days = len(equity)

    metrics: Dict[str, Any] = {
        "initial_cash": round(initial_cash, 2),
        "final_equity": round(final, 2),
        "total_return": round(total_return, 6),
        "annualized_return": annualized_return(total_return, days),
        "annualized_volatility": annualized_volatility(rets),
        "sharpe_ratio": sharpe_ratio(rets),
        "sortino_ratio": sortino_ratio(rets),
        "max_drawdown": dd["max_drawdown"],
        "max_drawdown_start": dates[dd["peak_index"]] if dd.get("peak_index") is not None and dates else None,
        "max_drawdown_end": dates[dd["trough_index"]] if dd.get("trough_index") is not None and dates else None,
        "calmar_ratio": round(_safe_div(annualized_return(total_return, days), abs(dd["max_drawdown"])), 4)
        if dd["max_drawdown"] else 0.0,
        "trading_days": len(equity),
        "trade_count": len([t for t in trades if t.get("side") == "buy"]),
    }
    metrics.update(win_rate(trades))

    if benchmark and len(benchmark) == len(equity) and benchmark[0]:
        bench_return = benchmark[-1] / benchmark[0] - 1.0
        metrics["benchmark_return"] = round(bench_return, 6)
        metrics["excess_return"] = round(total_return - bench_return, 6)

    return metrics
