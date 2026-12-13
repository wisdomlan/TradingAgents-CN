"""回测配置与结果结构"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional


# 风控默认值：全部关闭时回测为“无约束”模式
DEFAULT_RISK: Dict[str, Any] = {
    "max_position_pct": None,      # 单票最大仓位占净值比例，如 0.25
    "stop_loss_pct": None,         # 个股止损，如 0.08
    "take_profit_pct": None,       # 个股止盈，如 0.20
    "max_drawdown_stop": None,     # 组合最大回撤止损，如 0.20
    "daily_loss_limit": None,     # 单日亏损上限，如 0.05
    "enforce_t_plus_1": True,      # A 股 T+1
    "reject_limit_up_buy": True,   # 涨停时拒绝买入
}


@dataclass
class BacktestConfig:
    """一次回测的完整配置"""

    symbols: List[str]
    start_date: str
    end_date: str
    initial_cash: float = 1_000_000.0
    strategy: str = "ma_cross"
    strategy_params: Dict[str, Any] = field(default_factory=dict)

    market: str = "CN"
    adjust: str = "hfq"                 # hfq/qfq/none
    data_source: Optional[str] = None
    period: str = "daily"

    position_pct: float = 0.2           # 每个信号目标仓位占净值比例
    max_positions: int = 5
    slippage_bps: float = 0.0           # 滑点（万分之）

    risk: Dict[str, Any] = field(default_factory=dict)

    def risk_config(self) -> Dict[str, Any]:
        """合并默认风控配置"""
        merged = dict(DEFAULT_RISK)
        merged.update({k: v for k, v in (self.risk or {}).items() if v is not None or k in self.risk})
        return merged


@dataclass
class BacktestResult:
    """回测结果"""

    config: Dict[str, Any]
    metrics: Dict[str, Any]
    equity_curve: List[Dict[str, Any]]
    trades: List[Dict[str, Any]]
    positions: List[Dict[str, Any]]
    warnings: List[str] = field(default_factory=list)
    duration_seconds: float = 0.0
