/**
 * 量化回测 API
 *
 * 对应后端 /api/backtest：
 * - 策略列表：内置策略及参数描述
 * - 执行回测：返回净值曲线、成交明细、绩效指标
 * - 历史记录：列表 / 详情 / 删除 / 成交导出
 */
import { ApiClient } from './request'

const BASE = '/api/backtest'

export interface StrategyParam {
  name: string
  label: string
  type: 'int' | 'float' | 'string' | 'bool'
  default?: any
  min?: number
  max?: number
}

export interface StrategyInfo {
  name: string
  label: string
  description: string
  params: StrategyParam[]
}

export interface BacktestRequest {
  symbols: string[]
  start_date: string
  end_date: string
  initial_cash?: number
  strategy?: string
  strategy_params?: Record<string, any>
  market?: string
  adjust?: 'hfq' | 'qfq' | 'none'
  data_source?: string
  period?: string
  position_pct?: number
  max_positions?: number
  slippage_bps?: number
  max_position_pct?: number | null
  stop_loss_pct?: number | null
  take_profit_pct?: number | null
  max_drawdown_stop?: number | null
  daily_loss_limit?: number | null
  enforce_t_plus_1?: boolean
  reject_limit_up_buy?: boolean
  save?: boolean
}

export interface EquityPoint {
  date: string
  equity: number
  cash: number
  market_value: number
  drawdown: number
  positions: number
}

export interface BacktestTrade {
  date: string
  symbol: string
  side: 'buy' | 'sell'
  quantity: number
  price: number
  amount: number
  commission: number
  pnl: number | null
  reason?: string
}

export interface BacktestMetrics {
  initial_cash: number
  final_equity: number
  total_return: number
  annualized_return: number
  annualized_volatility: number
  sharpe_ratio: number
  sortino_ratio: number
  max_drawdown: number
  max_drawdown_start?: string | null
  max_drawdown_end?: string | null
  calmar_ratio: number
  trading_days: number
  trade_count: number
  win_rate: number
  profit_factor: number
  halted?: boolean
  halt_reason?: string | null
  [key: string]: any
}

export interface BacktestPosition {
  symbol: string
  quantity: number
  avg_cost: number
  last_price?: number
  market_value: number
  unrealized_pnl: number
}

export interface BacktestResult {
  run_id: string
  created_at: string
  config: Record<string, any>
  metrics: BacktestMetrics
  equity_curve: EquityPoint[]
  trades: BacktestTrade[]
  positions: BacktestPosition[]
  warnings: string[]
  duration_seconds: number
}

export interface BacktestRunSummary {
  run_id: string
  created_at: string
  config: Record<string, any>
  metrics: BacktestMetrics
  warnings?: string[]
  duration_seconds?: number
}

export const backtestApi = {
  /** 内置策略列表 */
  async getStrategies() {
    return ApiClient.get<{ items: StrategyInfo[] }>(`${BASE}/strategies`)
  },

  /** 执行回测 */
  async run(payload: BacktestRequest) {
    return ApiClient.post<BacktestResult>(`${BASE}/run`, payload)
  },

  /** 我的回测记录 */
  async listRuns(params: { limit?: number; offset?: number } = {}) {
    return ApiClient.get<{ total: number; items: BacktestRunSummary[] }>(`${BASE}/runs`, params)
  },

  /** 回测详情 */
  async getRun(runId: string) {
    return ApiClient.get<BacktestResult>(`${BASE}/runs/${runId}`)
  },

  /** 删除回测记录 */
  async deleteRun(runId: string) {
    return ApiClient.delete<{ deleted: number }>(`${BASE}/runs/${runId}`)
  },

  /** 导出成交明细 CSV */
  async exportTrades(runId: string) {
    return ApiClient.download(`${BASE}/runs/${runId}/trades.csv`, `${runId}_trades.csv`)
  }
}

export default backtestApi
