"""手续费计算

与模拟盘 (app/routers/paper.py::_calculate_commission) 保持同一口径，
这里实现为纯函数，便于回测与单元测试复用。
"""
from __future__ import annotations

from typing import Any, Dict


def calc_commission(rules: Dict[str, Any] | None, side: str, amount: float) -> float:
    """按市场规则计算单笔手续费。

    Args:
        rules: paper_market_rules 中某市场的 rules 字典（可为空）
        side: buy / sell
        amount: 成交金额
    """
    if not rules or "commission" not in rules or amount <= 0:
        return 0.0

    cfg = rules["commission"]
    fee = 0.0

    # 佣金（含最低收费）
    rate = float(cfg.get("rate", 0.0) or 0.0)
    minimum = float(cfg.get("min", 0.0) or 0.0)
    fee += max(amount * rate, minimum)

    # 印花税：仅卖出
    if side == "sell" and cfg.get("stamp_duty_rate") is not None:
        fee += amount * float(cfg["stamp_duty_rate"])

    # 过户费（沪深均有）
    if cfg.get("transfer_fee_rate") is not None:
        fee += amount * float(cfg["transfer_fee_rate"])

    # 港交所费用
    for key in ("transaction_levy_rate", "trading_fee_rate", "settlement_fee_rate"):
        if cfg.get(key) is not None:
            fee += amount * float(cfg[key])

    # 美股 SEC 费：仅卖出
    if side == "sell" and cfg.get("sec_fee_rate") is not None:
        fee += amount * float(cfg["sec_fee_rate"])

    return round(fee, 2)


def lot_size_of(rules: Dict[str, Any] | None, default: int = 100) -> int:
    """最小交易单位；规则里为 None 时（如港股每股不同）退化为 1 股。"""
    if not rules:
        return default
    lot = rules.get("lot_size")
    if lot is None:
        return 1
    try:
        return max(1, int(lot))
    except (TypeError, ValueError):
        return default
