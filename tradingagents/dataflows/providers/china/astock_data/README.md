# a-stock-data 接入说明

本目录把 [a-stock-data](https://github.com/simonlin1212/a-stock-data) V3.11.2 的
`SKILL.md` 内嵌 Python 实现抽取为项目内可直接调用的模块，作为 A 股底层数据源。

## 文件

| 文件 | 说明 |
|---|---|
| `api.py` | 上游 109 个 Python 代码块自动抽取的全部函数（约 222 个）。仅做了可选依赖容错与演示代码剔除，**请勿手工修改** |
| `endpoints.py` | 从上游「端点路由速查」表生成的端点注册表 |
| `__init__.py` | 全端点统一入口：`get_endpoint` / `list_endpoints` / `call_endpoint` / `ENDPOINTS`（124 项公开函数，上游按能力计 106 个端点） |
| `provider.py` | `AStockDataProvider`（继承 `BaseStockDataProvider`）+ `get_astock_data_provider()` 单例 |

## 来源与许可

- 上游项目：https://github.com/simonlin1212/a-stock-data
- 作者：Simon 林 · X [@linsizhen](https://x.com/linsizhen)
- 许可：Apache License 2.0（上游 `LICENSE` 原文见上游仓库）

抽取过程保持上游函数签名、返回结构与中文列名不变；DataFrame 统一带
`source` / `source_url` / `fetched_at` 元数据列。

## 用法

```python
# 直接调用上游函数
from tradingagents.dataflows.providers.china.astock_data import (
    tencent_kline, market_snapshot, eastmoney_reports, fund_rank,
)

df = tencent_kline("600519", start="2025-01-01", adjust="qfq")
snap = market_snapshot("all")

# 按名称调用任一端点
from tradingagents.dataflows.providers.china.astock_data import call_endpoint, list_endpoints
list_endpoints()                                   # 124 个可调用函数（含 106 个官方端点）及说明
call_endpoint("ths_kline", "920982", period="day")
call_endpoint("cls_telegraph", page_size=20)

# 经统一数据源体系
from tradingagents.dataflows import call_astock_endpoint
call_astock_endpoint("nbs_data", "cpi", "2025-01")
```

## 依赖

必需：`requests`、`pandas`、`numpy`。可选：

- `mootdx`：仅 §1.7 mootdx 行情（2026-09 起行情命令失效，留档）与 §6.1/6.2 财务 F10 需要。
  缺失时 `Quotes = None`，其余端点不受影响。注意上游锁 `httpx<0.26`，如与需要较新 httpx 的组件冲突，
  可用 `pip install --no-deps mootdx`。
- `baostock`：仅 §6.5 估值历史 / §6.6 上市退市日需要；缺失时 `bs = None`。
- `xlrd` / `openpyxl`：仅读取交易所官方 Excel（指数成分、两融备胎等）需要。

## 升级

替换上游 `SKILL.md` 后重新运行抽取脚本（提取所有 ```python 代码块，仅保留 import、
函数/类定义与安全的模块级常量赋值，剔除演示语句），覆盖 `api.py` 并重新生成 `endpoints.py`。
