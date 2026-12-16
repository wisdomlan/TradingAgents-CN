/**
 * 行情数据监控与修正 API
 * 对应后端 /api/data-monitor
 */
import { ApiClient } from './request'

const BASE = '/api/data-monitor'

export interface DataQualityIssue {
  symbol: string
  trade_date?: string
  issue_type: string
  severity: 'error' | 'warning'
  message?: string
  data_source?: string
}

export interface MonitorCheckRequest {
  symbols?: string[]
  start_date?: string
  end_date?: string
  period?: string
  data_source?: string
  limit?: number
  check_gaps?: boolean
  auto_repair?: boolean
  repair_sources?: string[]
  alert_on_warning?: boolean
  alert_owner?: string
}

export interface MonitorAlert {
  alert_id: string
  check_id: string
  symbol: string
  trade_date?: string
  issue_type: string
  severity: 'error' | 'warning'
  message?: string
  status: 'open' | 'acknowledged' | 'ignored' | 'repairing' | 'resolved' | 'repair_failed'
  data_source?: string
  occurrences: number
  created_at?: string
}

export interface RepairTask {
  task_id: string
  alert_id?: string
  symbol: string
  trade_date: string
  period: string
  preferred_sources?: string[]
  triggered_by: 'auto' | 'manual'
  status: 'pending' | 'running' | 'success' | 'failed'
  attempts: number
  created_at?: string
  result?: Record<string, any> | null
}

export interface RepairRequest {
  symbol: string
  trade_date: string
  period?: string
  preferred_sources?: string[]
  alert_id?: string
  note?: string
  execute?: boolean
}

export interface ConsensusRequest {
  code: string
  period?: string
  limit?: number
  adj?: string
  sources?: string[]
  absolute_tolerance?: number
  relative_tolerance?: number
  min_sources?: number
  alert?: boolean
  auto_repair?: boolean
}

export const dataMonitorApi = {
  async runCheck(payload: MonitorCheckRequest) {
    return ApiClient.post<Record<string, any>>(`${BASE}/check`, payload)
  },

  async listAlerts(params: {
    status?: string
    severity?: string
    symbol?: string
    issue_type?: string
    skip?: number
    limit?: number
  } = {}) {
    return ApiClient.get<{ items: MonitorAlert[]; total: number }>(`${BASE}/alerts`, params)
  },

  async updateAlertStatus(alertId: string, status: string, note?: string) {
    return ApiClient.post<Record<string, any>>(`${BASE}/alerts/${alertId}/status`, { status, note })
  },

  async listRepairs(params: { status?: string; skip?: number; limit?: number } = {}) {
    return ApiClient.get<{ items: RepairTask[]; total: number }>(`${BASE}/repairs`, params)
  },

  async createRepair(payload: RepairRequest) {
    return ApiClient.post<{ task: RepairTask; result: Record<string, any> | null }>(`${BASE}/repairs`, payload)
  },

  async executeRepair(taskId: string) {
    return ApiClient.post<Record<string, any>>(`${BASE}/repairs/${taskId}/execute`)
  },

  async stats() {
    return ApiClient.get<{
      alerts_by_status: Record<string, number>
      alerts_by_type: Record<string, number>
      repairs_by_status: Record<string, number>
    }>(`${BASE}/stats`)
  },

  async consensus(payload: ConsensusRequest) {
    return ApiClient.post<{
      selected_source: string
      bars: any[]
      consensus: Record<string, any>
      alert_id?: string
    }>(`${BASE}/consensus`, payload)
  }
}
