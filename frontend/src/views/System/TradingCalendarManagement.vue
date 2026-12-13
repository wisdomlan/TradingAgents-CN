<template>
  <div class="trading-calendar">
    <!-- 页面头部 -->
    <div class="page-header">
      <div class="header-content">
        <div class="header-info">
          <h1 class="page-title">
            <el-icon class="title-icon"><Calendar /></el-icon>
            交易日历管理
          </h1>
          <p class="page-description">
            管理 A 股交易日历（含节假日与调休），供回测、定时任务与数据缺口检查使用。日历缺失时会退化为“按工作日判断”。
          </p>
        </div>
        <div class="header-actions">
          <el-button :loading="loadingStatus" @click="loadStatus">
            <el-icon><Refresh /></el-icon>
            刷新状态
          </el-button>
          <el-button type="primary" :loading="syncing" @click="syncCalendar">
            <el-icon><Download /></el-icon>
            同步日历
          </el-button>
        </div>
      </div>
    </div>

    <div class="page-content">
      <!-- 覆盖情况 -->
      <el-row :gutter="16" class="stat-row">
        <el-col :md="6" :sm="12" :xs="24">
          <el-card shadow="never" class="stat-card">
            <div class="stat-label">日历总天数</div>
            <div class="stat-value">{{ status?.total_days ?? 0 }}</div>
          </el-card>
        </el-col>
        <el-col :md="6" :sm="12" :xs="24">
          <el-card shadow="never" class="stat-card">
            <div class="stat-label">交易日数</div>
            <div class="stat-value open">{{ status?.open_days ?? 0 }}</div>
          </el-card>
        </el-col>
        <el-col :md="6" :sm="12" :xs="24">
          <el-card shadow="never" class="stat-card">
            <div class="stat-label">最早日期</div>
            <div class="stat-value date">{{ status?.first_date || '-' }}</div>
          </el-card>
        </el-col>
        <el-col :md="6" :sm="12" :xs="24">
          <el-card shadow="never" class="stat-card">
            <div class="stat-label">最晚日期</div>
            <div class="stat-value date">{{ status?.last_date || '-' }}</div>
          </el-card>
        </el-col>
      </el-row>

      <el-alert
        v-if="status && !status.has_data"
        class="mb-16"
        type="warning"
        show-icon
        :closable="false"
        title="当前数据库中没有交易日历数据"
        description="在未同步日历的情况下，系统会按“周一至周五”粗略判断交易日，法定节假日会被误判。请点击右上角“同步日历”。"
      />

      <el-row :gutter="16">
        <!-- 月历视图 -->
        <el-col :lg="16" :md="24" :sm="24">
          <el-card shadow="never" class="section-card">
            <template #header>
              <div class="card-title">
                <span>交易日可视化</span>
                <div class="card-title-actions">
                  <el-button-group size="small">
                    <el-button @click="shiftMonth(-1)"><el-icon><ArrowLeft /></el-icon></el-button>
                    <el-button @click="shiftMonth(1)"><el-icon><ArrowRight /></el-icon></el-button>
                  </el-button-group>
                  <el-date-picker
                    v-model="currentMonth"
                    type="month"
                    value-format="YYYY-MM"
                    :clearable="false"
                    size="small"
                    @change="loadMonth"
                  />
                </div>
              </div>
            </template>

            <div v-loading="loadingMonth">
              <div class="month-summary">
                <span>{{ currentMonth }} 共 <b>{{ monthTradingDays.length }}</b> 个交易日</span>
                <div class="legend-inline">
                  <span class="legend-dot open"></span>交易日
                  <span class="legend-dot closed"></span>休市
                </div>
              </div>

              <div class="calendar-grid">
                <div v-for="w in weekdays" :key="w" class="calendar-weekday">{{ w }}</div>
                <div
                  v-for="(cell, idx) in monthCells"
                  :key="idx"
                  class="calendar-cell"
                  :class="{
                    empty: !cell.day,
                    open: cell.isOpen,
                    closed: cell.day && !cell.isOpen,
                    today: cell.isToday
                  }"
                >
                  <template v-if="cell.day">
                    <span class="day-number">{{ cell.day }}</span>
                    <span v-if="cell.isOpen" class="day-badge">开市</span>
                    <span v-else class="day-badge closed">休市</span>
                  </template>
                </div>
              </div>

              <div v-if="!loadingMonth && !monthRecords.length" class="empty-hint">
                该月份暂无日历数据，请先同步交易日历。
              </div>
            </div>
          </el-card>
        </el-col>

        <!-- 交易日工具 -->
        <el-col :lg="8" :md="24" :sm="24">
          <el-card shadow="never" class="section-card">
            <template #header><div class="card-title"><span>交易日判断</span></div></template>
            <el-form label-position="top">
              <el-form-item label="选择日期">
                <el-date-picker
                  v-model="checkDate"
                  type="date"
                  value-format="YYYY-MM-DD"
                  placeholder="选择日期"
                  style="width: 100%"
                  @change="checkTradingDay"
                />
              </el-form-item>
            </el-form>
            <div v-if="dayCheck" class="result-box">
              <el-tag :type="dayCheck.is_trading_day ? 'success' : 'info'" size="large">
                {{ dayCheck.date }} 是{{ dayCheck.is_trading_day ? '' : '非' }}交易日
              </el-tag>
              <div v-if="!dayCheck.is_trading_day && dayCheck.next_trading_day" class="result-hint">
                下一个交易日：<b>{{ dayCheck.next_trading_day }}</b>
              </div>
            </div>
          </el-card>

          <el-card shadow="never" class="section-card">
            <template #header><div class="card-title"><span>交易日偏移计算</span></div></template>
            <el-form label-position="top">
              <el-form-item label="基准日期">
                <el-date-picker
                  v-model="offsetDate"
                  type="date"
                  value-format="YYYY-MM-DD"
                  placeholder="选择基准日期"
                  style="width: 100%"
                />
              </el-form-item>
              <el-form-item label="偏移交易日数（正数向后，负数向前）">
                <el-input-number v-model="offsetN" :min="-250" :max="250" style="width: 100%" />
              </el-form-item>
              <el-button type="primary" :loading="offsetting" style="width: 100%" @click="calcOffset">
                计算目标交易日
              </el-button>
            </el-form>
            <div v-if="offsetResult" class="result-box">
              <div class="result-hint">从 {{ offsetResult.date }} 偏移 {{ offsetResult.n }} 个交易日后：</div>
              <el-tag type="success" size="large">{{ offsetResult.target_date }}</el-tag>
            </div>
          </el-card>
        </el-col>
      </el-row>

      <!-- 日历明细 -->
      <el-card shadow="never" class="section-card">
        <template #header>
          <div class="card-title">
            <span>日历明细</span>
            <div class="card-title-actions">
              <el-switch v-model="onlyOpen" active-text="仅开市日" size="small" @change="queryRecords" />
              <el-button size="small" :loading="loadingRecords" @click="queryRecords">
                <el-icon><Refresh /></el-icon>
                刷新
              </el-button>
            </div>
          </div>
        </template>

        <el-form :inline="true" class="filter-form">
          <el-form-item label="日期区间">
            <el-date-picker
              v-model="recordRange"
              type="daterange"
              value-format="YYYY-MM-DD"
              start-placeholder="开始日期"
              end-placeholder="结束日期"
              unlink-panels
            />
          </el-form-item>
          <el-form-item>
            <el-button type="primary" @click="queryRecords">查询</el-button>
          </el-form-item>
        </el-form>

        <el-table v-loading="loadingRecords" :data="records" size="small" stripe max-height="420">
          <el-table-column prop="cal_date" label="日期" width="140" />
          <el-table-column label="状态" width="110">
            <template #default="{ row }">
              <el-tag :type="row.is_open ? 'success' : 'info'" size="small">
                {{ row.is_open ? '开市' : '休市' }}
              </el-tag>
            </template>
          </el-table-column>
          <el-table-column prop="pretrade_date" label="上一交易日" width="140" />
          <el-table-column prop="exchange" label="交易所" width="110" />
          <el-table-column prop="source" label="数据源" width="120" />
          <template #empty>
            <div class="empty-hint">暂无日历记录</div>
          </template>
        </el-table>
        <div class="table-footer">共 {{ recordCount }} 条记录</div>
      </el-card>
    </div>
  </div>
</template>

<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import { ElMessage } from 'element-plus'
import { ArrowLeft, ArrowRight, Calendar, Download, Refresh } from '@element-plus/icons-vue'
import {
  quantDataApi,
  type CalendarDay,
  type CalendarStatus,
  type TradingDayCheck
} from '@/api/quantData'

const WEEKDAY_LABELS = ['一', '二', '三', '四', '五', '六', '日']
const weekdays = WEEKDAY_LABELS.map((w) => `周${w}`)

function todayString(): string {
  const d = new Date()
  const m = String(d.getMonth() + 1).padStart(2, '0')
  const day = String(d.getDate()).padStart(2, '0')
  return `${d.getFullYear()}-${m}-${day}`
}

function monthBounds(month: string): { start: string; end: string } {
  const [y, m] = month.split('-').map(Number)
  const last = new Date(y, m, 0).getDate()
  return { start: `${month}-01`, end: `${month}-${String(last).padStart(2, '0')}` }
}

// ---------------- 状态 ----------------
const status = ref<CalendarStatus | null>(null)
const loadingStatus = ref(false)
const syncing = ref(false)

async function loadStatus() {
  loadingStatus.value = true
  try {
    const res = await quantDataApi.getCalendarStatus()
    status.value = ((res as any)?.data || null) as CalendarStatus | null
  } catch (e: any) {
    ElMessage.error(e?.message || '获取日历状态失败')
  } finally {
    loadingStatus.value = false
  }
}

async function syncCalendar() {
  syncing.value = true
  try {
    const res = await quantDataApi.syncCalendar({ source: 'auto' })
    const data: any = (res as any)?.data || {}
    if (data.success === false) {
      ElMessage.error(data.message || '同步失败')
      return
    }
    ElMessage.success(`同步完成，共写入 ${data.saved ?? 0} 条日历记录（数据源：${data.source || '-'}）`)
    await Promise.all([loadStatus(), loadMonth(), queryRecords()])
  } catch (e: any) {
    ElMessage.error(e?.message || '同步交易日历失败')
  } finally {
    syncing.value = false
  }
}

// ---------------- 月历视图 ----------------
const currentMonth = ref(todayString().slice(0, 7))
const monthRecords = ref<CalendarDay[]>([])
const loadingMonth = ref(false)

const monthOpenMap = computed(() => {
  const map: Record<string, boolean> = {}
  for (const r of monthRecords.value) map[r.cal_date] = !!r.is_open
  return map
})

const monthTradingDays = computed(() => monthRecords.value.filter((r) => r.is_open).map((r) => r.cal_date))

const monthCells = computed(() => {
  const [y, m] = currentMonth.value.split('-').map(Number)
  const firstWeekday = new Date(y, m - 1, 1).getDay() // 0=周日
  // 转为周一为起点的偏移
  const leading = (firstWeekday + 6) % 7
  const daysInMonth = new Date(y, m, 0).getDate()
  const today = todayString()

  const cells: { day: number | null; isOpen: boolean; isToday: boolean }[] = []
  for (let i = 0; i < leading; i++) cells.push({ day: null, isOpen: false, isToday: false })
  for (let d = 1; d <= daysInMonth; d++) {
    const dateStr = `${currentMonth.value}-${String(d).padStart(2, '0')}`
    cells.push({ day: d, isOpen: !!monthOpenMap.value[dateStr], isToday: dateStr === today })
  }
  return cells
})

async function loadMonth() {
  loadingMonth.value = true
  try {
    const { start, end } = monthBounds(currentMonth.value)
    const res = await quantDataApi.getCalendar({ start_date: start, end_date: end, limit: 1000 })
    const data: any = (res as any)?.data || {}
    monthRecords.value = Array.isArray(data.records) ? data.records : []
  } catch (e: any) {
    monthRecords.value = []
    ElMessage.error(e?.message || '加载月度日历失败')
  } finally {
    loadingMonth.value = false
  }
}

function shiftMonth(delta: number) {
  const [y, m] = currentMonth.value.split('-').map(Number)
  const d = new Date(y, m - 1 + delta, 1)
  currentMonth.value = `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, '0')}`
  loadMonth()
}

// ---------------- 交易日判断 ----------------
const checkDate = ref(todayString())
const dayCheck = ref<TradingDayCheck | null>(null)

async function checkTradingDay() {
  if (!checkDate.value) return
  try {
    const res = await quantDataApi.isTradingDay(checkDate.value)
    dayCheck.value = ((res as any)?.data || null) as TradingDayCheck | null
  } catch (e: any) {
    ElMessage.error(e?.message || '判断交易日失败')
  }
}

// ---------------- 交易日偏移 ----------------
const offsetDate = ref(todayString())
const offsetN = ref(1)
const offsetting = ref(false)
const offsetResult = ref<{ date: string; n: number; target_date: string } | null>(null)

async function calcOffset() {
  if (!offsetDate.value) {
    ElMessage.warning('请先选择基准日期')
    return
  }
  offsetting.value = true
  try {
    const res = await quantDataApi.offsetTradingDay(offsetDate.value, offsetN.value)
    offsetResult.value = ((res as any)?.data || null) as typeof offsetResult.value
  } catch (e: any) {
    offsetResult.value = null
    ElMessage.error(e?.message || '交易日偏移计算失败')
  } finally {
    offsetting.value = false
  }
}

// ---------------- 明细列表 ----------------
const records = ref<CalendarDay[]>([])
const recordCount = ref(0)
const recordRange = ref<string[]>([])
const onlyOpen = ref(false)
const loadingRecords = ref(false)

async function queryRecords() {
  loadingRecords.value = true
  try {
    const params: any = { limit: 500 }
    if (recordRange.value?.length === 2) {
      params.start_date = recordRange.value[0]
      params.end_date = recordRange.value[1]
    }
    if (onlyOpen.value) params.only_open = true

    const res = await quantDataApi.getCalendar(params)
    const data: any = (res as any)?.data || {}
    records.value = Array.isArray(data.records) ? data.records : []
    recordCount.value = Number(data.count || records.value.length)
  } catch (e: any) {
    ElMessage.error(e?.message || '查询日历明细失败')
  } finally {
    loadingRecords.value = false
  }
}

onMounted(async () => {
  await Promise.all([loadStatus(), loadMonth(), queryRecords(), checkTradingDay()])
})
</script>

<style scoped>
.trading-calendar {
  padding: 20px;
}

.header-content {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 16px;
  flex-wrap: wrap;
  margin-bottom: 20px;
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
  line-height: 1.1;
}

.stat-value.open {
  color: var(--el-color-success);
}

.stat-value.date {
  font-size: 18px;
  font-family: ui-monospace, SFMono-Regular, Menlo, monospace;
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
  flex-wrap: wrap;
}

.card-title-actions {
  display: flex;
  align-items: center;
  gap: 8px;
}

.month-summary {
  display: flex;
  align-items: center;
  justify-content: space-between;
  margin-bottom: 12px;
  font-size: 13px;
  color: var(--el-text-color-regular);
}

.legend-inline {
  display: flex;
  align-items: center;
  gap: 6px;
  font-size: 12px;
  color: var(--el-text-color-secondary);
}

.legend-dot {
  display: inline-block;
  width: 10px;
  height: 10px;
  border-radius: 3px;
}

.legend-dot.open {
  background: var(--el-color-success);
}

.legend-dot.closed {
  background: var(--el-fill-color-darker);
}

.calendar-grid {
  display: grid;
  grid-template-columns: repeat(7, 1fr);
  gap: 6px;
}

.calendar-weekday {
  text-align: center;
  font-size: 12px;
  color: var(--el-text-color-secondary);
  padding: 4px 0;
}

.calendar-cell {
  position: relative;
  min-height: 56px;
  border-radius: 8px;
  padding: 6px;
  display: flex;
  flex-direction: column;
  justify-content: space-between;
  border: 1px solid var(--el-border-color-lighter);
  background: var(--el-fill-color-blank);
  transition: all 0.2s;
}

.calendar-cell.empty {
  border: none;
  background: transparent;
}

.calendar-cell.open {
  background: var(--el-color-success-light-9);
  border-color: var(--el-color-success-light-5);
}

.calendar-cell.closed {
  background: var(--el-fill-color-light);
  color: var(--el-text-color-secondary);
}

.calendar-cell.today {
  outline: 2px solid var(--el-color-primary);
  outline-offset: -2px;
}

.day-number {
  font-size: 14px;
  font-weight: 600;
}

.day-badge {
  font-size: 11px;
  color: var(--el-color-success);
}

.day-badge.closed {
  color: var(--el-text-color-placeholder);
}

.result-box {
  display: flex;
  flex-direction: column;
  gap: 8px;
  margin-top: 8px;
}

.result-hint {
  font-size: 13px;
  color: var(--el-text-color-regular);
}

.filter-form {
  margin-bottom: 8px;
}

.table-footer {
  margin-top: 10px;
  text-align: right;
  font-size: 12px;
  color: var(--el-text-color-secondary);
}

.empty-hint {
  padding: 16px 0;
  text-align: center;
  font-size: 13px;
  color: var(--el-text-color-secondary);
}

.mb-16 {
  margin-bottom: 16px;
}

@media (max-width: 768px) {
  .trading-calendar {
    padding: 12px;
  }

  .header-actions {
    width: 100%;
  }

  .header-actions .el-button {
    flex: 1;
  }

  .calendar-cell {
    min-height: 46px;
    padding: 4px;
  }
}
</style>
