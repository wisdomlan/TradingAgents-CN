<template>
  <div class="risk-monitoring">
    <!-- 页面头部 -->
    <div class="page-header">
      <div class="header-content">
        <div class="header-info">
          <h1 class="page-title">
            <el-icon class="title-icon"><DataLine /></el-icon>
            风控与监控
          </h1>
          <p class="page-description">
            模拟盘账户的净值监控、绩效归因、资产分布与风控规则。风控检查在每次下单与盘中账户检查时执行并留痕。
          </p>
        </div>
        <div class="header-actions">
          <el-button :loading="loading" @click="loadAll">
            <el-icon><Refresh /></el-icon>
            刷新
          </el-button>
          <el-button type="primary" :loading="checking" @click="runAccountCheck">
            <el-icon><CircleCheck /></el-icon>
            账户风控检查
          </el-button>
        </div>
      </div>
    </div>

    <div class="page-content">
      <el-tabs v-model="activeTab">
        <!-- ============ 监控报表 ============ -->
        <el-tab-pane label="监控报表" name="monitor">
          <!-- 概览 -->
          <el-row :gutter="16" class="stat-row">
            <el-col v-for="card in overviewCards" :key="card.label" :md="6" :sm="12" :xs="24">
              <el-card shadow="never" class="stat-card">
                <div class="stat-label">{{ card.label }}</div>
                <div class="stat-value" :class="card.cls">{{ card.value }}</div>
                <div class="stat-sub">{{ card.sub }}</div>
              </el-card>
            </el-col>
          </el-row>

          <!-- 净值曲线 -->
          <el-card shadow="never" class="section-card">
            <template #header>
              <div class="card-title">
                <span>净值曲线</span>
                <div class="card-title-actions">
                  <el-tag v-if="curve?.approximation" type="warning" size="small">近似重建</el-tag>
                  <el-tag v-if="curve" type="info" size="small">{{ curve.points.length }} 个采样点</el-tag>
                </div>
              </div>
            </template>
            <el-alert
              v-if="curve?.approximation"
              class="mb-16"
              type="info"
              :closable="false"
              show-icon
              :title="curve.note"
            />
            <div v-loading="loading" class="chart-wrap">
              <v-chart v-if="curvePoints.length" class="chart" :option="curveOption" autoresize />
              <div v-else class="empty-hint">暂无成交记录，净值曲线将在首次交易后生成</div>
            </div>
          </el-card>

          <el-row :gutter="16">
            <!-- 资产分布 -->
            <el-col :lg="10" :md="24" :sm="24">
              <el-card shadow="never" class="section-card">
                <template #header><div class="card-title"><span>资产分布</span></div></template>
                <div class="allocation">
                  <div v-for="item in allocation?.by_market || []" :key="item.market" class="alloc-row">
                    <span class="alloc-label">{{ marketLabel(item.market) }}</span>
                    <div class="alloc-bar">
                      <div class="alloc-fill" :style="{ width: `${item.pct * 100}%` }"></div>
                    </div>
                    <span class="alloc-pct">{{ (item.pct * 100).toFixed(1) }}%</span>
                  </div>
                  <div v-if="!(allocation?.by_market || []).length" class="empty-hint small">暂无持仓</div>
                </div>
                <div class="cash-block">
                  <span class="muted">现金：</span>
                  <span v-for="(v, c) in allocation?.cash || {}" :key="c" class="cash-item">
                    {{ c }} {{ formatMoney(v) }}
                  </span>
                </div>
              </el-card>
            </el-col>

            <!-- 绩效归因 -->
            <el-col :lg="14" :md="24" :sm="24">
              <el-card shadow="never" class="section-card">
                <template #header>
                  <div class="card-title">
                    <span>绩效归因（{{ performance?.days || 90 }} 天）</span>
                    <div class="card-title-actions">
                      <el-tag size="small" type="info">成交 {{ performance?.trade_count || 0 }} 笔</el-tag>
                      <el-tag size="small" type="info">手续费 {{ formatMoney(performance?.total_fee || 0) }}</el-tag>
                    </div>
                  </div>
                </template>
                <el-table :data="(performance?.contributions || []).slice(0, 8)" size="small" max-height="260" empty-text="暂无成交">
                  <el-table-column prop="symbol" label="代码" width="100" />
                  <el-table-column label="盈亏" width="130" align="right">
                    <template #default="{ row }">
                      <span :class="row.pnl >= 0 ? 'gain' : 'loss'">{{ formatMoney(row.pnl) }}</span>
                    </template>
                  </el-table-column>
                  <el-table-column prop="trades" label="成交笔数" width="100" align="right" />
                  <el-table-column prop="fee" label="手续费" width="110" align="right" />
                  <el-table-column prop="turnover" label="成交额" min-width="120" align="right" />
                </el-table>
              </el-card>
            </el-col>
          </el-row>

          <!-- 持仓 -->
          <el-card shadow="never" class="section-card">
            <template #header>
              <div class="card-title">
                <span>当前持仓</span>
                <el-tag type="info" size="small">{{ overview?.position_count || 0 }} 只</el-tag>
              </div>
            </template>
            <el-table :data="overview?.positions || []" size="small" max-height="320" empty-text="暂无持仓">
              <el-table-column prop="symbol" label="代码" width="110" />
              <el-table-column label="市场" width="90">
                <template #default="{ row }">{{ marketLabel(row.market) }}</template>
              </el-table-column>
              <el-table-column prop="quantity" label="数量" width="100" align="right" />
              <el-table-column prop="avg_cost" label="成本" width="100" align="right" />
              <el-table-column prop="last_price" label="最新价" width="100" align="right" />
              <el-table-column prop="market_value" label="市值" width="120" align="right" />
              <el-table-column label="浮盈亏" width="120" align="right">
                <template #default="{ row }">
                  <span :class="row.unrealized_pnl >= 0 ? 'gain' : 'loss'">{{ formatMoney(row.unrealized_pnl) }}</span>
                </template>
              </el-table-column>
              <el-table-column label="收益率" min-width="100" align="right">
                <template #default="{ row }">
                  <span :class="row.return_pct >= 0 ? 'gain' : 'loss'">{{ (row.return_pct * 100).toFixed(2) }}%</span>
                </template>
              </el-table-column>
            </el-table>
          </el-card>
        </el-tab-pane>

        <!-- ============ 风控设置 ============ -->
        <el-tab-pane label="风控规则" name="rules">
          <el-row :gutter="16">
            <el-col :lg="12" :md="24" :sm="24">
              <el-card shadow="never" class="section-card">
                <template #header>
                  <div class="card-title">
                    <span>风控规则</span>
                    <el-switch v-model="rulesForm.enabled" active-text="启用" inactive-text="停用" />
                  </div>
                </template>

                <el-form label-width="150px">
                  <el-divider content-position="left"><span class="divider-title">下单限制</span></el-divider>
                  <el-form-item label="单笔最大金额">
                    <el-input-number v-model="rulesForm.max_order_amount" :min="0" :step="10000" style="width: 100%" />
                  </el-form-item>
                  <el-form-item label="单票仓位上限">
                    <el-input-number v-model="rulesForm.max_position_pct" :min="0" :max="1" :step="0.01" :precision="2" style="width: 100%" />
                  </el-form-item>
                  <el-form-item label="最大持仓数">
                    <el-input-number v-model="rulesForm.max_positions" :min="1" style="width: 100%" />
                  </el-form-item>
                  <el-form-item label="单日成交次数">
                    <el-input-number v-model="rulesForm.max_daily_orders" :min="1" style="width: 100%" />
                  </el-form-item>
                  <el-form-item label="单日成交金额">
                    <el-input-number v-model="rulesForm.max_daily_amount" :min="0" :step="100000" style="width: 100%" />
                  </el-form-item>

                  <el-divider content-position="left"><span class="divider-title">账户级</span></el-divider>
                  <el-form-item label="单日亏损上限">
                    <el-input-number v-model="rulesForm.daily_loss_limit" :min="0" :max="1" :step="0.01" :precision="2" placeholder="不启用" style="width: 100%" />
                  </el-form-item>
                  <el-form-item label="组合最大回撤">
                    <el-input-number v-model="rulesForm.max_drawdown_stop" :min="0" :max="1" :step="0.01" :precision="2" placeholder="不启用" style="width: 100%" />
                  </el-form-item>
                  <el-form-item label="个股止损">
                    <el-input-number v-model="rulesForm.stop_loss_pct" :min="0" :max="1" :step="0.01" :precision="2" placeholder="不启用" style="width: 100%" />
                  </el-form-item>
                  <el-form-item label="个股止盈">
                    <el-input-number v-model="rulesForm.take_profit_pct" :min="0" :max="1" :step="0.01" :precision="2" placeholder="不启用" style="width: 100%" />
                  </el-form-item>

                  <el-divider content-position="left"><span class="divider-title">黑名单</span></el-divider>
                  <el-form-item label="禁止交易代码">
                    <el-select
                      v-model="rulesForm.blacklist"
                      multiple
                      filterable
                      allow-create
                      default-first-option
                      :reserve-keyword="false"
                      placeholder="输入代码后回车"
                      style="width: 100%"
                    >
                      <el-option v-for="s in symbolOptions" :key="s.symbol" :label="`${s.symbol} ${s.name || ''}`" :value="s.symbol" />
                    </el-select>
                  </el-form-item>
                </el-form>

                <el-button type="primary" :loading="savingRules" style="width: 100%" @click="saveRules">
                  保存规则
                </el-button>
              </el-card>
            </el-col>

            <el-col :lg="12" :md="24" :sm="24">
              <!-- 统计 -->
              <el-card shadow="never" class="section-card">
                <template #header>
                  <div class="card-title">
                    <span>近 {{ riskStats?.days || 30 }} 天风控统计</span>
                  </div>
                </template>
                <el-row :gutter="12" class="stat-row">
                  <el-col :span="8">
                    <div class="mini-stat">
                      <div class="mini-label">检查次数</div>
                      <div class="mini-value">{{ riskStats?.total_checks || 0 }}</div>
                    </div>
                  </el-col>
                  <el-col :span="8">
                    <div class="mini-stat">
                      <div class="mini-label">被拦截</div>
                      <div class="mini-value loss">{{ riskStats?.blocked_count || 0 }}</div>
                    </div>
                  </el-col>
                  <el-col :span="8">
                    <div class="mini-stat">
                      <div class="mini-label">通过率</div>
                      <div class="mini-value">{{ ((riskStats?.pass_rate || 1) * 100).toFixed(1) }}%</div>
                    </div>
                  </el-col>
                </el-row>
                <div v-for="item in (riskStats?.by_rule || []).slice(0, 6)" :key="item.rule" class="rule-hit">
                  <span class="rule-name">{{ ruleLabel(item.rule) }}</span>
                  <span class="rule-count">{{ item.count }}</span>
                </div>
                <div v-if="!(riskStats?.by_rule || []).length" class="empty-hint small">近期没有触发任何规则</div>
              </el-card>

              <!-- 审计记录 -->
              <el-card shadow="never" class="section-card">
                <template #header>
                  <div class="card-title">
                    <span>检查记录</span>
                    <el-radio-group v-model="checkFilter" size="small" @change="loadChecks">
                      <el-radio-button :label="''">全部</el-radio-button>
                      <el-radio-button :label="'blocked'">拦截</el-radio-button>
                      <el-radio-button :label="'passed'">通过</el-radio-button>
                    </el-radio-group>
                  </div>
                </template>
                <el-table :data="checks" size="small" max-height="320" empty-text="暂无记录">
                  <el-table-column prop="created_at" label="时间" width="170">
                    <template #default="{ row }">{{ (row.created_at || '').replace('T', ' ').slice(0, 19) }}</template>
                  </el-table-column>
                  <el-table-column label="类型" width="80">
                    <template #default="{ row }">
                      <el-tag size="small" type="info">{{ row.check_type === 'order' ? '下单' : '账户' }}</el-tag>
                    </template>
                  </el-table-column>
                  <el-table-column prop="symbol" label="代码" width="90" />
                  <el-table-column label="结果" width="80">
                    <template #default="{ row }">
                      <el-tag size="small" :type="row.passed ? 'success' : 'danger'">
                        {{ row.passed ? '通过' : '拦截' }}
                      </el-tag>
                    </template>
                  </el-table-column>
                  <el-table-column label="触发规则" min-width="200">
                    <template #default="{ row }">
                      <div v-for="(v, i) in (row.violations || []).slice(0, 2)" :key="i" class="violation">
                        {{ v.message }}
                      </div>
                      <span v-if="!(row.violations || []).length" class="muted">-</span>
                    </template>
                  </el-table-column>
                </el-table>
              </el-card>
            </el-col>
          </el-row>
        </el-tab-pane>
      </el-tabs>
    </div>
  </div>
</template>

<script setup lang="ts">
import { computed, onMounted, reactive, ref } from 'vue'
import { ElMessage } from 'element-plus'
import { CircleCheck, DataLine, Refresh } from '@element-plus/icons-vue'
import { use as echartsUse } from 'echarts/core'
import { LineChart, BarChart } from 'echarts/charts'
import { GridComponent, TooltipComponent, DataZoomComponent, LegendComponent } from 'echarts/components'
import { CanvasRenderer } from 'echarts/renderers'
import VChart from 'vue-echarts'
import type { EChartsOption } from 'echarts'

import { monitoringApi, riskApi, type AllocationReport, type EquityCurve, type MonitoringOverview, type PerformanceReport, type RiskCheckRecord, type RiskRules, type RiskStats } from '@/api/riskMonitoring'
import { ApiClient } from '@/api/request'

echartsUse([LineChart, BarChart, GridComponent, TooltipComponent, DataZoomComponent, LegendComponent, CanvasRenderer])

// ==================== 状态 ====================
const activeTab = ref('monitor')
const loading = ref(false)
const checking = ref(false)
const savingRules = ref(false)

const overview = ref<MonitoringOverview | null>(null)
const curve = ref<EquityCurve | null>(null)
const performance = ref<PerformanceReport | null>(null)
const allocation = ref<AllocationReport | null>(null)
const riskStats = ref<RiskStats | null>(null)
const checks = ref<RiskCheckRecord[]>([])
const checkFilter = ref('')
const symbolOptions = ref<{ symbol: string; name?: string }[]>([])

const rulesForm = reactive<RiskRules>({
  enabled: true,
  max_order_amount: 500000,
  max_position_pct: 0.3,
  max_positions: 10,
  max_daily_orders: 100,
  max_daily_amount: 5000000,
  daily_loss_limit: 0.05,
  max_drawdown_stop: 0.2,
  stop_loss_pct: undefined,
  take_profit_pct: undefined,
  blacklist: []
})

// ==================== 工具 ====================
const marketLabel = (m?: string) => ({ CN: 'A股', HK: '港股', US: '美股' }[m || 'CN'] || m || 'A股')
const formatMoney = (v: number) => v.toLocaleString('zh-CN', { minimumFractionDigits: 2, maximumFractionDigits: 2 })

const RULE_LABELS: Record<string, string> = {
  blacklist: '黑名单',
  max_order_amount: '单笔金额上限',
  max_position_pct: '单票仓位上限',
  max_positions: '持仓数上限',
  max_daily_orders: '单日成交次数',
  max_daily_amount: '单日成交金额',
  max_drawdown_stop: '组合回撤止损',
  daily_loss_limit: '单日亏损上限',
  stop_loss_pct: '个股止损',
  take_profit_pct: '个股止盈'
}
const ruleLabel = (rule: string) => RULE_LABELS[rule] || rule

// ==================== 计算属性 ====================
const overviewCards = computed(() => {
  const o = overview.value
  if (!o) {
    return [
      { label: '总资产', value: '-', sub: '', cls: '' },
      { label: '持仓市值', value: '-', sub: '', cls: '' },
      { label: '浮动盈亏', value: '-', sub: '', cls: '' },
      { label: '持仓数', value: '-', sub: '', cls: '' }
    ]
  }
  const equityTotal = Object.values(o.equity || {}).reduce((a, b) => a + b, 0)
  const mvTotal = Object.values(o.market_value || {}).reduce((a, b) => a + b, 0)

  return [
    { label: '总资产', value: formatMoney(equityTotal), sub: '现金 + 持仓市值', cls: '' },
    { label: '持仓市值', value: formatMoney(mvTotal), sub: `${o.position_count} 只持仓`, cls: '' },
    {
      label: '浮动盈亏',
      value: formatMoney(o.unrealized_pnl),
      sub: '按最新价估算',
      cls: o.unrealized_pnl >= 0 ? 'gain' : 'loss'
    },
    {
      label: '已实现盈亏',
      value: formatMoney(Object.values(o.realized_pnl || {}).reduce((a, b) => a + b, 0)),
      sub: '累计平仓收益',
      cls: ''
    }
  ]
})

const curvePoints = computed(() => curve.value?.points || [])

const curveOption = computed<EChartsOption>(() => {
  const points = curvePoints.value
  if (!points.length) return {}
  return {
    tooltip: { trigger: 'axis' },
    legend: { data: ['净值', '成交笔数'], right: 10 },
    grid: { left: 70, right: 50, top: 40, bottom: 50 },
    dataZoom: [{ type: 'inside' }, { type: 'slider', height: 18, bottom: 8 }],
    xAxis: { type: 'category', data: points.map(p => p.date), boundaryGap: false },
    yAxis: [
      { type: 'value', name: '净值', scale: true },
      { type: 'value', name: '成交', minInterval: 1 }
    ],
    series: [
      {
        name: '净值',
        type: 'line',
        data: points.map(p => p.equity),
        showSymbol: false,
        lineStyle: { width: 2, color: '#409eff' },
        areaStyle: { opacity: 0.12, color: '#409eff' }
      },
      {
        name: '成交笔数',
        type: 'bar',
        yAxisIndex: 1,
        data: points.map(p => p.trades),
        itemStyle: { color: 'rgba(245, 108, 108, 0.5)' },
        barMaxWidth: 12
      }
    ]
  }
})

// ==================== 数据加载 ====================
const loadMonitor = async () => {
  try {
    const [ov, cv, pf, al] = await Promise.all([
      monitoringApi.getOverview(),
      monitoringApi.getEquityCurve(),
      monitoringApi.getPerformance(90),
      monitoringApi.getAllocation()
    ])
    overview.value = ov.data
    curve.value = cv.data
    performance.value = pf.data
    allocation.value = al.data
  } catch (e) {
    console.error(e)
  }
}

const loadRisk = async () => {
  try {
    const [rules, stats] = await Promise.all([riskApi.getRules(), riskApi.getStats(30)])
    Object.assign(rulesForm, rules.data || {})
    riskStats.value = stats.data
  } catch (e) {
    console.error(e)
  }
  await loadChecks()
}

const loadChecks = async () => {
  try {
    const params: Record<string, any> = { limit: 50 }
    if (checkFilter.value === 'blocked') params.passed = false
    if (checkFilter.value === 'passed') params.passed = true
    const res = await riskApi.listChecks(params)
    checks.value = res.data?.items || []
  } catch (e) {
    console.error(e)
  }
}

const loadSymbols = async () => {
  try {
    const res = await ApiClient.get<any>('/api/markets/CN/stocks/search', { q: '0', limit: 50 })
    symbolOptions.value = (res.data?.stocks || []).map((s: any) => ({ symbol: s.code || s.symbol, name: s.name }))
  } catch (e) {
    console.warn('股票列表加载失败', e)
  }
}

const loadAll = async () => {
  loading.value = true
  try {
    await Promise.all([loadMonitor(), loadRisk()])
  } finally {
    loading.value = false
  }
}

const saveRules = async () => {
  savingRules.value = true
  try {
    await riskApi.updateRules({ ...rulesForm })
    ElMessage.success('风控规则已保存')
    await loadRisk()
  } catch (e) {
    console.error(e)
  } finally {
    savingRules.value = false
  }
}

const runAccountCheck = async () => {
  const equityTotal = Object.values(overview.value?.equity || {}).reduce((a, b) => a + b, 0)
  if (!equityTotal) {
    ElMessage.warning('账户数据为空，无法执行检查')
    return
  }
  checking.value = true
  try {
    // 用净值曲线中的历史峰值作为 peak_equity
    const peak = Math.max(equityTotal, ...curvePoints.value.map(p => p.equity), 0)
    const prev = curvePoints.value.length > 1
      ? curvePoints.value[curvePoints.value.length - 2].equity
      : undefined

    const res = await riskApi.checkAccount({ equity: equityTotal, peak_equity: peak || equityTotal, prev_equity: prev })
    const data = res.data
    if (!data) return

    if (data.passed && !data.violations.length) {
      ElMessage.success('账户风控检查通过')
    } else if (data.passed) {
      ElMessage.warning(`通过，但有 ${data.violations.length} 条提示`)
    } else {
      const first = data.violations[0]?.message || '触发风控规则'
      ElMessage.error(`风控拦截：${first}`)
    }
    await loadRisk()
  } catch (e) {
    console.error(e)
  } finally {
    checking.value = false
  }
}

onMounted(() => {
  loadAll()
  loadSymbols()
})
</script>

<style scoped lang="scss">
.risk-monitoring {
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
      max-width: 760px;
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

    .stat-label { font-size: 12px; color: var(--el-text-color-secondary); margin-bottom: 6px; }
    .stat-value {
      font-size: 20px;
      font-weight: 600;
      font-variant-numeric: tabular-nums;

      &.gain { color: #f56c6c; }
      &.loss { color: #67c23a; }
    }
    .stat-sub { margin-top: 4px; font-size: 11px; color: var(--el-text-color-placeholder); }
  }

  .chart-wrap { position: relative; min-height: 300px; }
  .chart { height: 300px; width: 100%; }

  .empty-hint {
    display: flex;
    align-items: center;
    justify-content: center;
    min-height: 120px;
    color: var(--el-text-color-placeholder);
    font-size: 13px;

    &.small { min-height: 40px; font-size: 12px; }
  }

  .allocation {
    margin-bottom: 12px;

    .alloc-row {
      display: flex;
      align-items: center;
      gap: 10px;
      margin-bottom: 10px;
      font-size: 13px;
    }

    .alloc-label { width: 48px; flex: none; }
    .alloc-bar {
      flex: 1;
      height: 8px;
      background: var(--el-fill-color);
      border-radius: 4px;
      overflow: hidden;
    }
    .alloc-fill {
      height: 100%;
      background: linear-gradient(90deg, #409eff, #79bbff);
      border-radius: 4px;
      transition: width 0.3s;
    }
    .alloc-pct {
      width: 52px;
      text-align: right;
      font-variant-numeric: tabular-nums;
      color: var(--el-text-color-secondary);
    }
  }

  .cash-block {
    padding-top: 12px;
    border-top: 1px dashed var(--el-border-color-lighter);
    font-size: 12px;

    .cash-item { margin-right: 12px; font-variant-numeric: tabular-nums; }
  }

  .muted { color: var(--el-text-color-placeholder); }
  .gain { color: #f56c6c; }
  .loss { color: #67c23a; }

  .mini-stat {
    text-align: center;
    padding: 10px 0;

    .mini-label { font-size: 12px; color: var(--el-text-color-secondary); margin-bottom: 4px; }
    .mini-value { font-size: 18px; font-weight: 600; font-variant-numeric: tabular-nums; }
  }

  .rule-hit {
    display: flex;
    justify-content: space-between;
    padding: 6px 0;
    font-size: 13px;
    border-bottom: 1px dashed var(--el-border-color-lighter);

    &:last-child { border-bottom: none; }
    .rule-count { font-weight: 600; color: var(--el-color-danger); }
  }

  .violation {
    font-size: 12px;
    color: var(--el-color-danger);
    line-height: 1.5;
  }

  .divider-title { font-size: 13px; color: var(--el-text-color-secondary); }
}
</style>
