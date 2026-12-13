<template>
  <div class="strategy-management">
    <!-- 页面头部 -->
    <div class="page-header">
      <div class="header-content">
        <div class="header-info">
          <h1 class="page-title">
            <el-icon class="title-icon"><SetUp /></el-icon>
            策略引擎
          </h1>
          <p class="page-description">
            管理量化策略的生命周期：创建、启停、回测与信号生成。实盘模式需接入券商柜台网关。
          </p>
        </div>
        <div class="header-actions">
          <el-button :loading="loading" @click="loadStrategies">
            <el-icon><Refresh /></el-icon>
            刷新
          </el-button>
          <el-button type="primary" @click="openCreate">
            <el-icon><Plus /></el-icon>
            新建策略
          </el-button>
        </div>
      </div>
    </div>

    <div class="page-content">
      <!-- 过滤 -->
      <el-card shadow="never" class="section-card">
        <el-form :inline="true" class="filter-form">
          <el-form-item label="名称">
            <el-input v-model="filters.keyword" clearable placeholder="策略名称" style="width: 180px" @keyup.enter="loadStrategies" />
          </el-form-item>
          <el-form-item label="模式">
            <el-select v-model="filters.mode" clearable placeholder="全部" style="width: 140px" @change="loadStrategies">
              <el-option label="回测" value="backtest" />
              <el-option label="模拟盘" value="paper" />
              <el-option label="实盘" value="live" />
            </el-select>
          </el-form-item>
          <el-form-item label="状态">
            <el-select v-model="filters.enabled" clearable placeholder="全部" style="width: 120px" @change="loadStrategies">
              <el-option label="已启用" :value="true" />
              <el-option label="已停用" :value="false" />
            </el-select>
          </el-form-item>
          <el-form-item>
            <el-button type="primary" @click="loadStrategies">
              <el-icon><Search /></el-icon>
              查询
            </el-button>
          </el-form-item>
        </el-form>
      </el-card>

      <!-- 列表 -->
      <el-card shadow="never" class="section-card">
        <template #header>
          <div class="card-title">
            <span>策略列表</span>
            <el-tag type="info" size="small">共 {{ total }} 个</el-tag>
          </div>
        </template>

        <el-table v-loading="loading" :data="strategies" size="small" empty-text="还没有策略，点击右上角新建">
          <el-table-column prop="name" label="名称" min-width="150" show-overflow-tooltip />
          <el-table-column label="类型" width="130">
            <template #default="{ row }">
              <el-tag size="small" type="info">{{ strategyTypeLabel(row.strategy_type) }}</el-tag>
            </template>
          </el-table-column>
          <el-table-column label="标的" min-width="150">
            <template #default="{ row }">
              <span class="symbols">{{ (row.symbols || []).slice(0, 3).join(', ') }}<span v-if="row.symbols.length > 3">…</span></span>
            </template>
          </el-table-column>
          <el-table-column label="模式" width="100">
            <template #default="{ row }">
              <el-tag size="small" :type="modeTagType(row.mode)">{{ modeLabel(row.mode) }}</el-tag>
            </template>
          </el-table-column>
          <el-table-column label="最近回测" min-width="180">
            <template #default="{ row }">
              <div v-if="row.last_run_metrics" class="metrics-inline">
                <span :class="(row.last_run_metrics.total_return || 0) >= 0 ? 'gain' : 'loss'">
                  {{ pct(row.last_run_metrics.total_return) }}
                </span>
                <span class="muted">回撤 {{ pct(row.last_run_metrics.max_drawdown) }}</span>
                <span class="muted">夏普 {{ num(row.last_run_metrics.sharpe_ratio) }}</span>
              </div>
              <span v-else class="muted">尚未回测</span>
            </template>
          </el-table-column>
          <el-table-column label="状态" width="90">
            <template #default="{ row }">
              <el-switch
                :model-value="row.enabled"
                size="small"
                @change="(val: string | number | boolean) => toggleStrategy(row, Boolean(val))"
              />
            </template>
          </el-table-column>
          <el-table-column label="操作" width="260" fixed="right">
            <template #default="{ row }">
              <el-button link type="primary" size="small" @click="openBacktest(row)">回测</el-button>
              <el-button link type="primary" size="small" @click="generateSignals(row)">信号</el-button>
              <el-button link type="primary" size="small" @click="openEdit(row)">编辑</el-button>
              <el-button link type="danger" size="small" @click="removeStrategy(row)">删除</el-button>
            </template>
          </el-table-column>
        </el-table>

        <el-pagination
          v-if="total > pageSize"
          v-model:current-page="page"
          :page-size="pageSize"
          :total="total"
          layout="total, prev, pager, next"
          class="pagination"
          @current-change="loadStrategies"
        />
      </el-card>
    </div>

    <!-- 新建 / 编辑弹窗 -->
    <el-dialog v-model="formVisible" :title="editing ? '编辑策略' : '新建策略'" width="620px">
      <el-form ref="formRef" :model="form" label-width="110px">
        <el-form-item label="策略名称" required>
          <el-input v-model="form.name" maxlength="64" placeholder="如：茅台均线策略" />
        </el-form-item>
        <el-form-item label="策略类型" required>
          <el-select v-model="form.strategy_type" style="width: 100%" @change="onTypeChange">
            <el-option v-for="s in strategyTypes" :key="s.name" :label="s.label" :value="s.name" />
          </el-select>
          <div v-if="currentType?.description" class="field-hint">{{ currentType.description }}</div>
        </el-form-item>
        <el-form-item label="标的代码" required>
          <el-select
            v-model="form.symbols"
            multiple
            filterable
            allow-create
            default-first-option
            :reserve-keyword="false"
            placeholder="输入或选择代码，如 000001"
            style="width: 100%"
          >
            <el-option v-for="s in symbolOptions" :key="s.symbol" :label="`${s.symbol} ${s.name || ''}`" :value="s.symbol" />
          </el-select>
        </el-form-item>

        <!-- 策略参数 -->
        <template v-if="currentType?.params.length">
          <el-form-item v-for="p in currentType.params" :key="p.name" :label="p.label">
            <el-input-number
              v-if="p.type === 'int' || p.type === 'float'"
              v-model="form.params[p.name]"
              :min="p.min"
              :max="p.max"
              :step="p.type === 'int' ? 1 : 0.01"
              :precision="p.type === 'int' ? 0 : 2"
              style="width: 100%"
            />
            <el-input v-else v-model="form.params[p.name]" />
          </el-form-item>
        </template>

        <el-row :gutter="12">
          <el-col :span="12">
            <el-form-item label="执行模式">
              <el-select v-model="form.mode" style="width: 100%">
                <el-option label="回测" value="backtest" />
                <el-option label="模拟盘" value="paper" />
                <el-option label="实盘（需网关）" value="live" />
              </el-select>
            </el-form-item>
          </el-col>
          <el-col :span="12">
            <el-form-item label="分配资金">
              <el-input-number v-model="form.capital" :min="10000" :step="100000" style="width: 100%" />
            </el-form-item>
          </el-col>
        </el-row>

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

        <el-row :gutter="12">
          <el-col :span="12">
            <el-form-item label="复权方式">
              <el-select v-model="form.adjust" style="width: 100%">
                <el-option label="后复权" value="hfq" />
                <el-option label="前复权" value="qfq" />
                <el-option label="不复权" value="none" />
              </el-select>
            </el-form-item>
          </el-col>
          <el-col :span="12">
            <el-form-item label="市场">
              <el-select v-model="form.market" style="width: 100%">
                <el-option label="A 股" value="CN" />
                <el-option label="港股" value="HK" />
                <el-option label="美股" value="US" />
              </el-select>
            </el-form-item>
          </el-col>
        </el-row>

        <el-divider content-position="left"><span class="divider-title">风控</span></el-divider>

        <el-row :gutter="12">
          <el-col :span="12">
            <el-form-item label="个股止损">
              <el-input-number v-model="form.risk.stop_loss_pct" :min="0" :max="1" :step="0.01" :precision="2" placeholder="不启用" style="width: 100%" />
            </el-form-item>
          </el-col>
          <el-col :span="12">
            <el-form-item label="个股止盈">
              <el-input-number v-model="form.risk.take_profit_pct" :min="0" :max="5" :step="0.01" :precision="2" placeholder="不启用" style="width: 100%" />
            </el-form-item>
          </el-col>
        </el-row>
        <el-row :gutter="12">
          <el-col :span="12">
            <el-form-item label="组合回撤止损">
              <el-input-number v-model="form.risk.max_drawdown_stop" :min="0" :max="1" :step="0.01" :precision="2" placeholder="不启用" style="width: 100%" />
            </el-form-item>
          </el-col>
          <el-col :span="12">
            <el-form-item label="单票仓位上限">
              <el-input-number v-model="form.risk.max_position_pct" :min="0" :max="1" :step="0.01" :precision="2" placeholder="不启用" style="width: 100%" />
            </el-form-item>
          </el-col>
        </el-row>

        <el-form-item label="备注">
          <el-input v-model="form.note" type="textarea" :rows="2" maxlength="200" show-word-limit />
        </el-form-item>
      </el-form>

      <template #footer>
        <el-button @click="formVisible = false">取消</el-button>
        <el-button type="primary" :loading="saving" @click="saveStrategy">
          {{ editing ? '保存' : '创建' }}
        </el-button>
      </template>
    </el-dialog>

    <!-- 回测弹窗 -->
    <el-dialog v-model="backtestVisible" title="策略回测" width="560px">
      <el-form label-width="100px">
        <el-form-item label="策略">
          <span class="dialog-strategy">{{ activeStrategy?.name }}</span>
        </el-form-item>
        <el-form-item label="回测区间">
          <el-date-picker
            v-model="backtestRange"
            type="daterange"
            value-format="YYYY-MM-DD"
            range-separator="至"
            start-placeholder="开始"
            end-placeholder="结束"
            style="width: 100%"
          />
        </el-form-item>
        <el-form-item label="初始资金">
          <el-input-number v-model="backtestCash" :min="10000" :step="100000" style="width: 100%" />
        </el-form-item>
        <el-form-item label="滑点(‱)">
          <el-input-number v-model="backtestSlippage" :min="0" :max="500" style="width: 100%" />
        </el-form-item>
      </el-form>

      <div v-if="backtestResult" class="backtest-result">
        <el-divider content-position="left">回测结果</el-divider>
        <div class="result-grid">
          <div v-for="item in backtestSummary" :key="item.label" class="result-item">
            <div class="result-label">{{ item.label }}</div>
            <div class="result-value" :class="item.cls">{{ item.value }}</div>
          </div>
        </div>
        <div v-if="backtestResult.warnings?.length" class="warning-list">
          <div v-for="(w, i) in backtestResult.warnings.slice(0, 5)" :key="i" class="warning-item">• {{ w }}</div>
        </div>
      </div>

      <template #footer>
        <el-button @click="backtestVisible = false">关闭</el-button>
        <el-button type="primary" :loading="backtesting" @click="runBacktest">运行回测</el-button>
      </template>
    </el-dialog>

    <!-- 信号弹窗 -->
    <el-dialog v-model="signalsVisible" title="当日信号" width="520px">
      <div v-if="signalsResult">
        <div class="signals-meta">数据截至：{{ signalsResult.as_of }}</div>
        <el-table :data="signalsResult.signals" size="small" empty-text="今日无信号">
          <el-table-column prop="symbol" label="代码" width="100" />
          <el-table-column label="方向" width="90">
            <template #default="{ row }">
              <el-tag :type="row.action === 'buy' ? 'danger' : 'success'" size="small">
                {{ row.action === 'buy' ? '买入' : '卖出' }}
              </el-tag>
            </template>
          </el-table-column>
          <el-table-column prop="price" label="参考价" width="100" align="right" />
          <el-table-column prop="reason" label="原因" min-width="160" show-overflow-tooltip />
        </el-table>
        <div v-if="signalsResult.warnings?.length" class="warning-list">
          <div v-for="(w, i) in signalsResult.warnings.slice(0, 5)" :key="i" class="warning-item">• {{ w }}</div>
        </div>
      </div>
      <template #footer>
        <el-button @click="signalsVisible = false">关闭</el-button>
      </template>
    </el-dialog>
  </div>
</template>

<script setup lang="ts">
import { computed, onMounted, reactive, ref } from 'vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import { Plus, Refresh, Search, SetUp } from '@element-plus/icons-vue'
import strategyApi, { type Strategy, type StrategySignal } from '@/api/strategies'
import backtestApi, { type StrategyInfo } from '@/api/backtest'
import { ApiClient } from '@/api/request'

// ==================== 列表 ====================
const strategies = ref<Strategy[]>([])
const total = ref(0)
const page = ref(1)
const pageSize = 10
const loading = ref(false)
const filters = reactive<{ keyword: string; mode?: string; enabled?: boolean }>({
  keyword: '',
  mode: undefined,
  enabled: undefined
})

const strategyTypes = ref<StrategyInfo[]>([])
const symbolOptions = ref<{ symbol: string; name?: string }[]>([])

const strategyTypeLabel = (type: string) =>
  strategyTypes.value.find(t => t.name === type)?.label || type
const modeLabel = (mode: string) => ({ backtest: '回测', paper: '模拟盘', live: '实盘' }[mode] || mode)
const modeTagType = (mode: string) => ({ backtest: 'info', paper: 'warning', live: 'danger' }[mode] as any) || 'info'

const pct = (v?: number) => (v === undefined || v === null ? '-' : `${(v * 100).toFixed(2)}%`)
const num = (v?: number) => (v === undefined || v === null ? '-' : v.toFixed(2))

const loadStrategies = async () => {
  loading.value = true
  try {
    const res = await strategyApi.list({
      keyword: filters.keyword || undefined,
      mode: filters.mode,
      enabled: filters.enabled,
      limit: pageSize,
      offset: (page.value - 1) * pageSize
    })
    strategies.value = res.data?.items || []
    total.value = res.data?.total || 0
  } catch (e) {
    console.error(e)
  } finally {
    loading.value = false
  }
}

const loadTypes = async () => {
  try {
    const res = await backtestApi.getStrategies()
    strategyTypes.value = res.data?.items || []
  } catch (e) {
    console.error(e)
  }
}

const loadSymbols = async () => {
  try {
    const res = await ApiClient.get<any>('/api/markets/CN/stocks/search', { q: '0', limit: 50 })
    symbolOptions.value = (res.data?.stocks || []).map((s: any) => ({ symbol: s.code || s.symbol, name: s.name }))
  } catch (e) {
    console.warn('股票列表加载失败，可直接输入代码', e)
  }
}

const toggleStrategy = async (row: Strategy, enabled: boolean) => {
  try {
    const res = await strategyApi.toggle(row.strategy_id, enabled)
    row.enabled = res.data?.enabled ?? enabled
    ElMessage.success(enabled ? '策略已启用' : '策略已停用')
  } catch (e) {
    console.error(e)
  }
}

const removeStrategy = async (row: Strategy) => {
  try {
    await ElMessageBox.confirm(`确认删除策略「${row.name}」？相关运行记录也会删除。`, '删除确认', {
      type: 'warning'
    })
    await strategyApi.remove(row.strategy_id)
    ElMessage.success('已删除')
    loadStrategies()
  } catch (e) {
    // 取消
  }
}

// ==================== 表单 ====================
const formVisible = ref(false)
const editing = ref<Strategy | null>(null)
const saving = ref(false)

const emptyForm = () => ({
  name: '',
  strategy_type: 'ma_cross',
  symbols: [] as string[],
  params: {} as Record<string, any>,
  risk: {
    stop_loss_pct: undefined as number | undefined,
    take_profit_pct: undefined as number | undefined,
    max_drawdown_stop: undefined as number | undefined,
    max_position_pct: undefined as number | undefined
  },
  mode: 'backtest',
  market: 'CN',
  adjust: 'hfq',
  capital: 1_000_000,
  position_pct: 0.2,
  max_positions: 5,
  note: ''
})

const form = reactive(emptyForm())

const currentType = computed(() => strategyTypes.value.find(t => t.name === form.strategy_type))

const onTypeChange = () => {
  const params: Record<string, any> = {}
  currentType.value?.params.forEach(p => {
    params[p.name] = p.default
  })
  form.params = params
}

const openCreate = () => {
  editing.value = null
  Object.assign(form, emptyForm())
  onTypeChange()
  formVisible.value = true
}

const openEdit = (row: Strategy) => {
  editing.value = row
  Object.assign(form, {
    name: row.name,
    strategy_type: row.strategy_type,
    symbols: [...row.symbols],
    params: { ...row.params },
    risk: {
      stop_loss_pct: row.risk?.stop_loss_pct ?? undefined,
      take_profit_pct: row.risk?.take_profit_pct ?? undefined,
      max_drawdown_stop: row.risk?.max_drawdown_stop ?? undefined,
      max_position_pct: row.risk?.max_position_pct ?? undefined
    },
    mode: row.mode,
    market: row.market,
    adjust: row.adjust,
    capital: row.capital,
    position_pct: row.position_pct,
    max_positions: row.max_positions,
    note: row.note
  })
  formVisible.value = true
}

const saveStrategy = async () => {
  if (!form.name.trim()) {
    ElMessage.warning('请填写策略名称')
    return
  }
  if (!form.symbols.length) {
    ElMessage.warning('请至少选择一个标的')
    return
  }

  saving.value = true
  try {
    const payload = {
      name: form.name.trim(),
      strategy_type: form.strategy_type,
      symbols: form.symbols,
      params: form.params,
      risk: form.risk,
      mode: form.mode as any,
      market: form.market,
      adjust: form.adjust,
      capital: form.capital,
      position_pct: form.position_pct,
      max_positions: form.max_positions,
      note: form.note
    }
    if (editing.value) {
      await strategyApi.update(editing.value.strategy_id, payload)
      ElMessage.success('已保存')
    } else {
      await strategyApi.create(payload)
      ElMessage.success('已创建')
    }
    formVisible.value = false
    loadStrategies()
  } catch (e) {
    console.error(e)
  } finally {
    saving.value = false
  }
}

// ==================== 回测 ====================
const backtestVisible = ref(false)
const backtesting = ref(false)
const activeStrategy = ref<Strategy | null>(null)
const backtestResult = ref<any>(null)
const backtestCash = ref(1_000_000)
const backtestSlippage = ref(0)
const backtestRange = ref<[string, string] | null>(null)

const openBacktest = (row: Strategy) => {
  activeStrategy.value = row
  backtestResult.value = null
  backtestCash.value = row.capital || 1_000_000
  const today = new Date()
  const yearAgo = new Date(today.getTime() - 365 * 24 * 3600 * 1000)
  backtestRange.value = [yearAgo.toISOString().slice(0, 10), today.toISOString().slice(0, 10)]
  backtestVisible.value = true
}

const backtestSummary = computed(() => {
  const m = backtestResult.value?.metrics
  if (!m) return []
  return [
    { label: '总收益', value: pct(m.total_return), cls: (m.total_return || 0) >= 0 ? 'gain' : 'loss' },
    { label: '年化', value: pct(m.annualized_return), cls: (m.annualized_return || 0) >= 0 ? 'gain' : 'loss' },
    { label: '最大回撤', value: pct(m.max_drawdown), cls: 'loss' },
    { label: '夏普', value: num(m.sharpe_ratio), cls: '' },
    { label: '胜率', value: pct(m.win_rate), cls: '' },
    { label: '成交笔数', value: String(m.trade_count ?? 0), cls: '' }
  ]
})

const runBacktest = async () => {
  if (!activeStrategy.value || !backtestRange.value) {
    ElMessage.warning('请选择回测区间')
    return
  }
  backtesting.value = true
  try {
    const res = await strategyApi.runBacktest(activeStrategy.value.strategy_id, {
      start_date: backtestRange.value[0],
      end_date: backtestRange.value[1],
      initial_cash: backtestCash.value,
      slippage_bps: backtestSlippage.value
    })
    backtestResult.value = res.data
    ElMessage.success('回测完成')
    loadStrategies()
  } catch (e) {
    console.error(e)
  } finally {
    backtesting.value = false
  }
}

// ==================== 信号 ====================
const signalsVisible = ref(false)
const signalsResult = ref<{ as_of: string; signals: StrategySignal[]; warnings: string[] } | null>(null)

const generateSignals = async (row: Strategy) => {
  signalsResult.value = null
  signalsVisible.value = true
  try {
    const res = await strategyApi.generateSignals(row.strategy_id)
    signalsResult.value = res.data
  } catch (e) {
    console.error(e)
  }
}

onMounted(() => {
  loadStrategies()
  loadTypes()
  loadSymbols()
})
</script>

<style scoped lang="scss">
.strategy-management {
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
  }

  .filter-form { margin-bottom: -18px; }

  .symbols { font-family: monospace; font-size: 12px; }

  .metrics-inline {
    display: flex;
    gap: 10px;
    font-size: 12px;
    font-variant-numeric: tabular-nums;
  }

  .muted { color: var(--el-text-color-placeholder); }
  .gain { color: #f56c6c; }
  .loss { color: #67c23a; }

  .pagination { margin-top: 12px; justify-content: flex-end; }

  .field-hint {
    width: 100%;
    margin-top: 4px;
    font-size: 12px;
    color: var(--el-text-color-secondary);
  }

  .divider-title { font-size: 13px; color: var(--el-text-color-secondary); }

  .dialog-strategy { font-weight: 600; }

  .backtest-result {
    .result-grid {
      display: grid;
      grid-template-columns: repeat(3, 1fr);
      gap: 12px;
    }

    .result-item {
      text-align: center;
      padding: 10px;
      background: var(--el-fill-color-lighter);
      border-radius: 6px;
    }

    .result-label { font-size: 12px; color: var(--el-text-color-secondary); margin-bottom: 4px; }
    .result-value { font-size: 16px; font-weight: 600; font-variant-numeric: tabular-nums; }
  }

  .warning-list {
    margin-top: 12px;
    font-size: 12px;
    color: var(--el-color-warning);
    line-height: 1.7;
  }

  .signals-meta {
    margin-bottom: 10px;
    font-size: 12px;
    color: var(--el-text-color-secondary);
  }
}
</style>
