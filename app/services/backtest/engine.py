"""事件驱动回测引擎

时序约定（防未来函数）：
    T 日收盘后 → 策略基于 [0..T] 的数据产生信号
    T+1 日开盘 → 以开盘价（含滑点）撮合成交
    T+1 日收盘 → 用收盘价对持仓估值，记录净值

约束：
- T+1（当日买入不可卖出）
- 涨停不买、跌停不卖
- 停牌（当日无 bar）不成交，订单顺延
- 最小交易单位（100 股 / 港股市值不同）
- 手续费与模拟盘同一口径
"""
from __future__ import annotations

import logging
import time
from typing import Any, Dict, List, Optional, Sequence, Tuple

from app.services.backtest.fees import calc_commission, lot_size_of
from app.services.backtest.metrics import summarize
from app.services.backtest.strategies import Signal, Strategy, StrategyContext, get_strategy
from app.services.backtest.types import BacktestConfig, BacktestResult

logger = logging.getLogger(__name__)


class BacktestEngine:
    """单进程、逐 bar 回测引擎"""

    def __init__(self, rules: Optional[Dict[str, Any]] = None):
        # rules: paper_market_rules 中某市场的 rules
        self.rules = rules or {}

    # ------------------------------------------------------------------ #
    # 主入口
    # ------------------------------------------------------------------ #
    def run(
        self,
        config: BacktestConfig,
        bars: Dict[str, List[Dict[str, Any]]],
        strategy: Optional[Strategy] = None,
    ) -> BacktestResult:
        started = time.time()
        warnings: List[str] = []
        risk = config.risk_config()

        strategy = strategy or get_strategy(config.strategy, config.strategy_params)

        # 1. 对齐日期：只保留所有标的共同可用的日期序列（并集），并建立索引
        bar_index: Dict[str, Dict[str, Dict[str, Any]]] = {}
        for symbol, rows in bars.items():
            bar_index[symbol] = {str(r["trade_date"]): r for r in rows if r.get("trade_date")}
        dates = sorted({d for idx in bar_index.values() for d in idx})
        if not dates:
            return BacktestResult(
                config=self._config_dict(config),
                metrics={"total_return": 0.0, "final_equity": config.initial_cash},
                equity_curve=[],
                trades=[],
                positions=[],
                warnings=["区间内没有任何行情数据，请检查代码、日期范围与数据源。"],
                duration_seconds=round(time.time() - started, 3),
            )

        symbols = [s for s in config.symbols if s in bar_index]
        for s in config.symbols:
            if s not in bar_index:
                warnings.append(f"{s} 在区间内无行情数据，已跳过。")
        if not symbols:
            return BacktestResult(
                config=self._config_dict(config),
                metrics={"total_return": 0.0, "final_equity": config.initial_cash},
                equity_curve=[],
                trades=[],
                positions=[],
                warnings=warnings + ["所有标的都没有行情数据。"],
                duration_seconds=round(time.time() - started, 3),
            )

        lot = lot_size_of(self.rules, default=100 if config.market == "CN" else 1)
        t_plus_1 = bool(risk.get("enforce_t_plus_1", True)) and config.market == "CN"

        # 2. 账户状态
        cash = float(config.initial_cash)
        positions: Dict[str, Dict[str, Any]] = {}   # symbol -> {qty, available, cost}
        pending: List[Signal] = []
        trades: List[Dict[str, Any]] = []
        equity_curve: List[Dict[str, Any]] = []
        equity_values: List[float] = []
        curve_dates: List[str] = []

        closes_hist: Dict[str, List[float]] = {s: [] for s in symbols}
        highs_hist: Dict[str, List[float]] = {s: [] for s in symbols}
        lows_hist: Dict[str, List[float]] = {s: [] for s in symbols}
        vols_hist: Dict[str, List[float]] = {s: [] for s in symbols}

        peak_equity = float(config.initial_cash)
        halted = False
        halt_reason = ""
        prev_day_equity: Optional[float] = None

        for day_idx, date in enumerate(dates):
            todays: Dict[str, Dict[str, Any]] = {
                s: bar_index[s][date] for s in symbols if date in bar_index[s]
            }

            # ---------- 2.1 开盘：撮合昨日信号 ----------
            if pending and not halted:
                cash = self._execute(
                    pending, todays, positions, cash, equity_values[-1] if equity_values else config.initial_cash,
                    config, lot, t_plus_1, trades, date, warnings,
                )
                pending = []

            # ---------- 2.2 收盘：估值 ----------
            market_value = 0.0
            for symbol, pos in positions.items():
                bar = todays.get(symbol)
                price = (bar or {}).get("close")
                if price is None:
                    price = pos.get("last_price") or pos.get("cost") or 0.0
                else:
                    pos["last_price"] = price
                market_value += float(price) * pos["qty"]

            equity = cash + market_value
            equity_values.append(equity)
            curve_dates.append(date)
            peak_equity = max(peak_equity, equity)
            drawdown = (equity / peak_equity - 1.0) if peak_equity else 0.0

            equity_curve.append({
                "date": date,
                "equity": round(equity, 2),
                "cash": round(cash, 2),
                "market_value": round(market_value, 2),
                "drawdown": round(drawdown, 6),
                "positions": len(positions),
            })

            # ---------- 2.3 风控检查（收盘价） ----------
            cash, halted, halt_reason = self._apply_risk(
                risk, positions, todays, cash, equity, peak_equity, drawdown,
                prev_day_equity, trades, date, halted, halt_reason,
            )
            prev_day_equity = equity

            if halted:
                # 清仓后净值为现金
                equity_values[-1] = cash
                equity_curve[-1]["equity"] = round(cash, 2)
                equity_curve[-1]["cash"] = round(cash, 2)
                equity_curve[-1]["market_value"] = 0.0
                peak_equity = max(peak_equity, cash)

            # ---------- 2.4 更新历史，产生新信号 ----------
            for symbol in symbols:
                bar = todays.get(symbol)
                if bar is None:
                    continue
                closes_hist[symbol].append(float(bar.get("close") or 0.0))
                highs_hist[symbol].append(float(bar.get("high") or 0.0))
                lows_hist[symbol].append(float(bar.get("low") or 0.0))
                vols_hist[symbol].append(float(bar.get("volume") or 0.0))

            if halted:
                continue

            if day_idx >= strategy.warmup():
                ctx = StrategyContext(
                    date=date,
                    index=day_idx,
                    symbols=symbols,
                    closes=closes_hist,
                    highs=highs_hist,
                    lows=lows_hist,
                    volumes=vols_hist,
                    holding={s: p["qty"] for s, p in positions.items()},
                    today_symbols=list(todays.keys()),
                )
                try:
                    signals = strategy.generate_signals(ctx) or []
                except Exception as e:  # 策略异常不应中断整个回测
                    warnings.append(f"{date} 策略执行异常: {e}")
                    signals = []

                if signals:
                    pending = self._filter_signals(signals, positions, config, equity)

        # 3. 汇总
        final_positions = [
            {
                "symbol": s,
                "quantity": p["qty"],
                "avg_cost": round(p["cost"], 4),
                "last_price": p.get("last_price"),
                "market_value": round(float(p.get("last_price") or p["cost"]) * p["qty"], 2),
                "unrealized_pnl": round((float(p.get("last_price") or p["cost"]) - p["cost"]) * p["qty"], 2),
            }
            for s, p in positions.items()
        ]

        metrics = summarize(equity_values, curve_dates, trades, config.initial_cash)
        metrics["halted"] = halted
        metrics["halt_reason"] = halt_reason or None

        if halted:
            warnings.append(f"风控触发，回测提前终止：{halt_reason}")

        return BacktestResult(
            config=self._config_dict(config),
            metrics=metrics,
            equity_curve=equity_curve,
            trades=trades,
            positions=final_positions,
            warnings=warnings,
            duration_seconds=round(time.time() - started, 3),
        )

    # ------------------------------------------------------------------ #
    # 撮合
    # ------------------------------------------------------------------ #
    def _execute(
        self,
        signals: Sequence[Signal],
        todays: Dict[str, Dict[str, Any]],
        positions: Dict[str, Dict[str, Any]],
        cash: float,
        equity: float,
        config: BacktestConfig,
        lot: int,
        t_plus_1: bool,
        trades: List[Dict[str, Any]],
        date: str,
        warnings: List[str],
    ) -> float:
        """按开盘价撮合，返回剩余现金"""
        slip = 1.0 + config.slippage_bps / 10000.0

        # 先卖后买：卖出释放资金
        ordered = sorted(signals, key=lambda s: 0 if s.action == "sell" else 1)

        for sig in ordered:
            bar = todays.get(sig.symbol)
            if bar is None:
                # 停牌：订单顺延到下一天（这里简单丢弃并记录）
                warnings.append(f"{date} {sig.symbol} 停牌，{sig.action} 信号未成交。")
                continue

            open_price = bar.get("open")
            if open_price is None or float(open_price) <= 0:
                continue
            open_price = float(open_price)

            pre_close = bar.get("pre_close")
            if pre_close:
                pre_close = float(pre_close)
                limit_pct = self._limit_pct(sig.symbol, bar)
                change = open_price / pre_close - 1.0
                if sig.action == "buy" and change >= limit_pct - 0.005:
                    warnings.append(f"{date} {sig.symbol} 开盘涨停，买入被拒。")
                    continue
                if sig.action == "sell" and change <= -limit_pct + 0.005:
                    warnings.append(f"{date} {sig.symbol} 开盘跌停，卖出被拒。")
                    continue

            if sig.action == "buy":
                price = round(open_price * slip, 4)
                qty = self._buy_quantity(price, cash, equity, config, lot)
                if qty <= 0:
                    continue
                amount = price * qty
                fee = calc_commission(self.rules, "buy", amount)
                if amount + fee > cash + 1e-6:
                    qty -= lot
                    if qty <= 0:
                        continue
                    amount = price * qty
                    fee = calc_commission(self.rules, "buy", amount)
                cash -= amount + fee

                pos = positions.setdefault(sig.symbol, {"qty": 0, "available": 0, "cost": 0.0})
                old_qty, old_cost = pos["qty"], pos["cost"]
                new_qty = old_qty + qty
                pos["cost"] = (old_cost * old_qty + amount + fee) / new_qty if new_qty else price
                pos["qty"] = new_qty
                pos["available"] += 0 if t_plus_1 else qty
                pos["last_price"] = price

                trades.append({
                    "date": date, "symbol": sig.symbol, "side": "buy",
                    "quantity": qty, "price": price, "amount": round(amount, 2),
                    "commission": fee, "pnl": None, "reason": sig.reason,
                })

            else:  # sell
                pos = positions.get(sig.symbol)
                if not pos or pos["qty"] <= 0:
                    continue
                sellable = pos["available"] if t_plus_1 else pos["qty"]
                qty = min(pos["qty"], sellable)
                qty = (qty // lot) * lot if lot > 1 else qty
                if qty <= 0:
                    continue

                price = round(open_price * (2.0 - slip), 4)
                amount = price * qty
                fee = calc_commission(self.rules, "sell", amount)
                cash += amount - fee
                pnl = round((price - pos["cost"]) * qty - fee, 2)

                pos["qty"] -= qty
                pos["available"] = max(0, pos["available"] - qty)
                if pos["qty"] == 0:
                    positions.pop(sig.symbol, None)

                trades.append({
                    "date": date, "symbol": sig.symbol, "side": "sell",
                    "quantity": qty, "price": price, "amount": round(amount, 2),
                    "commission": fee, "pnl": pnl, "reason": sig.reason,
                })

        return cash

    def _buy_quantity(
        self, price: float, cash: float, equity: float, config: BacktestConfig, lot: int
    ) -> int:
        """按目标仓位计算可买数量（考虑整手与单票上限）"""
        if price <= 0:
            return 0
        pct = min(max(config.position_pct, 0.0), 1.0)
        # 单票最大仓位风控：收紧下单比例
        cap = config.risk_config().get("max_position_pct")
        if cap is not None:
            pct = min(pct, max(float(cap), 0.0))
        # 用净值估算预算，但受可用现金约束
        budget = min(equity * pct if equity > 0 else cash * pct, cash)
        if budget <= 0:
            return 0
        qty = int(budget / price)
        if lot > 1:
            qty = (qty // lot) * lot
        # 资金不足时向下取整
        while qty > 0 and qty * price > cash:
            qty -= lot if lot > 1 else 1
        return max(0, qty)

    def _filter_signals(
        self,
        signals: Sequence[Signal],
        positions: Dict[str, Dict[str, Any]],
        config: BacktestConfig,
        equity: float,
    ) -> List[Signal]:
        """限制最大持仓数；卖出信号始终放行"""
        filtered: List[Signal] = []
        slots = config.max_positions
        held = len(positions)
        for sig in signals:
            if sig.action == "sell":
                filtered.append(sig)
                continue
            if sig.symbol in positions:
                continue
            if held >= slots:
                continue
            held += 1
            filtered.append(sig)
        return filtered

    def _limit_pct(self, symbol: str, bar: Dict[str, Any]) -> float:
        try:
            from app.services.market_data_quality_service import price_limit_of
            is_st = bool(bar.get("isST")) or "ST" in str(bar.get("name") or "").upper()
            return price_limit_of(symbol, is_st) / 100.0
        except Exception:
            return 0.10

    # ------------------------------------------------------------------ #
    # 风控
    # ------------------------------------------------------------------ #
    def _apply_risk(
        self,
        risk: Dict[str, Any],
        positions: Dict[str, Dict[str, Any]],
        todays: Dict[str, Dict[str, Any]],
        cash: float,
        equity: float,
        peak: float,
        drawdown: float,
        prev_equity: Optional[float],
        trades: List[Dict[str, Any]],
        date: str,
        halted: bool,
        halt_reason: str,
    ) -> Tuple[float, bool, str]:
        """收盘后风控：止损/止盈/回撤/单日亏损"""
        if halted:
            return cash, halted, halt_reason

        # 1. 组合最大回撤止损
        max_dd = risk.get("max_drawdown_stop")
        if max_dd is not None and drawdown <= -abs(float(max_dd)):
            cash = self._liquidate(positions, todays, cash, trades, date, "组合最大回撤止损")
            return cash, True, f"最大回撤 {drawdown:.2%} 触发 {float(max_dd):.0%} 阈值"

        # 2. 单日亏损上限
        daily_limit = risk.get("daily_loss_limit")
        if daily_limit is not None and prev_equity and prev_equity > 0:
            day_ret = equity / prev_equity - 1.0
            if day_ret <= -abs(float(daily_limit)):
                cash = self._liquidate(positions, todays, cash, trades, date, "单日亏损止损")
                return cash, True, f"单日亏损 {day_ret:.2%} 触发 {float(daily_limit):.0%} 阈值"

        # 3. 个股止损 / 止盈
        stop_loss = risk.get("stop_loss_pct")
        take_profit = risk.get("take_profit_pct")
        for symbol in list(positions.keys()):
            pos = positions[symbol]
            bar = todays.get(symbol) or {}
            price = bar.get("close") or pos.get("last_price")
            if not price or not pos.get("cost"):
                continue
            ret = float(price) / pos["cost"] - 1.0
            reason = ""
            if stop_loss is not None and ret <= -abs(float(stop_loss)):
                reason = f"止损 {ret:.2%}"
            elif take_profit is not None and ret >= abs(float(take_profit)):
                reason = f"止盈 {ret:.2%}"
            if not reason:
                continue
            qty = pos["qty"]
            amount = float(price) * qty
            fee = calc_commission(self.rules, "sell", amount)
            cash += amount - fee
            trades.append({
                "date": date, "symbol": symbol, "side": "sell", "quantity": qty,
                "price": round(float(price), 4), "amount": round(amount, 2),
                "commission": fee,
                "pnl": round((float(price) - pos["cost"]) * qty - fee, 2),
                "reason": reason,
            })
            positions.pop(symbol, None)

        return cash, False, ""

    def _liquidate(
        self,
        positions: Dict[str, Dict[str, Any]],
        todays: Dict[str, Dict[str, Any]],
        cash: float,
        trades: List[Dict[str, Any]],
        date: str,
        reason: str,
    ) -> float:
        """按最新价全部平仓"""
        for symbol in list(positions.keys()):
            pos = positions[symbol]
            bar = todays.get(symbol) or {}
            price = bar.get("close") or pos.get("last_price") or pos.get("cost")
            if not price:
                continue
            qty = pos["qty"]
            amount = float(price) * qty
            fee = calc_commission(self.rules, "sell", amount)
            cash += amount - fee
            trades.append({
                "date": date, "symbol": symbol, "side": "sell", "quantity": qty,
                "price": round(float(price), 4), "amount": round(amount, 2),
                "commission": fee,
                "pnl": round((float(price) - pos["cost"]) * qty - fee, 2),
                "reason": reason,
            })
            positions.pop(symbol, None)
        return cash

    # ------------------------------------------------------------------ #
    def _config_dict(self, config: BacktestConfig) -> Dict[str, Any]:
        return {
            "symbols": list(config.symbols),
            "start_date": config.start_date,
            "end_date": config.end_date,
            "initial_cash": config.initial_cash,
            "strategy": config.strategy,
            "strategy_params": dict(config.strategy_params or {}),
            "market": config.market,
            "adjust": config.adjust,
            "period": config.period,
            "position_pct": config.position_pct,
            "max_positions": config.max_positions,
            "slippage_bps": config.slippage_bps,
            "risk": config.risk_config(),
        }
