<template>
  <div class="auxiliary-data">
    <!-- 页面头部 -->
    <div class="page-header">
      <div class="header-content">
        <div class="header-info">
          <h1 class="page-title">
            <el-icon class="title-icon"><Coin /></el-icon>
            辅助行情数据
          </h1>
          <p class="page-description">
            指数行情、概念板块、两融余额、北向资金、ETF、可转债与国债逆回购数据的同步与查询
          </p>
        </div>
        <div class="header-actions">
          <el-button :loading="loadingStatus" @click="loadStatus">
            <el-icon><Refresh /></el-icon>
            刷新状态
          </el-button>
        </div>
      </div>
    </div>

    <div class="page-content">
      <!-- 覆盖情况 -->
      <el-card shadow="never" class="section-card">
        <template #header><div class="card-title"><span>数据覆盖</span></div></template>
        <div v-loading="loadingStatus" class="dataset-grid">
          <div
            v-for="(info, key) in status"
            :key="key"
            class="dataset-item"
            :class="{ empty: !info.records }"
            @click="selectDataset(key)"
          >
            <div class="dataset-name">{{ info.label }}</div>
            <div class="dataset-count">{{ info.records.toLocaleString() }}</div>
            <div class="dataset-key">{{ key }}</div>
          </div>
          <div v-if="!Object.keys(status).length && !loadingStatus" class="empty-hint">
            暂无数据，请检查 Tushare 配置
          </div>
        </div>
      </el-card>

      <el-row :gutter="16">
        <!-- 同步 -->
        <el-col :lg="8" :md="24" :sm="24">
          <el-card shadow="never" class="section-card">
            <template #header><div class="card-title"><span>同步数据</span></div></template>
            <el-form label-position="top">
              <el-form-item label="数据集">
                <el-select v-model="syncDataset" placeholder="选择数据集" style="width: 100%">
                  <el-option
                    v-for="(info, key) in status"
                    :key="key"
                    :label="info.label"
                    :value="key"
                  />
                </el-select>
              </el-form-item>

              <el-form-item label="日期区间（部分数据集需要）">
                <el-date-picker
                  v-model="syncRange"
                  type="daterange"
                  value-format="YYYY-MM-DD"
                  start-placeholder="开始日期"
                  end-placeholder="结束日期"
                  style="width: 100%"
                />
              </el-form-item>

              <el-form-item v-if="syncDataset === 'margin_summary'">
                <el-checkbox v-model="syncDetail">同时同步标的明细</el-checkbox>
              </el-form-item>
              <el-form-item v-if="['etf_basics', 'convertible_basics'].includes(syncDataset)">
                <el-checkbox v-model="syncQuote">同时同步行情</el-checkbox>
              </el-form-item>

              <el-alert
                class="mb-12"
                type="info"
                :closable="false"
                show-icon
                title="默认优先使用 AKShare（免费，无需 Token）；失败时自动回退到 Tushare（需 Token 与接口权限）。"
              />

              <el-button type="primary" :loading="syncing" style="width: 100%" @click="syncData">
                开始同步
              </el-button>
            </el-form>
          </el-card>
        </el-col>

        <!-- 查询 -->
        <el-col :lg="16" :md="24" :sm="24">
          <el-card shadow="never" class="section-card">
            <template #header>
              <div class="card-title">
                <span>数据查询</span>
                <el-tag v-if="queryDataset" type="info" size="small">{{ datasetLabel(queryDataset) }}</el-tag>
              </div>
            </template>

            <el-form :inline="true" class="filter-form">
              <el-form-item label="代码">
                <el-input v-model="queryForm.symbol" clearable placeholder="股票/指数/概念代码" style="width: 190px" />
              </el-form-item>
              <el-form-item label="日期区间">
                <el-date-picker
                  v-model="queryForm.dateRange"
                  type="daterange"
                  value-format="YYYY-MM-DD"
                  start-placeholder="开始"
                  end-placeholder="结束"
                  style="width: 240px"
                />
              </el-form-item>
              <el-form-item>
                <el-button :loading="querying" @click="queryData">
                  <el-icon><Search /></el-icon>
                  查询
                </el-button>
              </el-form-item>
            </el-form>

            <el-table :data="records" size="small" max-height="420" empty-text="点击左侧数据集卡片或执行查询">
              <el-table-column
                v-for="col in columns"
                :key="col"
                :prop="col"
                :label="col"
                min-width="120"
                show-overflow-tooltip
              />
            </el-table>
            <div v-if="records.length" class="result-footer">
              共 {{ records.length }} 条记录
            </div>
          </el-card>
        </el-col>
      </el-row>
    </div>
  </div>
</template>

<script setup lang="ts">
import { computed, onMounted, reactive, ref } from 'vue'
import { ElMessage } from 'element-plus'
import { Coin, Refresh, Search } from '@element-plus/icons-vue'
import { ApiClient } from '@/api/request'

interface DatasetStatus {
  label: string
  records: number
  error?: string
  source_priority?: string[]
}

const BASE = '/api/quant-data/auxiliary'

const status = ref<Record<string, DatasetStatus>>({})
const loadingStatus = ref(false)

const syncDataset = ref('index_quotes')
const syncRange = ref<[string, string] | null>(null)
const syncDetail = ref(false)
const syncQuote = ref(true)
const syncing = ref(false)

const queryDataset = ref('')
const querying = ref(false)
const records = ref<Record<string, any>[]>([])

const queryForm = reactive({
  symbol: '',
  dateRange: null as [string, string] | null
})

const columns = computed(() => {
  const first = records.value[0]
  if (!first) return []
  // 隐藏内部字段，最多展示 12 列
  return Object.keys(first)
    .filter(k => !['updated_at', 'source'].includes(k))
    .slice(0, 12)
})

const datasetLabel = (key: string) => status.value[key]?.label || key

const loadStatus = async () => {
  loadingStatus.value = true
  try {
    const res = await ApiClient.get<Record<string, DatasetStatus>>(`${BASE}/status`)
    status.value = res.data || {}
  } catch (e) {
    console.error(e)
  } finally {
    loadingStatus.value = false
  }
}

const selectDataset = (key: string) => {
  queryDataset.value = key
  queryData()
}

const syncData = async () => {
  if (!syncDataset.value) {
    ElMessage.warning('请选择数据集')
    return
  }
  syncing.value = true
  try {
    const payload: Record<string, any> = {
      dataset: syncDataset.value,
      detail: syncDetail.value,
      quote: syncQuote.value
    }
    if (syncRange.value) {
      payload.start_date = syncRange.value[0]
      payload.end_date = syncRange.value[1]
    }
    const res = await ApiClient.post<any>(`${BASE}/sync`, payload)
    const data = res.data || {}
    const source = data.source ? `（数据源：${data.source}）` : ''
    ElMessage.success(`同步完成，更新 ${data.upserted ?? data.detail_upserted ?? 0} 条${source}`)
    await loadStatus()
  } catch (e) {
    console.error(e)
  } finally {
    syncing.value = false
  }
}

const queryData = async () => {
  if (!queryDataset.value) {
    ElMessage.warning('请先选择数据集')
    return
  }
  querying.value = true
  try {
    const params: Record<string, any> = { limit: 500 }
    if (queryForm.symbol) params.symbol = queryForm.symbol.trim()
    if (queryForm.dateRange) {
      params.start_date = queryForm.dateRange[0]
      params.end_date = queryForm.dateRange[1]
    }
    const res = await ApiClient.get<any>(`${BASE}/${queryDataset.value}`, params)
    records.value = res.data?.items || []
  } catch (e) {
    console.error(e)
    records.value = []
  } finally {
    querying.value = false
  }
}

onMounted(loadStatus)
</script>

<style scoped lang="scss">
.auxiliary-data {
  .mb-12 { margin-bottom: 12px; }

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
  }

  .page-content { padding: 20px 24px; }
  .section-card { margin-bottom: 16px; }

  .card-title {
    display: flex;
    align-items: center;
    justify-content: space-between;
    font-weight: 600;
  }

  .dataset-grid {
    display: grid;
    grid-template-columns: repeat(auto-fill, minmax(150px, 1fr));
    gap: 12px;
  }

  .dataset-item {
    padding: 14px;
    border: 1px solid var(--el-border-color-lighter);
    border-radius: 8px;
    cursor: pointer;
    transition: all 0.2s;
    text-align: center;

    &:hover {
      border-color: var(--el-color-primary);
      box-shadow: 0 2px 8px rgba(64, 158, 255, 0.15);
    }

    &.empty .dataset-count { color: var(--el-text-color-placeholder); }

    .dataset-name { font-size: 13px; margin-bottom: 8px; }
    .dataset-count { font-size: 20px; font-weight: 600; font-variant-numeric: tabular-nums; }
    .dataset-key { margin-top: 4px; font-size: 11px; color: var(--el-text-color-placeholder); }
  }

  .empty-hint {
    padding: 24px;
    text-align: center;
    color: var(--el-text-color-placeholder);
    font-size: 13px;
  }

  .filter-form { margin-bottom: 8px; }

  .result-footer {
    margin-top: 8px;
    text-align: right;
    font-size: 12px;
    color: var(--el-text-color-secondary);
  }
}
</style>
