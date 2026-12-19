<template>
  <div class="data-quality-management">
    <!-- 页面头部 -->
    <div class="page-header">
      <div class="header-content">
        <div class="header-info">
          <h1 class="page-title">
            <el-icon class="title-icon"><DataAnalysis /></el-icon>
            行情数据质量管理
          </h1>
          <p class="page-description">
            扫描行情数据中的缺失值、OHLC 逻辑错误、重复记录、涨跌停越界与交易日缺口，并按批次追踪问题
          </p>
        </div>
        <div class="header-actions">
          <el-button :loading="loadingReport" @click="loadReport()">
            <el-icon><Refresh /></el-icon>
            刷新报告
          </el-button>
          <el-button type="primary" :loading="running" @click="runCheck">
            <el-icon><Search /></el-icon>
            执行校验
          </el-button>
        </div>
      </div>
    </div>

    <div class="page-content">
      <!-- 校验参数 -->
      <el-card shadow="never" class="section-card">
        <template #header>
          <div class="card-title">
            <span>校验参数</span>
            <el-tag v-if="lastCheckId" type="info" size="small">最近批次：{{ lastCheckId }}</el-tag>
          </div>
        </template>
        <el-form :model="form" label-width="96px" class="check-form">
          <el-row :gutter="16">            <el-col :md="12" :sm="24">
              <el-form-item label="扫描模式">
                <el-switch v-model="form.autoRepair" active-text="自动告警并修正" inactive-text="仅检查" />
              </el-form-item>
            </el-col>
            <el-col :md="12" :sm="24">
              <el-form-item label="备用源">
                <el-select
                  v-model="form.repairSources"
                  multiple
                  collapse-tags
                  collapse-tags-tooltip
                  placeholder="默认按配置的优先级"
                  style="width: 100%"
                >
                  <el-option v-for="source in sourceOptions" :key="source" :label="source" :value="source" />
                </el-select>
              </el-form-item>
            </el-col>
            <el-col :md="12" :sm="24">
              <el-form-item label="股票代码">
                <el-input
                  v-model="form.symbolsText"
                  clearable
                  placeholder="留空表示全市场，多个用逗号分隔：000001,600519"
                />
              </el-form-item>
            </el-col>
            <el-col :md="12" :sm="24">
              <el-form-item label="日期区间">
                <el-date-picker
                  v-model="form.dateRange"
                  type="daterange"
                  value-format="YYYY-MM-DD"
                  start-placeholder="开始日期"
                  end-placeholder="结束日期"
                  unlink-panels
                  style="width: 100%"
                />
              </el-form-item>
            </el-col>
            <el-col :md="8" :sm="24">
              <el-form-item label="周期">
                <el-select v-model="form.period" style="width: 100%">
                  <el-option label="日线" value="daily" />
                  <el-option label="周线" value="weekly" />
                  <el-option label="月线" value="monthly" />
                </el-select>
              </el-form-item>
            </el-col>
            <el-col :md="8" :sm="24">
              <el-form-item label="扫描上限">
                <el-input-number v-model="form.limit" :min="100" :max="200000" :step="1000" style="width: 100%" />
              </el-form-item>
            </el-col>
            <el-col :md="8" :sm="24">
              <el-form-item label="检查项">
                <el-select
                  v-model="form.issueTypes"
                  multiple
                  collapse-tags
                  collapse-tags-tooltip
                  placeholder="默认全部"
                  style="width: 100%"
                >
                  <el-option
                    v-for="opt in issueTypeOptions"
                    :key="opt.value"
                    :label="opt.label"
                    :value="opt.value"
                  />
                </el-select>
              </el-form-item>
            </el-col>
            <el-col :span="24">
              <el-form-item label="选项">
                <el-checkbox v-model="form.checkGaps">检查交易日缺口（需先同步交易日历）</el-checkbox>
                <el-checkbox v-model="form.persist">把问题写入数据库</el-checkbox>
              </el-form-item>
            </el-col>
          </el-row>
        </el-form>
      </el-card>

      <!-- 统计概览 -->
      <el-row :gutter="16" class="stat-row">
        <el-col :md="6" :sm="12" :xs="24">
          <el-card shadow="never" class="stat-card">
            <div class="stat-label">问题总数</div>
            <div class="stat-value total">{{ report?.total ?? 0 }}</div>
          </el-card>
        </el-col>
        <el-col :md="6" :sm="12" :xs="24">
          <el-card shadow="never" class="stat-card">
            <div class="stat-label">严重错误</div>
            <div class="stat-value error">{{ report?.by_severity?.error ?? 0 }}</div>
          </el-card>
        </el-col>
        <el-col :md="6" :sm="12" :xs="24">
          <el-card shadow="never" class="stat-card">
            <div class="stat-label">警告</div>
            <div class="stat-value warning">{{ report?.by_severity?.warning ?? 0 }}</div>
          </el-card>
        </el-col>
        <el-col :md="6" :sm="12" :xs="24">
          <el-card shadow="never" class="stat-card">
            <div class="stat-label">涉及股票</div>
            <div class="stat-value">{{ Object.keys(report?.top_symbols || {}).length }}</div>
          </el-card>
        </el-col>
      </el-row>

      <!-- 问题分布 -->
      <el-row :gutter="16">
        <el-col :md="12" :sm="24">
          <el-card shadow="never" class="section-card">
            <template #header><div class="card-title"><span>按问题类型分布</span></div></template>
            <div v-if="!hasTypeStats" class="empty-hint">暂无数据，请先执行一次校验</div>
            <div v-else class="distribution">
              <div v-for="item in typeStats" :key="item.type" class="distribution-item">
                <div class="distribution-head">
                  <span class="distribution-name">{{ item.label }}</span>
                  <el-tag :type="item.severity === 'error' ? 'danger' : 'warning'" size="small">
                    {{ item.count }}
                  </el-tag>
                </div>
                <el-progress
                  :percentage="item.percent"
                  :color="item.severity === 'error' ? '#f56c6c' : '#e6a23c'"
                  :show-text="false"
                  :stroke-width="8"
                />
              </div>
            </div>
          </el-card>
        </el-col>
        <el-col :md="12" :sm="24">
          <el-card shadow="never" class="section-card">
            <template #header><div class="card-title"><span>问题最多的股票</span></div></template>
            <div v-if="!symbolStats.length" class="empty-hint">暂无数据，请先执行一次校验</div>
            <el-table v-else :data="symbolStats" size="small" max-height="320">
              <el-table-column prop="symbol" label="股票代码" min-width="110" />
              <el-table-column prop="count" label="问题数" width="100" align="right" />
              <el-table-column label="占比" min-width="140">
                <template #default="{ row }">
                  <el-progress :percentage="row.percent" :stroke-width="8" />
                </template>
              </el-table-column>
            </el-table>
          </el-card>
        </el-col>
      </el-row>

      <!-- 告警与修正闭环 -->
      <el-card shadow="never" class="section-card">
        <template #header>
          <div class="card-title">
            <span>告警与自动修正</span>
            <div class="table-actions">
              <el-button size="small" :loading="loadingMonitor" @click="loadMonitorData">
                <el-icon><Refresh /></el-icon>
                刷新
              </el-button>
              <el-button size="small" type="primary" :loading="runningConsensus" @click="runConsensus">
                <el-icon><Connection /></el-icon>
                多源校准
              </el-button>
            </div>
          </div>
        </template>
        <el-form :inline="true" class="filter-form">
          <el-form-item label="校准股票">
            <el-input v-model="consensusForm.code" placeholder="如 000001" style="width: 140px" />
          </el-form-item>
          <el-form-item label="校准源">
            <el-select v-model="consensusForm.sources" multiple collapse-tags style="width: 240px">
              <el-option v-for="source in sourceOptions" :key="source" :label="source" :value="source" />
            </el-select>
          </el-form-item>
          <el-form-item label="容差">
            <el-input-number v-model="consensusForm.relativeTolerance" :min="0" :max="0.1" :step="0.0001" :precision="4" />
          </el-form-item>
          <el-form-item>
            <el-checkbox v-model="consensusForm.alert">发现差异时告警</el-checkbox>
            <el-checkbox v-model="consensusForm.autoRepair">自动修正</el-checkbox>
          </el-form-item>
        </el-form>

        <el-row :gutter="16">
          <el-col :md="12" :sm="24">
            <div class="sub-title">质量告警</div>
            <el-table :data="alerts" size="small" max-height="280">
              <el-table-column prop="symbol" label="代码" width="90" />
              <el-table-column prop="issue_type" label="问题" width="150" show-overflow-tooltip />
              <el-table-column label="状态" width="110">
                <template #default="{ row }">
                  <el-tag :type="alertStatusTag(row.status)" size="small">{{ alertStatusLabel(row.status) }}</el-tag>
                </template>
              </el-table-column>
              <el-table-column prop="message" label="描述" min-width="180" show-overflow-tooltip />
              <el-table-column label="操作" width="180" fixed="right">
                <template #default="{ row }">
                  <el-button link type="primary" size="small" @click="acknowledgeAlert(row)">确认</el-button>
                  <el-button link type="primary" size="small" @click="repairAlert(row)">修正</el-button>
                  <el-button link type="info" size="small" @click="ignoreAlert(row)">忽略</el-button>
                </template>
              </el-table-column>
              <template #empty><div class="empty-hint">暂无告警</div></template>
            </el-table>
          </el-col>
          <el-col :md="12" :sm="24">
            <div class="sub-title">修正任务</div>
            <el-table :data="repairs" size="small" max-height="280">
              <el-table-column prop="symbol" label="代码" width="90" />
              <el-table-column prop="trade_date" label="日期" width="110" />
              <el-table-column label="状态" width="100">
                <template #default="{ row }">
                  <el-tag :type="repairStatusTag(row.status)" size="small">{{ repairStatusLabel(row.status) }}</el-tag>
                </template>
              </el-table-column>
              <el-table-column prop="triggered_by" label="触发" width="90" />
              <el-table-column label="操作" width="120" fixed="right">
                <template #default="{ row }">
                  <el-button link type="primary" size="small" @click="retryRepair(row)">重试</el-button>
                </template>
              </el-table-column>
              <template #empty><div class="empty-hint">暂无修正任务</div></template>
            </el-table>
          </el-col>
        </el-row>

        <div v-if="consensusResult" class="consensus-result">
          <el-alert
            :title="`多源校准：${consensusResult.consensus?.status || 'unknown'}（${(consensusResult.consensus?.sources || []).join(' / ')}）`"
            :type="consensusResult.consensus?.status === 'conflict' ? 'warning' : 'success'"
            show-icon
            :closable="false"
          />
          <span v-if="consensusResult.consensus?.difference_count">
            发现 {{ consensusResult.consensus.difference_count }} 处差异，已记录告警
          </span>
        </div>
      </el-card>

      <!-- 问题明细 -->
      <el-card shadow="never" class="section-card">
        <template #header>
          <div class="card-title">
            <span>问题明细</span>
            <div class="table-actions">
              <el-button size="small" :loading="loadingIssues" @click="loadIssues">
                <el-icon><Refresh /></el-icon>
                刷新
              </el-button>
              <el-button size="small" type="danger" plain :loading="clearing" @click="clearIssues">
                <el-icon><Delete /></el-icon>
                清理
              </el-button>
            </div>
          </div>
        </template>

        <el-form :inline="true" class="filter-form">
          <el-form-item label="股票代码">
            <el-input v-model="filters.symbol" clearable placeholder="如 000001" style="width: 140px" />
          </el-form-item>
          <el-form-item label="问题类型">
            <el-select v-model="filters.issue_type" clearable placeholder="全部" style="width: 160px">
              <el-option v-for="opt in issueTypeOptions" :key="opt.value" :label="opt.label" :value="opt.value" />
            </el-select>
          </el-form-item>
          <el-form-item label="严重级别">
            <el-select v-model="filters.severity" clearable placeholder="全部" style="width: 120px">
              <el-option label="错误" value="error" />
              <el-option label="警告" value="warning" />
            </el-select>
          </el-form-item>
          <el-form-item label="批次">
            <el-input v-model="filters.check_id" clearable placeholder="校验批次 ID" style="width: 200px" />
          </el-form-item>
          <el-form-item>
            <el-button type="primary" @click="applyFilters">查询</el-button>
            <el-button @click="resetFilters">重置</el-button>
          </el-form-item>
        </el-form>

        <el-table v-loading="loadingIssues" :data="issues" size="small" stripe max-height="520">
          <el-table-column prop="symbol" label="股票代码" width="110" fixed />
          <el-table-column prop="trade_date" label="交易日期" width="120" />
          <el-table-column label="问题类型" width="140">
            <template #default="{ row }">
              <el-tag :type="severityTagType(row.severity)" size="small">{{ issueTypeLabel(row.issue_type) }}</el-tag>
            </template>
          </el-table-column>
          <el-table-column label="级别" width="90">
            <template #default="{ row }">
              <el-tag :type="row.severity === 'error' ? 'danger' : 'warning'" size="small" effect="plain">
                {{ row.severity === 'error' ? '错误' : '警告' }}
              </el-tag>
            </template>
          </el-table-column>
          <el-table-column prop="message" label="描述" min-width="240" show-overflow-tooltip />
          <el-table-column prop="field" label="字段" width="110" />
          <el-table-column prop="data_source" label="数据源" width="120" />
          <el-table-column prop="check_id" label="批次" width="180" show-overflow-tooltip />
          <el-table-column label="操作" width="90" fixed="right">
            <template #default="{ row }">
              <el-button link type="primary" size="small" @click="filterBySymbol(row.symbol)">只看该股</el-button>
            </template>
          </el-table-column>
          <template #empty>
            <div class="empty-hint">暂无质量问题记录</div>
          </template>
        </el-table>

        <div class="pagination">
          <el-pagination
            v-model:current-page="page.current"
            v-model:page-size="page.size"
            :total="page.total"
            :page-sizes="[20, 50, 100, 200]"
            layout="total, sizes, prev, pager, next, jumper"
            @size-change="loadIssues"
            @current-change="loadIssues"
          />
        </div>
      </el-card>
    </div>
  </div>
</template>

<script setup lang="ts">
import { computed, onMounted, reactive, ref } from 'vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import { DataAnalysis, Connection, Delete, Refresh, Search } from '@element-plus/icons-vue'
import {
  quantDataApi,
  type QualityCheckRequest,
  type QualityIssue,
  type QualityIssueQuery,
  type QualityIssueType,
  type QualityReport
} from '@/api/quantData'
import {
  dataMonitorApi,
  type MonitorAlert,
  type RepairTask
} from '@/api/dataMonitor'

const sourceOptions = ['astock_data', 'tushare', 'akshare', 'baostock', 'adata']

const issueTypeOptions: { value: QualityIssueType; label: string; severity: 'error' | 'warning' }[] = [
  { value: 'missing_value', label: '关键字段缺失', severity: 'error' },
  { value: 'ohlc_logic', label: 'OHLC 逻辑错误', severity: 'error' },
  { value: 'non_positive', label: '价格非正数', severity: 'error' },
  { value: 'negative_volume', label: '成交量为负', severity: 'error' },
  { value: 'duplicate', label: '重复记录', severity: 'error' },
  { value: 'future_date', label: '未来日期', severity: 'error' },
  { value: 'trading_day_gap', label: '交易日缺口', severity: 'warning' },
  { value: 'price_limit', label: '涨跌停越界', severity: 'warning' },
  { value: 'zero_amount', label: '成交额为零', severity: 'warning' }
]

const issueTypeMap = computed(() => {
  const map: Record<string, { label: string; severity: 'error' | 'warning' }> = {}
  for (const opt of issueTypeOptions) map[opt.value] = { label: opt.label, severity: opt.severity }
  return map
})

function issueTypeLabel(type?: string) {
  return type ? issueTypeMap.value[type]?.label || type : '-'
}

function severityTagType(severity?: string) {
  return severity === 'error' ? 'danger' : 'warning'
}

// ---------------- 校验表单 ----------------
const form = reactive({
  symbolsText: '',
  dateRange: [] as string[],
  period: 'daily' as 'daily' | 'weekly' | 'monthly',
  limit: 20000,
  issueTypes: [] as QualityIssueType[],
  checkGaps: true,
  persist: true,
  autoRepair: true,
  repairSources: [] as string[]
})

const running = ref(false)
const lastCheckId = ref<string>('')

function parseSymbols(text: string): string[] | undefined {
  const list = text
    .split(/[,，\s]+/)
    .map((s) => s.trim())
    .filter(Boolean)
  return list.length ? list : undefined
}

async function runCheck() {
  running.value = true
  try {
    const payload: QualityCheckRequest = {
      symbols: parseSymbols(form.symbolsText),
      start_date: form.dateRange?.[0],
      end_date: form.dateRange?.[1],
      period: form.period,
      limit: form.limit,
      check_gaps: form.checkGaps,
      persist: form.persist
    }
    if (form.issueTypes.length) payload.issue_types = form.issueTypes

    const monitorRes = await dataMonitorApi.runCheck({
      symbols: parseSymbols(form.symbolsText),
      start_date: form.dateRange?.[0],
      end_date: form.dateRange?.[1],
      period: form.period,
      data_source: filters.data_source || undefined,
      limit: form.limit,
      check_gaps: form.checkGaps,
      auto_repair: form.autoRepair,
      repair_sources: form.repairSources.length ? form.repairSources : undefined
    })
    const monitorResult: any = (monitorRes as any)?.data || {}
    lastCheckId.value = monitorResult.check_id || ''

    const res = await quantDataApi.runQualityCheck(payload)
    const result: any = (res as any)?.data || {}
    lastCheckId.value = result.check_id || lastCheckId.value
    ElMessage.success(
      `校验完成：扫描 ${result.scanned ?? 0} 条行情，发现 ${result.total_issues ?? 0} 个问题，` +
      `${monitorResult.alerts_created ?? 0} 条告警，${monitorResult.repairs_succeeded ?? 0} 项自动修正成功`
    )
    await Promise.all([loadReport(lastCheckId.value), loadIssues(), loadMonitorData()])
  } catch (e: any) {
    ElMessage.error(e?.message || '执行校验失败')
  } finally {
    running.value = false
  }
}

// ---------------- 报告 ----------------
const report = ref<QualityReport | null>(null)
const loadingReport = ref(false)

const hasTypeStats = computed(() => Object.keys(report.value?.by_type || {}).length > 0)

const typeStats = computed(() => {
  const byType = report.value?.by_type || {}
  const max = Math.max(1, ...Object.values(byType))
  return Object.entries(byType)
    .sort((a, b) => b[1] - a[1])
    .map(([type, count]) => ({
      type,
      label: issueTypeLabel(type),
      count,
      percent: Math.round((count / max) * 100),
      severity: issueTypeMap.value[type]?.severity || 'warning'
    }))
})

const symbolStats = computed(() => {
  const top = report.value?.top_symbols || {}
  const total = Object.values(top).reduce((a, b) => a + b, 0) || 1
  return Object.entries(top)
    .sort((a, b) => b[1] - a[1])
    .map(([symbol, count]) => ({ symbol, count, percent: Math.round((count / total) * 100) }))
})

async function loadReport(checkId?: string) {
  loadingReport.value = true
  try {
    const res = await quantDataApi.getQualityReport(checkId)
    report.value = ((res as any)?.data || null) as QualityReport | null
    if (!checkId && report.value?.check_id) lastCheckId.value = report.value.check_id
  } catch (e: any) {
    ElMessage.error(e?.message || '获取质量报告失败')
  } finally {
    loadingReport.value = false
  }
}

// ---------------- 问题列表 ----------------
const issues = ref<QualityIssue[]>([])
const loadingIssues = ref(false)
const clearing = ref(false)
const filters = reactive<QualityIssueQuery>({
  symbol: '',
  issue_type: '',
  severity: '',
  check_id: '',
  data_source: ''
})
const page = reactive({ current: 1, size: 20, total: 0 })

async function loadIssues() {
  loadingIssues.value = true
  try {
    const params: QualityIssueQuery = {
      limit: page.size,
      skip: (page.current - 1) * page.size
    }
    if (filters.symbol) params.symbol = filters.symbol
    if (filters.issue_type) params.issue_type = filters.issue_type
    if (filters.severity) params.severity = filters.severity
    if (filters.check_id) params.check_id = filters.check_id

    const res = await quantDataApi.getQualityIssues(params)
    const data: any = (res as any)?.data || {}
    issues.value = Array.isArray(data.items) ? data.items : []
    page.total = Number(data.total || 0)
  } catch (e: any) {
    ElMessage.error(e?.message || '查询质量问题失败')
  } finally {
    loadingIssues.value = false
  }
}

function applyFilters() {
  page.current = 1
  loadIssues()
}

function resetFilters() {
  filters.symbol = ''
  filters.issue_type = ''
  filters.severity = ''
  filters.check_id = ''
  page.current = 1
  loadIssues()
}

function filterBySymbol(symbol: string) {
  filters.symbol = symbol
  applyFilters()
}

async function clearIssues() {
  try {
    await ElMessageBox.confirm(
      filters.check_id
        ? `确定清理批次 ${filters.check_id} 的问题记录吗？`
        : '未指定批次，将清空全部质量问题记录，确定继续吗？',
      '清理确认',
      { type: 'warning', confirmButtonText: '确定清理', cancelButtonText: '取消' }
    )
  } catch {
    return
  }
  clearing.value = true
  try {
    const res = await quantDataApi.clearQualityIssues(filters.check_id || undefined)
    const deleted = (res as any)?.data?.deleted ?? 0
    ElMessage.success(`已清理 ${deleted} 条问题记录`)
    await Promise.all([loadReport(), loadIssues()])
  } catch (e: any) {
    ElMessage.error(e?.message || '清理失败')
  } finally {
    clearing.value = false
  }
}

onMounted(async () => {
  await Promise.all([loadReport(), loadIssues(), loadMonitorData()])
})

// ---------------- 告警与修正 ----------------
const alerts = ref<MonitorAlert[]>([])
const repairs = ref<RepairTask[]>([])
const loadingMonitor = ref(false)
const runningConsensus = ref(false)
const consensusResult = ref<Record<string, any> | null>(null)
const consensusForm = reactive({
  code: '',
  sources: [] as string[],
  relativeTolerance: 0.0002,
  alert: true,
  autoRepair: false
})

async function loadMonitorData() {
  loadingMonitor.value = true
  try {
    const [alertRes, repairRes] = await Promise.all([
      dataMonitorApi.listAlerts({ limit: 100 }),
      dataMonitorApi.listRepairs({ limit: 100 })
    ])
    alerts.value = ((alertRes as any)?.data?.items || []) as MonitorAlert[]
    repairs.value = ((repairRes as any)?.data?.items || []) as RepairTask[]
  } catch (e: any) {
    ElMessage.error(e?.message || '加载告警数据失败')
  } finally {
    loadingMonitor.value = false
  }
}

function alertStatusLabel(status: string) {
  const map: Record<string, string> = {
    open: '待处理', acknowledged: '已确认', ignored: '已忽略',
    repairing: '修正中', resolved: '已解决', repair_failed: '修正失败'
  }
  return map[status] || status
}

function alertStatusTag(status: string) {
  if (status === 'resolved') return 'success'
  if (status === 'repair_failed') return 'danger'
  if (status === 'repairing') return 'warning'
  return 'info'
}

function repairStatusLabel(status: string) {
  const map: Record<string, string> = {
    pending: '待执行', running: '执行中', success: '成功', failed: '失败'
  }
  return map[status] || status
}

function repairStatusTag(status: string) {
  return status === 'success' ? 'success' : status === 'failed' ? 'danger' : 'warning'
}

async function acknowledgeAlert(row: MonitorAlert) {
  try {
    await dataMonitorApi.updateAlertStatus(row.alert_id, 'acknowledged')
    ElMessage.success('告警已确认')
    await loadMonitorData()
  } catch (e: any) {
    ElMessage.error(e?.message || '操作失败')
  }
}

async function ignoreAlert(row: MonitorAlert) {
  try {
    await dataMonitorApi.updateAlertStatus(row.alert_id, 'ignored', '人工判断为可忽略')
    ElMessage.success('告警已忽略')
    await loadMonitorData()
  } catch (e: any) {
    ElMessage.error(e?.message || '操作失败')
  }
}

async function repairAlert(row: MonitorAlert) {
  try {
    await dataMonitorApi.createRepair({
      alert_id: row.alert_id,
      symbol: row.symbol,
      trade_date: row.trade_date || new Date().toISOString().slice(0, 10),
      period: form.period,
      preferred_sources: form.repairSources,
      execute: true
    })
    ElMessage.success('修正任务已执行')
    await loadMonitorData()
  } catch (e: any) {
    ElMessage.error(e?.message || '修正失败')
  }
}

async function retryRepair(row: RepairTask) {
  try {
    await dataMonitorApi.executeRepair(row.task_id)
    ElMessage.success('修正任务重试成功')
    await loadMonitorData()
  } catch (e: any) {
    ElMessage.error(e?.message || '重试失败')
  }
}

async function runConsensus() {
  const code = consensusForm.code.trim()
  if (!code) {
    ElMessage.warning('请输入股票代码')
    return
  }
  runningConsensus.value = true
  try {
    const res = await dataMonitorApi.consensus({
      code,
      period: 'day',
      limit: 120,
      sources: consensusForm.sources.length ? consensusForm.sources : undefined,
      relative_tolerance: consensusForm.relativeTolerance,
      alert: consensusForm.alert,
      auto_repair: consensusForm.autoRepair
    })
    consensusResult.value = ((res as any)?.data || null) as Record<string, any>
    const status = consensusResult.value?.consensus?.status
    ElMessage[status === 'conflict' ? 'warning' : 'success'](
      `多源校准完成：${status || 'unknown'}`
    )
    await loadMonitorData()
  } catch (e: any) {
    ElMessage.error(e?.message || '多源校准失败')
  } finally {
    runningConsensus.value = false
  }
}
</script>

<style scoped>
.data-quality-management {
  padding: 20px;
}

.page-header {
  margin-bottom: 20px;
}

.header-content {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 16px;
  flex-wrap: wrap;
}

.page-title {
  display: flex;
  align-items: center;
  gap: 8px;
  margin: 0 0 6px;
  font-size: 22px;
  font-weight: 600;
}

.title-icon {
  color: var(--el-color-primary);
}

.page-description {
  margin: 0;
  font-size: 13px;
  color: var(--el-text-color-secondary);
  max-width: 760px;
  line-height: 1.6;
}

.header-actions {
  display: flex;
  gap: 8px;
}

.section-card {
  margin-bottom: 16px;
  border-radius: 10px;
}

.card-title {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  font-weight: 600;
}

.table-actions {
  display: flex;
  gap: 8px;
}

.check-form :deep(.el-form-item) {
  margin-bottom: 12px;
}

.stat-row {
  margin-bottom: 16px;
}

.stat-card {
  border-radius: 10px;
  margin-bottom: 16px;
}

.stat-label {
  font-size: 13px;
  color: var(--el-text-color-secondary);
  margin-bottom: 8px;
}

.stat-value {
  font-size: 26px;
  font-weight: 600;
  line-height: 1;
}

.stat-value.total {
  color: var(--el-color-primary);
}

.stat-value.error {
  color: var(--el-color-danger);
}

.stat-value.warning {
  color: var(--el-color-warning);
}

.distribution {
  display: flex;
  flex-direction: column;
  gap: 12px;
  max-height: 320px;
  overflow-y: auto;
}

.distribution-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  margin-bottom: 4px;
  font-size: 13px;
}

.distribution-name {
  color: var(--el-text-color-regular);
}

.filter-form {
  margin-bottom: 8px;
}

.filter-form :deep(.el-form-item) {
  margin-bottom: 12px;
}

.pagination {
  display: flex;
  justify-content: flex-end;
  margin-top: 12px;
}

.empty-hint {
  padding: 16px 0;
  text-align: center;
  font-size: 13px;
  color: var(--el-text-color-secondary);
}

.sub-title {
  margin-bottom: 8px;
  font-size: 13px;
  font-weight: 600;
}

.consensus-result {
  display: flex;
  align-items: center;
  gap: 12px;
  margin-top: 12px;
  font-size: 13px;
}

@media (max-width: 768px) {
  .data-quality-management {
    padding: 12px;
  }

  .header-actions {
    width: 100%;
  }

  .header-actions .el-button {
    flex: 1;
  }
}
</style>
