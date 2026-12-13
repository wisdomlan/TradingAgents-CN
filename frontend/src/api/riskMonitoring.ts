/**
 * 风控与监控报表 API
 *
 * - /api/risk/*        风控规则、下单前检查、账户级检查、审计与统计
 * - /api/monitoring/*  账户概览、净值曲线、绩效归因、资产分布、报表汇总
 */
import { ApiClient } from './request'

const RISK = '/api/risk'
const MONITOR = '/api/monitoring'

export interface RiskRules {
  max_order_amount?: number
  max_position_pct?: number | null
  max_positions?: number
  max_daily_orders?: number
  max_daily_amount?: number
  daily_loss_limit?: number | null
  max_drawdown_stop?: number | null
  stop_loss_pct?: number | null
  take_profit_pct?: number | null
  blacklist?: string[]
  enabled?: boolean
}

export interface RiskViolation {
  rule: string
  severity: 'block' | 'warn'
  message: string
  symbol?: string
}

export interface RiskCheckResult {
  passed: boolean
  violations: RiskViolation[]
  actions?: { symbol?: string; action: string; reason: string }[]
  summary?: Record<string, any>
  rules?: RiskRules
  skipped?: boolean
}

export interface RiskCheckRecord {
  check_type: 'order' | 'account'
  symbol?: string | null
  passed: boolean
  violations: RiskViolation[]
  amount: number
  created_at: string
}

export interface RiskStats {
  days: number
  total_checks: number
  blocked_count: number
  pass_rate: number
  by_rule: { rule: string; count: number }[]
}

export interface MonitoringOverview {
  cash: Record<string, number>
  market_value: Record<string, number>
  equity: Record<string, number>
  realized_pnl: Record<string, number>
  unrealized_pnl: number
  position_count: number
  positions: {
    symbol: string
    market: string
    currency: string
    quantity: number
    avg_cost: number
    last_price: number
    market_value: number
    unrealized_pnl: number
    return_pct: number
  }[]
  updated_at?: string
}

export interface EquityCurvePoint {
  date: string
  equity: number
  realized_pnl: number
  fee: number
  trades: number
}

export interface EquityCurve {
  approximation: boolean
  note: string
  initial_cash: number
  points: EquityCurvePoint[]
  metrics: Record<string, any>
}

export interface PerformanceReport {
  days: number
  since: string
  trade_count: number
  total_fee: number
  total_turnover: number
  contributions: { symbol: string; pnl: number; trades: number; fee: number; turnover: number }[]
  win_rate: number
  profit_factor: number
}

export interface AllocationReport {
  by_market: { market: string; market_value: number; pct: number }[]
  by_symbol: { symbol: string; market_value: number }[]
  total_market_value: number
  cash: Record<string, number>
}

export interface MonitoringDashboard {
  overview: MonitoringOverview
  curve: EquityCurve
  performance: PerformanceReport
  allocation: AllocationReport
  risk: RiskStats | Record<string, never>
  generated_at: string
}

export const riskApi = {
  async getRules() {
    return ApiClient.get<RiskRules>(`${RISK}/rules`)
  },

  async updateRules(payload: RiskRules) {
    return ApiClient.put<RiskRules>(`${RISK}/rules`, payload)
  },

  async checkOrder(payload: {
    symbol: string
    side: 'buy' | 'sell'
    quantity: number
    price: number
    equity?: number
    position_value?: number
    position_count?: number
    daily_orders?: number
    daily_amount?: number
  }) {
    return ApiClient.post<RiskCheckResult>(`${RISK}/check-order`, payload)
  },

  async checkAccount(payload: { equity: number; peak_equity: number; prev_equity?: number }) {
    return ApiClient.post<RiskCheckResult>(`${RISK}/check-account`, payload)
  },

  async listChecks(params: { passed?: boolean; check_type?: string; symbol?: string; limit?: number; offset?: number } = {}) {
    return ApiClient.get<{ total: number; items: RiskCheckRecord[] }>(`${RISK}/checks`, params)
  },

  async getStats(days = 30) {
    return ApiClient.get<RiskStats>(`${RISK}/stats`, { days })
  }
}

export const monitoringApi = {
  async getDashboard(days = 90, initialCash = 1_000_000) {
    return ApiClient.get<MonitoringDashboard>(`${MONITOR}/dashboard`, { days, initial_cash: initialCash })
  },

  async getOverview() {
    return ApiClient.get<MonitoringOverview>(`${MONITOR}/overview`)
  },

  async getEquityCurve(params: { start_date?: string; end_date?: string; initial_cash?: number } = {}) {
    return ApiClient.get<EquityCurve>(`${MONITOR}/equity-curve`, params)
  },

  async getPerformance(days = 90) {
    return ApiClient.get<PerformanceReport>(`${MONITOR}/performance`, { days })
  },

  async getAllocation() {
    return ApiClient.get<AllocationReport>(`${MONITOR}/allocation`)
  }
}

export { riskApi as default }
