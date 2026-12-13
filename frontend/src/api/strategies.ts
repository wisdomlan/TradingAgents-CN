/**
 * 策略引擎 API
 *
 * 对应后端 /api/strategies：
 * - 策略 CRUD / 启停
 * - 用策略配置回测
 * - 生成当日信号
 * - 运行历史
 */
import { ApiClient } from './request'

const BASE = '/api/strategies'

export type StrategyMode = 'backtest' | 'paper' | 'live'

export interface StrategyRisk {
  stop_loss_pct?: number | null
  take_profit_pct?: number | null
  max_drawdown_stop?: number | null
  max_position_pct?: number | null
}

export interface StrategyRunMetrics {
  run_id: string
  start_date?: string
  end_date?: string
  total_return?: number
  max_drawdown?: number
  sharpe_ratio?: number
  win_rate?: number
  trade_count?: number
  final_equity?: number
}

export interface Strategy {
  strategy_id: string
  name: string
  strategy_type: string
  symbols: string[]
  params: Record<string, any>
  risk: StrategyRisk
  mode: StrategyMode
  market: string
  adjust: string
  period: string
  capital: number
  position_pct: number
  max_positions: number
  enabled: boolean
  tags: string[]
  note: string
  created_at: string
  updated_at: string
  last_run_at?: string | null
  last_run_id?: string | null
  last_run_metrics?: StrategyRunMetrics | null
}

export interface StrategySignal {
  symbol: string
  action: 'buy' | 'sell'
  reason: string
  strength: number
  price: number | null
}

export interface StrategyCreatePayload {
  name: string
  strategy_type: string
  symbols: string[]
  params?: Record<string, any>
  risk?: StrategyRisk
  mode?: StrategyMode
  market?: string
  adjust?: string
  period?: string
  capital?: number
  position_pct?: number
  max_positions?: number
  enabled?: boolean
  tags?: string[]
  note?: string
}

export interface StrategyRunRecord {
  strategy_id: string
  type: 'backtest' | 'signal'
  created_at: string
  run_id?: string
  summary?: StrategyRunMetrics
  signals?: StrategySignal[]
  as_of?: string
}

export const strategyApi = {
  async list(params: { mode?: string; enabled?: boolean; keyword?: string; limit?: number; offset?: number } = {}) {
    return ApiClient.get<{ total: number; items: Strategy[] }>(BASE, params)
  },

  async create(payload: StrategyCreatePayload) {
    return ApiClient.post<Strategy>(BASE, payload)
  },

  async get(strategyId: string) {
    return ApiClient.get<Strategy>(`${BASE}/${strategyId}`)
  },

  async update(strategyId: string, payload: Partial<StrategyCreatePayload>) {
    return ApiClient.put<Strategy>(`${BASE}/${strategyId}`, payload)
  },

  async remove(strategyId: string) {
    return ApiClient.delete<{ deleted: number }>(`${BASE}/${strategyId}`)
  },

  async toggle(strategyId: string, enabled: boolean) {
    return ApiClient.post<Strategy>(`${BASE}/${strategyId}/toggle`, { enabled })
  },

  async runBacktest(
    strategyId: string,
    payload: {
      start_date: string
      end_date: string
      initial_cash?: number
      adjust?: string
      slippage_bps?: number
      params?: Record<string, any>
      risk?: StrategyRisk
    }
  ) {
    return ApiClient.post<any>(`${BASE}/${strategyId}/backtest`, payload)
  },

  async generateSignals(strategyId: string, lookbackDays = 240) {
    return ApiClient.post<{ strategy_id: string; as_of: string; signals: StrategySignal[]; warnings: string[] }>(
      `${BASE}/${strategyId}/signals`,
      undefined,
      { params: { lookback_days: lookbackDays } }
    )
  },

  async listRuns(strategyId: string, limit = 20) {
    return ApiClient.get<{ items: StrategyRunRecord[] }>(`${BASE}/${strategyId}/runs`, { limit })
  }
}

export default strategyApi
