/**
 * 股票数据同步 API
 */

import { ApiClient } from './request'

export interface SingleStockSyncRequest {
  symbol: string
  sync_realtime?: boolean
  sync_historical: boolean
  sync_financial: boolean
  sync_basic?: boolean
  data_source: 'tushare' | 'akshare' | 'baostock'
  days: number
}

export interface BatchStockSyncRequest {
  symbols: string[]
  sync_historical: boolean
  sync_financial: boolean
  sync_basic?: boolean
  data_source: 'tushare' | 'akshare' | 'baostock'
  days: number
}

export interface SyncResult {
  success: boolean
  records?: number
  message?: string
  error?: string
  data_source_used?: string
  attempted_sources?: string[]
  primary_error?: {
    error?: string
    context?: string
    [key: string]: any
  }
  fallback_error?: {
    error?: string
    context?: string
    [key: string]: any
  }
  market_quote_available?: boolean
  market_quote_snapshot?: {
    code?: string
    trade_date?: string
    updated_at?: string
    close?: number
    [key: string]: any
  } | null
}

export interface SingleStockSyncResponse {
  symbol: string
  realtime_sync: SyncResult | null
  historical_sync: SyncResult | null
  financial_sync: SyncResult | null
  basic_sync: SyncResult | null
  overall_success?: boolean
}

export interface BatchStockSyncResponse {
  total: number
  symbols: string[]
  historical_sync: {
    success_count: number
    error_count: number
    total_records: number
    message: string
  } | null
  financial_sync: {
    success_count: number
    error_count: number
    total_symbols: number
    message: string
  } | null
  basic_sync: {
    success_count: number
    error_count: number
    total_symbols: number
    message: string
  } | null
  /** 全部选中类型都同步成功的股票数 */
  total_success: number
  /** 仅部分类型同步成功的股票数 */
  partial_success: number
  /** 所有类型都失败的股票数 */
  total_failed: number
  total_symbols: number
}

/** 批量同步任务启动响应 */
export interface BatchSyncTaskCreated {
  task_id: string
  status: string
  total_symbols: number
  poll_url: string
}

/** 批量同步任务状态 */
export type BatchSyncTaskStatus = 'pending' | 'running' | 'success' | 'failed'

/** 批量同步任务详情 */
export interface BatchSyncTask {
  task_id: string
  status: BatchSyncTaskStatus
  progress: number
  message: string
  created_at: string
  updated_at: string
  started_at: string | null
  finished_at: string | null
  request: Record<string, any>
  result: BatchStockSyncResponse | null
  error: string | null
}

export interface StockSyncStatus {
  symbol: string
  historical_data: {
    last_sync: string | null
    last_date: string | null
    total_records: number
  }
  financial_data: {
    last_sync: string | null
    last_report_period: string | null
    total_records: number
  }
}

export const stockSyncApi = {
  /**
   * 同步单个股票数据
   */
  syncSingle(request: SingleStockSyncRequest) {
    return ApiClient.post<SingleStockSyncResponse>('/api/stock-sync/single', request, {
      timeout: 120000 // 2分钟超时
    })
  },

  /**
   * 启动批量同步股票数据（异步任务，立即返回 task_id）
   */
  syncBatch(request: BatchStockSyncRequest) {
    return ApiClient.post<BatchSyncTaskCreated>('/api/stock-sync/batch', request, {
      timeout: 30000 // 30秒超时（任务已转后台，仅需创建任务）
    })
  },

  /**
   * 查询批量同步任务状态与结果
   */
  getBatchTask(taskId: string) {
    return ApiClient.get<BatchSyncTask>(`/api/stock-sync/task/${taskId}`, {
      timeout: 30000
    })
  },

  /**
   * 查询最近的批量同步任务列表
   */
  listBatchTasks(limit: number = 20) {
    return ApiClient.get<{ tasks: BatchSyncTask[]; total: number }>('/api/stock-sync/tasks', {
      params: { limit },
      timeout: 30000
    })
  },

  /**
   * 获取股票同步状态
   */
  getStatus(symbol: string) {
    return ApiClient.get<StockSyncStatus>(`/api/stock-sync/status/${symbol}`)
  }
}

