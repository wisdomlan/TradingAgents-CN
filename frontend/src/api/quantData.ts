/**
 * 量化数据基座 API
 *
 * 对应后端 /api/quant-data：
 * - 交易日历：同步 / 查询 / 交易日偏移
 * - 复权因子与分红：同步 / 查询 / 行情复权
 * - PIT 数据版本：登记 / as-of 查询 / 未来函数校验
 * - 数据质量：校验 / 问题查询 / 汇总报告 / 清理
 * - 参考数据：指数成分 / 停复牌 / 限售解禁
 * - 时序 K 线：分钟线同步 / 聚合 / 查询 / 存储状态
 */
import { ApiClient } from './request'

const BASE = '/api/quant-data'

// ==================== 交易日历 ====================

export interface CalendarDay {
  exchange?: string
  cal_date: string
  is_open: boolean
  pretrade_date?: string | null
  source?: string
}

export interface CalendarSyncResult {
  success: boolean
  source?: string
  exchange?: string
  saved?: number
  start_date?: string
  end_date?: string
  message?: string
}

export interface CalendarStatus {
  exchange: string
  total_days: number
  open_days: number
  first_date: string | null
  last_date: string | null
  has_data: boolean
}

export interface TradingDayCheck {
  date: string
  is_trading_day: boolean
  next_trading_day: string | null
}

// ==================== 复权因子 ====================

export type AdjustMode = 'none' | 'qfq' | 'hfq'

export interface AdjustFactor {
  symbol: string
  trade_date: string
  adj_factor: number
  [key: string]: any
}

export interface DividendEvent {
  symbol: string
  ex_date?: string
  cash_div?: number
  stk_div?: number
  [key: string]: any
}

export interface AdjustBarsRequest {
  symbol: string
  mode?: AdjustMode
  base_date?: string
  start_date?: string
  end_date?: string
  period?: 'daily' | 'weekly' | 'monthly'
  data_source?: string
}

// ==================== PIT 数据版本 ====================

export interface DatasetVersion {
  dataset: string
  version: number
  as_of: string
  note?: string
  metadata?: Record<string, any>
  [key: string]: any
}

// ==================== 数据质量 ====================

export type QualityIssueType =
  | 'missing_value'
  | 'ohlc_logic'
  | 'non_positive'
  | 'negative_volume'
  | 'duplicate'
  | 'future_date'
  | 'trading_day_gap'
  | 'price_limit'
  | 'zero_amount'

export interface QualityIssue {
  check_id: string
  symbol: string
  trade_date?: string
  data_source?: string
  period?: string
  issue_type: QualityIssueType
  severity: 'error' | 'warning'
  message: string
  field?: string | null
  checked_at?: string
}

export interface QualityCheckRequest {
  symbols?: string[]
  start_date?: string
  end_date?: string
  period?: 'daily' | 'weekly' | 'monthly'
  data_source?: string
  issue_types?: QualityIssueType[]
  limit?: number
  persist?: boolean
  check_gaps?: boolean
}

export interface QualityCheckResult {
  check_id: string
  scanned: number
  symbols: number
  total_issues: number
  by_type: Record<string, number>
  by_severity: Record<string, number>
  samples: QualityIssue[]
  range: { start_date?: string; end_date?: string; period?: string }
  duration_seconds: number
}

export interface QualityIssueQuery {
  symbol?: string
  issue_type?: QualityIssueType | ''
  severity?: 'error' | 'warning' | ''
  check_id?: string
  data_source?: string
  start_date?: string
  end_date?: string
  limit?: number
  skip?: number
}

export interface QualityIssuePage {
  total: number
  limit: number
  skip: number
  items: QualityIssue[]
}

export interface QualityReport {
  check_id: string | null
  total: number
  by_type: Record<string, number>
  by_severity: Record<string, number>
  top_symbols: Record<string, number>
}

// ==================== 时序 K 线 ====================

export interface StoredBar {
  symbol: string
  period: string
  trade_time: string
  open?: number
  high?: number
  low?: number
  close?: number
  volume?: number
  amount?: number
  [key: string]: any
}

export const quantDataApi = {
  // ---------- 交易日历 ----------
  /** 同步交易日历 */
  async syncCalendar(payload: { start_date?: string; end_date?: string; source?: 'auto' | 'tushare' | 'akshare' } = {}) {
    return ApiClient.post<CalendarSyncResult>(`${BASE}/calendar/sync`, payload)
  },

  /** 查询交易日历明细 */
  async getCalendar(params: { start_date?: string; end_date?: string; only_open?: boolean; limit?: number } = {}) {
    return ApiClient.get<{ count: number; records: CalendarDay[] }>(`${BASE}/calendar`, params)
  },

  /** 查询区间交易日列表 */
  async getTradingDays(start_date: string, end_date: string, limit?: number) {
    return ApiClient.get<{ count: number; trading_days: string[] }>(`${BASE}/calendar/trading-days`, {
      start_date,
      end_date,
      limit
    })
  },

  /** 判断某日是否交易日 */
  async isTradingDay(date: string) {
    return ApiClient.get<TradingDayCheck>(`${BASE}/calendar/is-trading-day`, { date })
  },

  /** 交易日偏移：n 为正向后，为负向前 */
  async offsetTradingDay(date: string, n = 1) {
    return ApiClient.get<{ date: string; n: number; target_date: string }>(`${BASE}/calendar/offset`, { date, n })
  },

  /** 日历覆盖情况 */
  async getCalendarStatus() {
    return ApiClient.get<CalendarStatus>(`${BASE}/calendar/status`)
  },

  // ---------- 复权因子 / 分红 ----------
  /** 同步复权因子 */
  async syncFactors(payload: { start_date: string; end_date: string; symbols?: string[] }) {
    return ApiClient.post(`${BASE}/factors/sync`, payload)
  },

  /** 同步分红送配事件 */
  async syncDividends(payload: { symbols?: string[]; limit_symbols?: number } = {}) {
    return ApiClient.post(`${BASE}/dividends/sync`, payload)
  },

  /** 复权因子覆盖情况 */
  async getFactorsStatus() {
    return ApiClient.get(`${BASE}/factors/status`)
  },

  /** 查询某只股票的复权因子 */
  async getFactors(symbol: string, params: { start_date?: string; end_date?: string; limit?: number } = {}) {
    return ApiClient.get<{ items?: AdjustFactor[] } & Record<string, any>>(`${BASE}/factors/${symbol}`, params)
  },

  /** 查询某只股票的分红送配 */
  async getDividends(symbol: string, limit = 200) {
    return ApiClient.get<{ items?: DividendEvent[] } & Record<string, any>>(`${BASE}/dividends/${symbol}`, { limit })
  },

  /** 行情复权（前复权 / 后复权） */
  async adjustBars(payload: AdjustBarsRequest) {
    return ApiClient.post(`${BASE}/factors/adjust-bars`, payload)
  },

  // ---------- PIT 版本 ----------
  /** 登记数据版本 */
  async registerVersion(payload: { dataset: string; as_of?: string; note?: string; metadata?: Record<string, any> }) {
    return ApiClient.post<DatasetVersion>(`${BASE}/versions/register`, payload)
  },

  /** 数据集版本列表 */
  async listVersions(dataset: string, limit = 50) {
    return ApiClient.get<DatasetVersion[]>(`${BASE}/versions/${dataset}`, { limit })
  },

  /** 最新版本（可按时间点回溯） */
  async getLatestVersion(dataset: string, as_of?: string) {
    return ApiClient.get<DatasetVersion>(`${BASE}/versions/${dataset}/latest`, { as_of })
  },

  /** 已登记版本的数据集列表 */
  async listVersionDatasets() {
    return ApiClient.get<string[]>(`${BASE}/versions`)
  },

  /** 比较两个版本 */
  async diffVersions(dataset: string, version_a: number, version_b: number) {
    return ApiClient.get(`${BASE}/versions/${dataset}/diff`, { version_a, version_b })
  },

  /** 未来函数校验 */
  async checkLookahead(payload: {
    dataset: string
    as_of: string
    records: Record<string, any>[]
    date_field?: string
  }) {
    return ApiClient.post(`${BASE}/versions/check-lookahead`, payload)
  },

  // ---------- 数据质量 ----------
  /** 执行行情质量校验 */
  async runQualityCheck(payload: QualityCheckRequest = {}) {
    return ApiClient.post<QualityCheckResult>(`${BASE}/quality/check`, payload)
  },

  /** 查询质量问题 */
  async getQualityIssues(params: QualityIssueQuery = {}) {
    return ApiClient.get<QualityIssuePage>(`${BASE}/quality/issues`, params)
  },

  /** 质量汇总报告 */
  async getQualityReport(check_id?: string) {
    return ApiClient.get<QualityReport>(`${BASE}/quality/report`, { check_id })
  },

  /** 清理质量问题记录 */
  async clearQualityIssues(check_id?: string) {
    return ApiClient.delete<{ deleted: number }>(`${BASE}/quality/issues`, { params: { check_id } })
  },

  // ---------- 时序 K 线 ----------
  /** 同步分钟线到时序存储 */
  async syncMinuteBars(payload: {
    symbols: string[]
    periods?: string[]
    limit?: number
    adj?: AdjustMode
    data_source?: string
  }) {
    return ApiClient.post(`${BASE}/bars/minute/sync`, payload)
  },

  /** K 线聚合（如 1m → 5m / 日线） */
  async aggregateBars(payload: {
    symbol: string
    from_period: string
    to_period: string
    start_date?: string
    end_date?: string
    limit?: number
    persist?: boolean
  }) {
    return ApiClient.post(`${BASE}/bars/aggregate`, payload)
  },

  /** 时序存储状态 */
  async getBarsStatus() {
    return ApiClient.get(`${BASE}/bars/status`)
  },

  /** 查询已存储的 K 线 */
  async getStoredBars(
    symbol: string,
    params: { period?: string; start_date?: string; end_date?: string; limit?: number } = {}
  ) {
    return ApiClient.get<{ symbol: string; period: string; count: number; bars: StoredBar[] }>(
      `${BASE}/bars/${symbol}`,
      params
    )
  }
}

export default quantDataApi
