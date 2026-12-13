<template>
  <div class="backtest">
    <!-- 页面头部 -->
    <div class="page-header">
      <div class="header-content">
        <div class="header-info">
          <h1 class="page-title">
            <el-icon class="title-icon"><TrendCharts /></el-icon>
            量化回测
          </h1>
          <p class="page-description">
            基于历史行情与统一复权口径回放策略：T 日收盘出信号，T+1 开盘成交，含 T+1、涨跌停、停牌、手续费与风控规则。
          </p>
        </div>
        <div class="header-actions">
          <el-button :loading="loadingStrategies" @click="loadStrategies">
            <el-icon><Refresh /></el-icon>
            刷新策略
          </el-button>
          <el-button type="primary" :loading="running" @click="runBacktest">
            <el-icon><VideoPlay /></el-icon>
            开始回测
          </el-button>
        </div>
      </div>
    </div>

    <div class="page-content">
      <el-row :gutter="16">
        <!-- 配置面板 -->
        <el-col :lg="8" :md="24" :sm="24">
          <el-card shadow="never" class="section-card">
            <template #header><div class="card-title"><span>回测配置</span></div></template>

            <el-form label-position="top" size="default">
              <el-form-item label="股票代码（可多选，逗号分隔）">
                <el-select
                  v-model="form.symbols"
                  multiple
                  filterable
                  allow-create
                  default-first-option
                  :reserve-keyword="false"
                  placeholder="如 000001, 600519"
                  style="width: 100%"
                >
                  <el-option v-for="s in symbolOptions" :key="s.symbol" :label="`${s.symbol} ${s.name || ''}`" :value="s.symbol" />
                </el-select>
              </el-form-item>

              <el-form-item label="回测区间">
                <el-date-picker
                  v-model="dateRange"
                  type="daterange"
                  value-format="YYYY-MM-DD"
                  range-separator="至"
                  start-placeholder="开始日期"
                  end-placeholder="结束日期"
                  style="width: 100%"
                />
              </el-form-item>

              <el-form-item label="策略">
                <el-select v-model="form.strategy" placeholder="选择策略" style="width: 100%" @change="onStrategyChange">
                  <el-option v-for="s in strategies" :key="s.name" :label="s.label" :value="s.name">
                    <span>{{ s.label }}</span>
                    <span class="option-desc">{{ s.name }}</span>
                  </el-option>
                </el-select>
              </el-form-item>

              <!-- 策略参数 -->
              <template v-if="currentStrategy && currentStrategy.params.length">
                <el-form-item v-for="p in currentStrategy.params" :key="p.name" :label="p.label">
                  <el-input-number
                    v-if="p.type === 'int' || p.type === 'float'"
                    v-model="form.strategy_params[p.name]"
                    :min="p.min"
                    :max="p.max"
                    :step="p.type === 'int' ? 1 : 0.01"
                    :precision="p.type === 'int' ? 0 : 2"
                    style="width: 100%"
                  />
                  <el-input v-else v-model="form.strategy_params[p.name]" />
                </el-form-item>
              </template>

              <el-form-item label="初始资金">
                <el-input-number v-model="form.initial_cash" :min="10000" :step="100000" style="width: 100%" />
              </el-form-item>

              <el-form-item label="复权方式">
                <el-radio-group v-model="form.adjust">
                  <el-radio-button label="hfq">后复权</el-radio-button>
                  <el-radio-button label="qfq">前复权</el-radio-button>
                  <el-radio-button label="none">不复权</el-radio-button>
                </el-radio-group>
                <div v-if="form.adjust === 'qfq'" class="field-hint warning">
                  前复权以区间末日为基准，回测早期会隐含未来信息，建议使用后复权。
                </div>
              </el-form-item>

              <el-row :gutter="12">
                <el-col :span="12">
                  <el-form-item label="单标仓位">
                    <el-input-number v-model="form.position_pct" :min="0.01" :max="1" :step="0.05" :precision="2" style="width: 100%" />
                  </el-form-item>
                </el-col>
                <el-col :span="12">
                  <el-form-item label="最大持仓数">
                    <el-input-number v-model="form.max_positions" :min="1" :max="50" style="width: 100%" />
                  </el-form-item>
                </el-col>
              </el-row>

              <el-form-item label="滑点（万分之）">
                <el-input-number v-model="form.slippage_bps" :min="0" :max="500" style="width: 100%" />
              </el-form-item>

              <el-divider content-position="left">
                <span class="divider-title">风控</span>
              </el-divider>

              <el-row :gutter="12">
                <el-col :span="12">
                  <el-form-item label="个股止损">
                    <el-input-number v-model="form.stop_loss_pct" :min="0" :max="1" :step="0.01" :precision="2" placeholder="不启用" style="width: 100%" />
                  </el-form-item>
                </el-col>
                <el-col :span="12">
                  <el-form-item label="个股止盈">
                    <el-input-number v-model="form.take_profit_pct" :min="0" :max="5" :step="0.01" :precision="2" placeholder="不启用" style="width: 100%" />
                  </el-form-item>
                </el-col>
              </el-row>

              <el-row :gutter="12">
                <el-col :span="12">
                  <el-form-item label="组合最大回撤止损">
                    <el-input-number v-model="form.max_drawdown_stop" :min="0" :max="1" :step="0.01" :precision="2" placeholder="不启用" style="width: 100%" />
                  </el-form-item>
                </el-col>
                <el-col :span="12">
                  <el-form-item label="单日亏损上限">
                    <el-input-number v-model="form.daily_loss_limit" :min="0" :max="1" :step="0.01" :precision="2" placeholder="不启用" style="width: 100%" />
                  </el-form-item>
                </el-col>
              </el-row>

              <el-form-item>
                <el-checkbox v-model="form.enforce_t_plus_1">执行 T+1（当日买入不可卖出）</el-checkbox>
              </el-form-item>
              <el-form-item>
                <el-checkbox v-model="form.reject_limit_up_buy">涨停时拒绝买入</el-checkbox>
              </el-form-item>

              <el-button type="primary" :loading="running" style="width: 100%" @click="runBacktest">
                运行回测
              </el-button>
            </el-form>
          </el-card>
        </el-col>

        <!-- 结果 -->
        <el-col :lg="16" :md="24" :sm="24">
          <!-- 提示 -->
          <el-alert
            v-if="warnings.length"
            class="mb-16"
            type="warning"
            show-icon
            :closable="false"
            title="回测提示"
          >
            <ul class="warning-list">
              <li v-for="(w, i) in warnings" :key="i">{{ w }}</li>
            </ul>
          </el-alert>

          <!-- 指标卡片 -->
          <el-row :gutter="16" class="stat-row">
            <el-col v-for="m in metricCards" :key="m.label" :md="6" :sm="12" :xs="24">
              <el-card shadow="never" class="stat-card">
                <div class="stat-label">{{ m.label }}</div>
                <div class="stat-value" :class="m.cls">{{ m.value }}</div>
              </el-card>
            </el-col>
          </el-row>

          <!-- 净值曲线 -->
          <el-card shadow="never" class="section-card">
            <template #header>
              <div class="card-title">
                <span>净值曲线</span>
                <div class="card-title-actions">
                  <el-tag v-if="result?.metrics.halted" type="danger" size="small">
                    风控中止：{{ result?.metrics.halt_reason }}
                  </el-tag>
                  <el-tag v-else-if="result" type="success" size="small">
                    耗时 {{ result.duration_seconds }}s
                  </el-tag>
                </div>
              </div>
            </template>
            <div v-loading="running" class="chart-wrap">
              <v-chart v-if="equityPoints.length" class="chart" :option="chartOption" autoresize />
              <div v-else-if="!running" class="empty-hint">运行回测后显示净值曲线</div>
            </div>
          </el-card>

          <!-- 明细 -->
          <el-card shadow="never" class="section-card">
            <template #header>
              <div class="card-title">
                <span>回测明细</span>
                <div class="card-title-actions">
                  <el-button size="small" :disabled="!result" @click="exportTrades">
                    <el-icon><Download /></el-icon>
                    导出成交
                  </el-button>
                </div>
              </div>
            </template>
            <el-tabs v-model="activeTab">
              <el-tab-pane :label="`成交记录 (${trades.length})`" name="trades">
                <el-table :data="pagedTrades" size="small" max-height="360" empty-text="暂无成交">
                  <el-table-column prop="date" label="日期" width="110" />
                  <el-table-column prop="symbol" label="代码" width="100" />
                  <el-table-column label="方向" width="80">
                    <template #default="{ row }">
                      <el-tag :type="row.side === 'buy' ? 'danger' : 'success'" size="small">
                        {{ row.side === 'buy' ? '买入' : '卖出' }}
                      </el-tag>
                    </template>
                  </el-table-column>
                  <el-table-column prop="quantity" label="数量" width="90" align="right" />
                  <el-table-column prop="price" label="价格" width="90" align="right" />
                  <el-table-column prop="commission" label="手续费" width="90" align="right" />
                  <el-table-column label="盈亏" width="100" align="right">
                    <template #default="{ row }">
                      <span v-if="row.pnl !== null" :class="row.pnl >= 0 ? 'gain' : 'loss'">
                        {{ formatMoney(row.pnl) }}
                      </span>
                      <span v-else>-</span>
                    </template>
                  </el-table-column>
                  <el-table-column prop="reason" label="原因" min-width="140" show-overflow-tooltip />
                </el-table>
                <el-pagination
                  v-if="trades.length > tradePageSize"
                  v-model:current-page="tradePage"
                  :page-size="tradePageSize"
                  :total="trades.length"
                  layout="total, prev, pager, next"
                  class="pagination"
                />
              </el-tab-pane>

              <el-tab-pane :label="`期末持仓 (${positions.length})`" name="positions">
                <el-table :data="positions" size="small" max-height="360" empty-text="期末无持仓">
                  <el-table-column prop="symbol" label="代码" width="110" />
                  <el-table-column prop="quantity" label="数量" width="110" align="right" />
                  <el-table-column prop="avg_cost" label="成本价" width="110" align="right" />
                  <el-table-column prop="last_price" label="最新价" width="110" align="right" />
                  <el-table-column prop="market_value" label="市值" width="130" align="right" />
                  <el-table-column label="浮动盈亏" min-width="120" align="right">
                    <template #default="{ row }">
                      <span :class="row.unrealized_pnl >= 0 ? 'gain' : 'loss'">
                        {{ formatMoney(row.unrealized_pnl) }}
                      </span>
                    </template>
                  </el-table-column>
                </el-table>
              </el-tab-pane>
            </el-tabs>
          </el-card>
        </el-col>
      </el-row>
    </div>
  </div>
</template>

<script setup lang="ts">
import { computed, onMounted, reactive, ref } from 'vue'
import { ElMessage } from 'element-plus'
import { Download, Refresh, TrendCharts, VideoPlay } from '@element-plus/icons-vue'
import { use as echartsUse } from 'echarts/core'
import { LineChart } from 'echarts/charts'
import {
  GridComponent,
  TooltipComponent,
  DataZoomComponent,
  LegendComponent,
  MarkLineComponent
} from 'echarts/components'
import { CanvasRenderer } from 'echarts/renderers'
import VChart from 'vue-echarts'
import type { EChartsOption } from 'echarts'

import backtestApi, {
  type BacktestResult,
  type BacktestTrade,
  type BacktestPosition,
  type StrategyInfo
} from '@/api/backtest'
import { ApiClient } from '@/api/request'

echartsUse([
  LineChart,
  GridComponent,
  TooltipComponent,
  DataZoomComponent,
  LegendComponent,
  MarkLineComponent,
  CanvasRenderer
])

// ==================== 状态 ====================
const strategies = ref<StrategyInfo[]>([])
const loadingStrategies = ref(false)
const running = ref(false)
const result = ref<BacktestResult | null>(null)
const symbolOptions = ref<{ symbol: string; name?: string }[]>([])
const activeTab = ref('trades')
const tradePage = ref(1)
const tradePageSize = 20

const today = new Date()
const oneYearAgo = new Date(today.getTime() - 365 * 24 * 3600 * 1000)

const toDateStr = (d: Date) => d.toISOString().slice(0, 10)

const dateRange = ref<[string, string]>([toDateStr(oneYearAgo), toDateStr(today)])

const form = reactive({
  symbols: [] as string[],
  strategy: 'ma_cross',
  strategy_params: {} as Record<string, any>,
  initial_cash: 1_000_000,
  market: 'CN',
  adjust: 'hfq' as 'hfq' | 'qfq' | 'none',
  position_pct: 0.2,
  max_positions: 5,
  slippage_bps: 0,
  stop_loss_pct: undefined as number | undefined,
  take_profit_pct: undefined as number | undefined,
  max_drawdown_stop: undefined as number | undefined,
  daily_loss_limit: undefined as number | undefined,
  enforce_t_plus_1: true,
  reject_limit_up_buy: true
})

// ==================== 计算属性 ====================
const currentStrategy = computed(() => strategies.value.find(s => s.name === form.strategy))

const equityPoints = computed(() => result.value?.equity_curve || [])
const trades = computed<BacktestTrade[]>(() => result.value?.trades || [])
const positions = computed<BacktestPosition[]>(() => result.value?.positions || [])
const warnings = computed(() => result.value?.warnings || [])
const pagedTrades = computed(() =>
  trades.value.slice((tradePage.value - 1) * tradePageSize, tradePage.value * tradePageSize)
)

const pct = (v?: number) => (v === undefined || v === null ? '-' : `${(v * 100).toFixed(2)}%`)
const num = (v?: number, digits = 2) => (v === undefined || v === null ? '-' : v.toFixed(digits))
const formatMoney = (v: number) => v.toLocaleString('zh-CN', { minimumFractionDigits: 2, maximumFractionDigits: 2 })

const metricCards = computed(() => {
  const m = result.value?.metrics
  if (!m) {
    return [
      { label: '总收益率', value: '-', cls: '' },
      { label: '年化收益', value: '-', cls: '' },
      { label: '最大回撤', value: '-', cls: '' },
      { label: '夏普比率', value: '-', cls: '' }
    ]
  }
  const retCls = (m.total_return || 0) >= 0 ? 'gain' : 'loss'
  return [
    { label: '总收益率', value: pct(m.total_return), cls: retCls },
    { label: '年化收益', value: pct(m.annualized_return), cls: (m.annualized_return || 0) >= 0 ? 'gain' : 'loss' },
    { label: '最大回撤', value: pct(m.max_drawdown), cls: 'loss' },
    { label: '夏普比率', value: num(m.sharpe_ratio), cls: (m.sharpe_ratio || 0) >= 1 ? 'gain' : '' },
    { label: '期末净值', value: formatMoney(m.final_equity || 0), cls: '' },
    { label: '胜率', value: pct(m.win_rate), cls: '' },
    { label: '盈亏比', value: num(m.profit_factor), cls: '' },
    { label: '成交笔数', value: String(m.trade_count ?? 0), cls: '' }
  ]
})

const chartOption = computed<EChartsOption>(() => {
  const points = equityPoints.value
  if (!points.length) return {}

  const dates = points.map(p => p.date)
  const equity = points.map(p => p.equity)
  const drawdown = points.map(p => +(p.drawdown * 100).toFixed(2))

  return {
    tooltip: {
      trigger: 'axis',
      axisPointer: { type: 'cross' },
      valueFormatter: (v: any) => (typeof v === 'number' ? v.toFixed(2) : String(v))
    },
    legend: { data: ['净值', '回撤(%)'], right: 10 },
    grid: { left: 60, right: 50, top: 40, bottom: 60 },
    dataZoom: [
      { type: 'inside', start: 0, end: 100 },
      { type: 'slider', start: 0, end: 100, height: 20, bottom: 12 }
    ],
    xAxis: { type: 'category', data: dates, boundaryGap: false },
    yAxis: [
      { type: 'value', name: '净值', scale: true },
      { type: 'value', name: '回撤%', max: 0 }
    ],
    series: [
      {
        name: '净值',
        type: 'line',
        data: equity,
        showSymbol: false,
        lineStyle: { width: 2, color: '#409eff' },
        areaStyle: { opacity: 0.12, color: '#409eff' }
      },
      {
        name: '回撤(%)',
        type: 'line',
        yAxisIndex: 1,
        data: drawdown,
        showSymbol: false,
        lineStyle: { width: 1, color: '#f56c6c', type: 'dashed' },
        areaStyle: { opacity: 0.08, color: '#f56c6c' }
      }
    ]
  }
})

// ==================== 方法 ====================
const loadStrategies = async () => {
  loadingStrategies.value = true
  try {
    const res = await backtestApi.getStrategies()
    strategies.value = res.data?.items || []
    if (!strategies.value.find(s => s.name === form.strategy) && strategies.value.length) {
      form.strategy = strategies.value[0].name
    }
    onStrategyChange()
  } catch (e) {
    console.error(e)
  } finally {
    loadingStrategies.value = false
  }
}

const loadSymbols = async () => {
  try {
    // 用空关键词取一批常见标的作为下拉候选，用户也可以直接输入代码
    const res = await ApiClient.get<any>('/api/markets/CN/stocks/search', { q: '0', limit: 50 })
    const stocks = res.data?.stocks || []
    symbolOptions.value = stocks.map((s: any) => ({ symbol: s.code || s.symbol, name: s.name }))
  } catch (e) {
    console.warn('加载股票列表失败，可直接输入代码', e)
  }
}

const onStrategyChange = () => {
  const params: Record<string, any> = {}
  currentStrategy.value?.params.forEach(p => {
    params[p.name] = p.default
  })
  form.strategy_params = params
}

const runBacktest = async () => {
  if (!form.symbols.length) {
    ElMessage.warning('请至少选择一个股票代码')
    return
  }
  if (!dateRange.value?.[0] || !dateRange.value?.[1]) {
    ElMessage.warning('请选择回测区间')
    return
  }

  running.value = true
  tradePage.value = 1
  try {
    const res = await backtestApi.run({
      symbols: form.symbols,
      start_date: dateRange.value[0],
      end_date: dateRange.value[1],
      initial_cash: form.initial_cash,
      strategy: form.strategy,
      strategy_params: form.strategy_params,
      market: form.market,
      adjust: form.adjust,
      position_pct: form.position_pct,
      max_positions: form.max_positions,
      slippage_bps: form.slippage_bps,
      max_position_pct: null,
      stop_loss_pct: form.stop_loss_pct ?? null,
      take_profit_pct: form.take_profit_pct ?? null,
      max_drawdown_stop: form.max_drawdown_stop ?? null,
      daily_loss_limit: form.daily_loss_limit ?? null,
      enforce_t_plus_1: form.enforce_t_plus_1,
      reject_limit_up_buy: form.reject_limit_up_buy
    })
    result.value = res.data
    ElMessage.success('回测完成')
  } catch (e: any) {
    console.error(e)
  } finally {
    running.value = false
  }
}

const exportTrades = async () => {
  if (!result.value) return
  try {
    await backtestApi.exportTrades(result.value.run_id)
  } catch (e) {
    ElMessage.error('导出失败')
  }
}

onMounted(() => {
  loadStrategies()
  loadSymbols()
})
</script>

<style scoped lang="scss">
.backtest {
  .mb-16 { margin-bottom: 16px; }

  .page-header {
    padding: 20px 24px;
    border-bottom: 1px solid var(--el-border-color-lighter);

    .header-content {
      display: flex;
      align-items: center;
      justify-content: space-between;
      gap: 16px;
      flex-wrap: wrap;
    }

    .page-title {
      display: flex;
      align-items: center;
      gap: 8px;
      margin: 0 0 6px;
      font-size: 20px;
      font-weight: 600;

      .title-icon { color: var(--el-color-primary); }
    }

    .page-description {
      margin: 0;
      max-width: 720px;
      font-size: 13px;
      color: var(--el-text-color-secondary);
    }

    .header-actions { display: flex; gap: 8px; }
  }

  .page-content { padding: 20px 24px; }

  .section-card { margin-bottom: 16px; }

  .card-title {
    display: flex;
    align-items: center;
    justify-content: space-between;
    font-weight: 600;

    .card-title-actions { display: flex; align-items: center; gap: 8px; }
  }

  .stat-row { margin-bottom: 16px; }

  .stat-card {
    margin-bottom: 12px;
    text-align: center;

    .stat-label {
      font-size: 12px;
      color: var(--el-text-color-secondary);
      margin-bottom: 6px;
    }

    .stat-value {
      font-size: 20px;
      font-weight: 600;
      font-variant-numeric: tabular-nums;

      &.gain { color: #f56c6c; }
      &.loss { color: #67c23a; }
    }
  }

  .chart-wrap { position: relative; min-height: 320px; }
  .chart { height: 320px; width: 100%; }

  .empty-hint {
    position: absolute;
    inset: 0;
    display: flex;
    align-items: center;
    justify-content: center;
    color: var(--el-text-color-placeholder);
    font-size: 13px;
  }

  .option-desc {
    float: right;
    color: var(--el-text-color-placeholder);
    font-size: 12px;
  }

  .field-hint {
    width: 100%;
    margin-top: 6px;
    font-size: 12px;
    color: var(--el-text-color-secondary);

    &.warning { color: var(--el-color-warning); }
  }

  .divider-title { font-size: 13px; color: var(--el-text-color-secondary); }

  .warning-list {
    margin: 0;
    padding-left: 18px;
    font-size: 12px;
    line-height: 1.7;
  }

  .gain { color: #f56c6c; }
  .loss { color: #67c23a; }

  .pagination { margin-top: 12px; justify-content: flex-end; }
}
</style>
