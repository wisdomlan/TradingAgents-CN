"""内置策略

策略只接收“截至当前 bar 的历史数据”，返回信号列表；
由 engine 决定何时、以什么价格、多少仓位成交，从而保证
策略层不可能接触到未来数据。

新增策略：
1. 继承 Strategy，实现 generate_signals
2. 在 STRATEGIES 中注册，前端会自动出现该选项
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Sequence


@dataclass
class Signal:
    """策略输出的单一标的信号"""

    symbol: str
    action: str                      # buy / sell
    reason: str = ""
    strength: float = 1.0             # 0~1，用于按信号强度分配仓位


@dataclass
class StrategyContext:
    """策略可见的上下文（严格限制在过去数据）"""

    date: str
    index: int
    symbols: Sequence[str]
    closes: Dict[str, List[float]]    # 每个标的历史收盘价，长度 = index+1
    highs: Dict[str, List[float]]
    lows: Dict[str, List[float]]
    volumes: Dict[str, List[float]]
    holding: Dict[str, int]           # 当前持仓股数
    today_symbols: Sequence[str] = ()  # 当日有成交（非停牌）的标的

    def price_history(self, symbol: str) -> List[float]:
        return self.closes.get(symbol) or []


class Strategy:
    """策略基类"""

    name: str = "base"
    label: str = "基础策略"
    description: str = ""
    # 参数描述，供前端动态渲染表单
    params_schema: List[Dict[str, Any]] = []

    def __init__(self, params: Optional[Dict[str, Any]] = None):
        self.params = dict(self.default_params())
        self.params.update({k: v for k, v in (params or {}).items() if v is not None})

    @classmethod
    def default_params(cls) -> Dict[str, Any]:
        return {p["name"]: p.get("default") for p in cls.params_schema}

    def p(self, key: str) -> Any:
        return self.params.get(key)

    def warmup(self) -> int:
        """需要多少根 bar 才能产生第一个信号"""
        return 1

    def generate_signals(self, ctx: StrategyContext) -> List[Signal]:
        raise NotImplementedError


# --------------------------------------------------------------------- #
# 工具函数
# --------------------------------------------------------------------- #
def sma(values: Sequence[float], window: int, end: int) -> Optional[float]:
    """截至 end（含）的简单移动平均"""
    if window <= 0 or end + 1 < window:
        return None
    window_values = values[end - window + 1: end + 1]
    if len(window_values) < window:
        return None
    return sum(window_values) / window


def rsi(values: Sequence[float], window: int = 14, end: Optional[int] = None) -> Optional[float]:
    """Wilder RSI"""
    end = len(values) - 1 if end is None else end
    if end + 1 <= window:
        return None
    gains, losses = 0.0, 0.0
    for i in range(end - window + 1, end + 1):
        change = values[i] - values[i - 1]
        if change >= 0:
            gains += change
        else:
            losses -= change
    avg_gain = gains / window
    avg_loss = losses / window
    if avg_loss == 0:
        return 100.0
    rs = avg_gain / avg_loss
    return 100.0 - 100.0 / (1.0 + rs)


# --------------------------------------------------------------------- #
# 具体策略
# --------------------------------------------------------------------- #
class BuyAndHoldStrategy(Strategy):
    name = "buy_hold"
    label = "买入持有"
    description = "首个交易日等权买入全部标的并持有至结束，作为基准策略。"
    params_schema: List[Dict[str, Any]] = []

    def __init__(self, params: Optional[Dict[str, Any]] = None):
        super().__init__(params)
        # 记录已买入过的标的，避免停牌导致信号丢失后反复补买
        self._bought: set = set()

    def warmup(self) -> int:
        return 0  # 第一个交易日即可建仓

    def generate_signals(self, ctx: StrategyContext) -> List[Signal]:
        signals: List[Signal] = []
        today = set(ctx.today_symbols)
        for symbol in ctx.symbols:
            if symbol in self._bought:
                continue
            if ctx.holding.get(symbol, 0) > 0:
                self._bought.add(symbol)
                continue
            if symbol not in today:
                continue  # 当日停牌，等下一根 bar
            self._bought.add(symbol)
            signals.append(Signal(symbol, "buy", "买入持有"))
        return signals


class MaCrossStrategy(Strategy):
    name = "ma_cross"
    label = "均线交叉"
    description = "短期均线上穿长期均线买入，下穿卖出（金叉/死叉）。"
    params_schema = [
        {"name": "fast", "label": "快线周期", "type": "int", "default": 5, "min": 2, "max": 120},
        {"name": "slow", "label": "慢线周期", "type": "int", "default": 20, "min": 3, "max": 250},
    ]

    def warmup(self) -> int:
        return int(self.p("slow") or 20) + 1

    def generate_signals(self, ctx: StrategyContext) -> List[Signal]:
        fast = int(self.p("fast") or 5)
        slow = int(self.p("slow") or 20)
        if fast >= slow:
            fast, slow = min(fast, slow - 1) if slow > 2 else 2, slow

        signals: List[Signal] = []
        for symbol in ctx.symbols:
            closes = ctx.price_history(symbol)
            i = len(closes) - 1
            if i < slow:
                continue
            fast_now = sma(closes, fast, i)
            slow_now = sma(closes, slow, i)
            fast_prev = sma(closes, fast, i - 1)
            slow_prev = sma(closes, slow, i - 1)
            if None in (fast_now, slow_now, fast_prev, slow_prev):
                continue
            held = ctx.holding.get(symbol, 0) > 0
            if fast_prev <= slow_prev and fast_now > slow_now and not held:
                signals.append(Signal(symbol, "buy", f"金叉 MA{fast}/MA{slow}"))
            elif fast_prev >= slow_prev and fast_now < slow_now and held:
                signals.append(Signal(symbol, "sell", f"死叉 MA{fast}/MA{slow}"))
        return signals


class MomentumStrategy(Strategy):
    name = "momentum"
    label = "动量轮动"
    description = "按 N 日涨幅排序，买入排名前 k 的标的，卖出跌出榜单的持仓。"
    params_schema = [
        {"name": "lookback", "label": "动量窗口(日)", "type": "int", "default": 20, "min": 2, "max": 250},
        {"name": "top_k", "label": "持有数量", "type": "int", "default": 3, "min": 1, "max": 50},
        {"name": "min_return", "label": "最低涨幅阈值", "type": "float", "default": 0.0, "min": -1, "max": 1},
    ]

    def warmup(self) -> int:
        return int(self.p("lookback") or 20) + 1

    def generate_signals(self, ctx: StrategyContext) -> List[Signal]:
        lookback = int(self.p("lookback") or 20)
        top_k = int(self.p("top_k") or 3)
        min_return = float(self.p("min_return") or 0.0)

        ranking = []
        for symbol in ctx.symbols:
            closes = ctx.price_history(symbol)
            if len(closes) <= lookback:
                continue
            past = closes[-1 - lookback]
            if not past:
                continue
            ranking.append((symbol, closes[-1] / past - 1.0))

        ranking.sort(key=lambda x: x[1], reverse=True)
        winners = [s for s, r in ranking[:top_k] if r >= min_return]

        signals: List[Signal] = []
        for symbol in winners:
            if ctx.holding.get(symbol, 0) <= 0:
                signals.append(Signal(symbol, "buy", "动量前十"))
        for symbol, held in ctx.holding.items():
            if held > 0 and symbol not in winners:
                signals.append(Signal(symbol, "sell", "动量跌出榜单"))
        return signals


class RsiReversalStrategy(Strategy):
    name = "rsi_reversal"
    label = "RSI 均值回归"
    description = "RSI 低于超卖阈值买入，高于超买阈值卖出。"
    params_schema = [
        {"name": "window", "label": "RSI 周期", "type": "int", "default": 14, "min": 2, "max": 100},
        {"name": "oversold", "label": "超卖阈值", "type": "int", "default": 30, "min": 1, "max": 50},
        {"name": "overbought", "label": "超买阈值", "type": "int", "default": 70, "min": 50, "max": 99},
    ]

    def warmup(self) -> int:
        return int(self.p("window") or 14) + 1

    def generate_signals(self, ctx: StrategyContext) -> List[Signal]:
        window = int(self.p("window") or 14)
        oversold = float(self.p("oversold") or 30)
        overbought = float(self.p("overbought") or 70)

        signals: List[Signal] = []
        for symbol in ctx.symbols:
            closes = ctx.price_history(symbol)
            value = rsi(closes, window)
            if value is None:
                continue
            held = ctx.holding.get(symbol, 0) > 0
            if value <= oversold and not held:
                signals.append(Signal(symbol, "buy", f"RSI={value:.1f} 超卖"))
            elif value >= overbought and held:
                signals.append(Signal(symbol, "sell", f"RSI={value:.1f} 超买"))
        return signals


STRATEGIES: Dict[str, type] = {
    BuyAndHoldStrategy.name: BuyAndHoldStrategy,
    MaCrossStrategy.name: MaCrossStrategy,
    MomentumStrategy.name: MomentumStrategy,
    RsiReversalStrategy.name: RsiReversalStrategy,
}


def get_strategy(name: str, params: Optional[Dict[str, Any]] = None) -> Strategy:
    cls = STRATEGIES.get(name)
    if cls is None:
        raise ValueError(f"未知策略: {name}")
    return cls(params)


def list_strategies() -> List[Dict[str, Any]]:
    """供前端渲染策略选择器"""
    return [
        {
            "name": cls.name,
            "label": cls.label,
            "description": cls.description,
            "params": cls.params_schema,
        }
        for cls in STRATEGIES.values()
    ]
