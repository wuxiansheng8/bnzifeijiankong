<script setup lang="ts">
import { ref, reactive, computed, watch, nextTick, onMounted, onUnmounted } from 'vue'
import { NDrawer, NDrawerContent, NButton, NSpin } from 'naive-ui'
// 按需引入 echarts：全量 `import * as echarts from 'echarts'` 会把整个 echarts
// （含所有图表类型/坐标系/渲染器）打进构建，Node 构建时堆内存撑到 250MB 上限而 OOM。
// 折线图只需要 LineChart + GridComponent + TooltipComponent + CanvasRenderer。
import * as echarts from 'echarts/core'
import { LineChart } from 'echarts/charts'
import { GridComponent, TooltipComponent, AxisPointerComponent } from 'echarts/components'
import { CanvasRenderer } from 'echarts/renderers'
import type { EChartsType, EChartsCoreOption } from 'echarts/core'
import GlassCard from '@/components/GlassCard.vue'
import Countdown from '@/components/Countdown.vue'
import { useMarketStore } from '@/stores/market'
import { useThemeStore } from '@/stores/theme'
import { api, type RateItem, type TriggeredItem, type FundingHistoryPoint } from '@/api/http'

echarts.use([LineChart, GridComponent, TooltipComponent, AxisPointerComponent, CanvasRenderer])

const marketStore = useMarketStore()
const themeStore = useThemeStore()

type TabKey = 'all' | '1' | '4' | '8'
type RateSortOrder = 'asc' | 'desc'
const activeTab = ref<TabKey>('all')
const searchQuery = ref<string>('')
const rateSortOrder = ref<RateSortOrder>('asc')
const DEFAULT_VISIBLE_ROWS = 50
const showAll = reactive<Record<TabKey, boolean>>({ all: false, '1': false, '4': false, '8': false })

const clearingTriggered = ref<boolean>(false)

async function handleClearTriggered(): Promise<void> {
  if (clearingTriggered.value || marketStore.triggered.length === 0) return
  clearingTriggered.value = true
  try {
    await marketStore.clearTriggered()
  } finally {
    clearingTriggered.value = false
  }
}

async function handleDismissTriggered(item: TriggeredItem): Promise<void> {
  await marketStore.dismissTriggered(item)
}

function toggleRateSort(): void {
  rateSortOrder.value = rateSortOrder.value === 'asc' ? 'desc' : 'asc'
}

const tabs = computed<{ key: TabKey; label: string; count: number }[]>(() => [
  { key: 'all', label: '全部', count: marketStore.totalCount },
  { key: '1', label: '1 小时', count: marketStore.intervalCount(1) },
  { key: '4', label: '4 小时', count: marketStore.intervalCount(4) },
  { key: '8', label: '8 小时', count: marketStore.intervalCount(8) },
])

const activeFullRows = computed<RateItem[]>(() => {
  const base =
    activeTab.value === 'all'
      ? marketStore.allRates
      : marketStore.byInterval(Number(activeTab.value) as 1 | 4 | 8)

  const q = searchQuery.value.trim().toUpperCase()
  const filtered = q ? base.filter((item) => item.symbol.toUpperCase().includes(q)) : base

  return [...filtered].sort((a, b) =>
    rateSortOrder.value === 'asc' ? a.rate - b.rate : b.rate - a.rate,
  )
})

const visibleRows = computed<RateItem[]>(() => {
  const list = activeFullRows.value
  return showAll[activeTab.value] ? list : list.slice(0, DEFAULT_VISIBLE_ROWS)
})

const drawerOpen = ref<boolean>(false)
const activeSymbol = ref<string>('')
const historyLoading = ref<boolean>(false)
const historyPoints = ref<FundingHistoryPoint[]>([])
const rateChartEl = ref<HTMLDivElement | null>(null)
const priceChartEl = ref<HTMLDivElement | null>(null)
let rateChart: EChartsType | null = null
let priceChart: EChartsType | null = null
let refreshTimer: number | null = null

const hasPricePoints = computed<boolean>(() =>
  historyPoints.value.some((p) => typeof p.mark === 'number' && Number.isFinite(p.mark)),
)

function rateClass(rate: number | undefined | null): string {
  if (typeof rate !== 'number' || !Number.isFinite(rate)) return ''
  if (rate < 0) return 'rate-neg'
  if (rate > 0) return 'rate-pos'
  return ''
}

function formatRate(rate: number | undefined | null): string {
  if (typeof rate !== 'number' || !Number.isFinite(rate)) return '-'
  return `${rate.toFixed(4)}%`
}

function formatMark(mark: number | undefined | null): string {
  if (typeof mark !== 'number' || !Number.isFinite(mark)) return '-'
  return mark.toLocaleString('en-US', { maximumFractionDigits: 4 })
}

function formatTimeLabel(ts: number): string {
  const ms = ts < 1e12 ? ts * 1000 : ts
  const d = new Date(ms)
  const m = String(d.getMonth() + 1).padStart(2, '0')
  const day = String(d.getDate()).padStart(2, '0')
  const hh = String(d.getHours()).padStart(2, '0')
  const mm = String(d.getMinutes()).padStart(2, '0')
  return `${m}-${day} ${hh}:${mm}`
}

function formatPriceAxis(val: number): string {
  if (!Number.isFinite(val)) return ''
  if (Math.abs(val) >= 1000) return val.toFixed(1)
  if (Math.abs(val) >= 1) return val.toFixed(3)
  return val.toFixed(5)
}

function buildChartOptions(): { rateOption: EChartsCoreOption; priceOption: EChartsCoreOption } {
  const isDark = themeStore.theme === 'dark'
  const textColor = isDark ? '#e6edff' : '#16203a'
  const splitLineColor = isDark ? 'rgba(255,255,255,.08)' : 'rgba(0,0,0,.08)'
  const tooltipBg = isDark ? 'rgba(15, 23, 42, 0.92)' : 'rgba(255, 255, 255, 0.95)'
  const tooltipBorder = isDark ? 'rgba(255,255,255,0.16)' : 'rgba(15,23,42,0.12)'

  const sorted = [...historyPoints.value].sort((a, b) => a.ts - b.ts)
  const xData = sorted.map((p) => formatTimeLabel(p.ts))
  const rateData = sorted.map((p) => p.rate)
  const priceData = sorted.map((p) =>
    typeof p.mark === 'number' && Number.isFinite(p.mark) ? p.mark : null,
  )

  const rateOption: EChartsCoreOption = {
    backgroundColor: 'transparent',
    textStyle: { color: textColor },
    tooltip: {
      trigger: 'axis',
      backgroundColor: tooltipBg,
      borderColor: tooltipBorder,
      textStyle: { color: textColor },
      valueFormatter: (val: unknown) =>
        typeof val === 'number' ? `${val.toFixed(4)}%` : '-',
    },
    grid: { left: 62, right: 18, top: 16, bottom: 28 },
    xAxis: {
      type: 'category',
      boundaryGap: false,
      data: xData,
      axisLabel: { color: textColor, fontSize: 11 },
      axisLine: { lineStyle: { color: splitLineColor } },
    },
    yAxis: {
      type: 'value',
      axisLabel: {
        color: textColor,
        fontSize: 11,
        formatter: (val: number) => `${val.toFixed(3)}%`,
      },
      splitLine: { lineStyle: { color: splitLineColor } },
    },
    series: [
      {
        name: '资金费率',
        type: 'line',
        smooth: true,
        showSymbol: false,
        data: rateData,
        lineStyle: { width: 2, color: '#38bdf8' },
        itemStyle: { color: '#38bdf8' },
        areaStyle: {
          color: new echarts.graphic.LinearGradient(0, 0, 0, 1, [
            { offset: 0, color: 'rgba(56, 189, 248, 0.34)' },
            { offset: 1, color: 'rgba(56, 189, 248, 0.02)' },
          ]),
        },
      },
    ],
  }

  const priceOption: EChartsCoreOption = {
    backgroundColor: 'transparent',
    textStyle: { color: textColor },
    tooltip: {
      trigger: 'axis',
      backgroundColor: tooltipBg,
      borderColor: tooltipBorder,
      textStyle: { color: textColor },
      valueFormatter: (val: unknown) =>
        typeof val === 'number'
          ? `${val.toLocaleString('en-US', { maximumFractionDigits: 6 })} USDT`
          : '-',
    },
    grid: { left: 62, right: 18, top: 16, bottom: 28 },
    xAxis: {
      type: 'category',
      boundaryGap: false,
      data: xData,
      axisLabel: { color: textColor, fontSize: 11 },
      axisLine: { lineStyle: { color: splitLineColor } },
    },
    yAxis: {
      type: 'value',
      scale: true,
      axisLabel: {
        color: textColor,
        fontSize: 11,
        formatter: (val: number) => formatPriceAxis(val),
      },
      splitLine: { lineStyle: { color: splitLineColor } },
    },
    series: [
      {
        name: '标记价格',
        type: 'line',
        smooth: true,
        showSymbol: false,
        connectNulls: false,
        data: priceData,
        lineStyle: { width: 2, color: '#f59e0b' },
        itemStyle: { color: '#f59e0b' },
        areaStyle: {
          color: new echarts.graphic.LinearGradient(0, 0, 0, 1, [
            { offset: 0, color: 'rgba(245, 158, 11, 0.30)' },
            { offset: 1, color: 'rgba(245, 158, 11, 0.02)' },
          ]),
        },
      },
    ],
  }

  return { rateOption, priceOption }
}

function renderCharts(): void {
  const { rateOption, priceOption } = buildChartOptions()
  if (rateChartEl.value) {
    rateChart = rateChart ?? echarts.init(rateChartEl.value)
    rateChart.setOption(rateOption, true)
  }
  if (priceChartEl.value && hasPricePoints.value) {
    priceChart = priceChart ?? echarts.init(priceChartEl.value)
    priceChart.setOption(priceOption, true)
  } else if (priceChart) {
    priceChart.dispose()
    priceChart = null
  }
  // 上下双图原生十字准星联动
  if (rateChart && priceChart) {
    echarts.connect([rateChart, priceChart])
  }
}

function disposeCharts(): void {
  rateChart?.dispose()
  rateChart = null
  priceChart?.dispose()
  priceChart = null
}

function handleResize(): void {
  rateChart?.resize()
  priceChart?.resize()
}

async function openDrawer(symbol: string): Promise<void> {
  activeSymbol.value = symbol
  historyPoints.value = []
  drawerOpen.value = true
  historyLoading.value = true
  try {
    const res = await api.fundingHistory(symbol, 168)
    historyPoints.value = Array.isArray(res.items) ? res.items : []
  } catch {
    historyPoints.value = []
  } finally {
    historyLoading.value = false
  }

  if (!drawerOpen.value) return
  await nextTick()
  renderCharts()
}

function onDrawerClosed(): void {
  disposeCharts()
}

watch(
  () => themeStore.theme,
  () => {
    if (rateChart || priceChart) {
      renderCharts()
    }
  },
)

watch(drawerOpen, (open) => {
  if (!open) {
    disposeCharts()
  }
})

onMounted(() => {
  void marketStore.fetchOverview()
  refreshTimer = window.setInterval(() => {
    void marketStore.fetchOverview()
  }, 30000)
  window.addEventListener('resize', handleResize)
})

onUnmounted(() => {
  if (refreshTimer !== null) {
    clearInterval(refreshTimer)
    refreshTimer = null
  }
  window.removeEventListener('resize', handleResize)
  disposeCharts()
})
</script>

<template>
  <div class="overview-page">
    <GlassCard title="已触发告警" class="triggered-card">
      <template #extra>
        <div class="triggered-extra">
          <button
            v-if="marketStore.triggered.length > 0"
            type="button"
            class="clear-triggered-btn"
            :disabled="clearingTriggered"
            @click="handleClearTriggered"
          >
            {{ clearingTriggered ? '清空中...' : '清空' }}
          </button>
          <span class="alert-count-badge">{{ marketStore.triggeredCount }}</span>
        </div>
      </template>

      <div v-if="marketStore.triggered.length === 0" class="empty-state">
        <div class="empty-icon" aria-hidden="true">🔔</div>
        <div class="empty-text">当前无触发告警</div>
      </div>

      <div v-else class="triggered-list">
        <div
          v-for="(item, idx) in marketStore.triggered"
          :key="`${item.symbol}-${item.kind ?? ''}-${item.funding_time ?? idx}`"
          class="triggered-row"
          @click="openDrawer(item.symbol)"
        >
          <span class="mono-bold symbol-cell">{{ item.symbol }}</span>
          <span class="num-cell" :class="rateClass(item.rate)">{{ formatRate(item.rate) }}</span>
          <span class="interval-cell num-cell">{{ item.interval_hours }}h</span>
          <span class="countdown-cell num-cell">
            <Countdown :to="item.next_funding_time" />
          </span>
          <span class="mark-cell num-cell">{{ formatMark(item.mark) }}</span>
          <span class="dir-cell" :class="item.rate < 0 ? 'dir-long' : 'dir-short'">
            {{ item.rate < 0 ? '做多收' : '做空收' }}
          </span>
          <span class="channels-cell">
            <span class="channel-badge"><span class="dot-ok" />TG</span>
            <span class="channel-badge"><span class="dot-ok" />电话</span>
          </span>
          <button
            type="button"
            class="dismiss-row-btn"
            title="从已触发告警中移除（本结算周期不再重复提醒）"
            aria-label="移除告警"
            @click.stop="handleDismissTriggered(item)"
          >
            ×
          </button>
        </div>
      </div>
    </GlassCard>

    <GlassCard title="全市场资金费率" class="rates-card">
      <template #extra>
        <div class="rates-toolbar">
          <div class="symbol-search-wrap">
            <input
              v-model="searchQuery"
              type="text"
              class="symbol-search-input"
              placeholder="搜索交易对 (如 BTC)"
              aria-label="搜索交易对"
            />
            <button
              v-if="searchQuery"
              type="button"
              class="symbol-search-clear"
              aria-label="清空搜索"
              @click="searchQuery = ''"
            >
              ×
            </button>
          </div>
          <div class="interval-tabs" role="tablist" aria-label="按结算周期筛选">
            <button
              v-for="tab in tabs"
              :key="tab.key"
              type="button"
              role="tab"
              :aria-selected="activeTab === tab.key"
              class="interval-tab"
              :class="{ active: activeTab === tab.key }"
              @click="activeTab = tab.key"
            >
              <span>{{ tab.label }}</span>
              <span class="tab-count">{{ tab.count }}</span>
            </button>
          </div>
        </div>
      </template>

      <div class="rate-table">
        <div class="rate-head">
          <span>交易对</span>
          <button
            type="button"
            class="sort-head-btn align-right"
            :title="rateSortOrder === 'asc' ? '当前升序（负费率优先），点击切换降序' : '当前降序（正费率优先），点击切换升序'"
            @click="toggleRateSort"
          >
            <span>当前费率</span>
            <span class="sort-indicator" aria-hidden="true">{{ rateSortOrder === 'asc' ? '↑' : '↓' }}</span>
          </button>
          <span class="align-right col-interval">周期</span>
          <span class="align-right">标记价</span>
          <span class="align-right">下次结算</span>
          <span class="align-right col-dir">方向</span>
        </div>

        <div v-if="visibleRows.length === 0" class="table-empty">
          {{ searchQuery.trim() ? `未找到匹配 "${searchQuery.trim()}" 的交易对` : '暂无数据' }}
        </div>

        <div
          v-for="item in visibleRows"
          :key="item.symbol"
          class="rate-row"
          @click="openDrawer(item.symbol)"
        >
          <span class="mono-bold">{{ item.symbol }}</span>
          <span class="num-cell align-right" :class="rateClass(item.rate)">
            {{ formatRate(item.rate) }}
          </span>
          <span class="num-cell align-right col-interval interval-muted">
            {{ item.interval_hours }}h
          </span>
          <span class="num-cell align-right">{{ formatMark(item.mark) }}</span>
          <span class="num-cell align-right">
            <Countdown :to="item.next_funding_time" />
          </span>
          <span class="align-right col-dir dir-cell" :class="item.rate < 0 ? 'dir-long' : 'dir-short'">
            {{ item.rate < 0 ? '做多收' : '做空收' }}
          </span>
        </div>
      </div>

      <div v-if="activeFullRows.length > DEFAULT_VISIBLE_ROWS" class="expand-bar">
        <n-button text size="small" @click="showAll[activeTab] = !showAll[activeTab]">
          {{ showAll[activeTab] ? '收起' : `展开全部 (${activeFullRows.length})` }}
        </n-button>
      </div>
    </GlassCard>

    <n-drawer v-model:show="drawerOpen" placement="right" :width="720" @after-leave="onDrawerClosed">
      <n-drawer-content :title="`${activeSymbol} 7 天费率与价格`" closable>
        <n-spin :show="historyLoading">
          <div class="drawer-charts">
            <div class="chart-block">
              <div class="chart-block-title">
                <span class="chart-dot chart-dot--rate" />
                <span>资金费率 (%)</span>
              </div>
              <div ref="rateChartEl" style="height: 240px; width: 100%" />
            </div>

            <div class="chart-block">
              <div class="chart-block-title">
                <span class="chart-dot chart-dot--price" />
                <span>标记价格 (USDT)</span>
              </div>
              <div v-if="hasPricePoints" ref="priceChartEl" style="height: 240px; width: 100%" />
              <div v-else class="price-empty-tip">
                暂无历史价格记录（升级后每 2 分钟自动采集标记价格并绘制曲线）
              </div>
            </div>
          </div>
        </n-spin>
      </n-drawer-content>
    </n-drawer>
  </div>
</template>

<style scoped>
.overview-page {
  display: flex;
  flex-direction: column;
  gap: 14px;
}

.triggered-extra {
  display: inline-flex;
  align-items: center;
  gap: 8px;
}

.clear-triggered-btn {
  padding: 3px 10px;
  border-radius: 8px;
  border: 1px solid var(--glass-border);
  background: transparent;
  color: var(--text-2);
  font-size: 12px;
  cursor: pointer;
  transition: color 0.15s ease, background-color 0.15s ease, border-color 0.15s ease;
}

.clear-triggered-btn:hover:not(:disabled) {
  color: #ef4444;
  border-color: rgba(239, 68, 68, 0.45);
  background: rgba(239, 68, 68, 0.08);
}

.clear-triggered-btn:disabled {
  opacity: 0.5;
  cursor: not-allowed;
}

.alert-count-badge {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  min-width: 24px;
  height: 22px;
  padding: 0 8px;
  border-radius: 999px;
  background: #ef4444;
  color: #ffffff;
  font-size: 12px;
  font-weight: 700;
  font-variant-numeric: tabular-nums;
}

.empty-state {
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  padding: 28px 12px;
  gap: 8px;
}

.empty-icon {
  font-size: 32px;
  line-height: 1;
}

.empty-text {
  font-size: 13px;
  color: var(--text-2);
}

.triggered-list {
  display: flex;
  flex-direction: column;
  gap: 6px;
}

.triggered-row {
  display: grid;
  grid-template-columns: 1.4fr 1fr 0.6fr 1fr 1fr 0.8fr 1fr 28px;
  align-items: center;
  gap: 10px;
  padding: 9px 10px;
  border-radius: 10px;
  cursor: pointer;
  transition: background-color 0.16s ease;
}

.dismiss-row-btn {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 24px;
  height: 24px;
  border-radius: 6px;
  border: 1px solid transparent;
  background: transparent;
  color: var(--text-2);
  font-size: 16px;
  line-height: 1;
  cursor: pointer;
  transition: color 0.15s ease, background-color 0.15s ease, border-color 0.15s ease;
}

.dismiss-row-btn:hover {
  color: #ef4444;
  background: rgba(239, 68, 68, 0.1);
  border-color: rgba(239, 68, 68, 0.35);
}

.triggered-row:hover {
  background: rgba(148, 163, 184, 0.12);
}

.mono-bold {
  font-family: ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, monospace;
  font-weight: 700;
}

.num-cell {
  font-variant-numeric: tabular-nums;
}

.rate-neg {
  color: #ef4444;
  font-weight: 600;
}

.rate-pos {
  color: #16a34a;
  font-weight: 600;
}

.dir-cell {
  font-size: 12px;
  font-weight: 600;
}

.dir-long {
  color: #16a34a;
}

.dir-short {
  color: #ef4444;
}

.channels-cell {
  display: inline-flex;
  align-items: center;
  gap: 10px;
  justify-content: flex-end;
  font-size: 12px;
  color: var(--text-2);
}

.channel-badge {
  display: inline-flex;
  align-items: center;
  gap: 4px;
}

.dot-ok {
  width: 7px;
  height: 7px;
  border-radius: 50%;
  background: #16a34a;
  display: inline-block;
}

.rates-toolbar {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: flex-end;
  gap: 8px;
}

.symbol-search-wrap {
  position: relative;
  display: inline-flex;
  align-items: center;
}

.symbol-search-input {
  width: 170px;
  height: 32px;
  padding: 0 26px 0 10px;
  border-radius: 10px;
  border: 1px solid var(--glass-border);
  background: var(--glass-bg);
  color: var(--text-1);
  font-size: 13px;
  outline: none;
  transition: border-color 0.16s ease, box-shadow 0.16s ease;
}

.symbol-search-input::placeholder {
  color: var(--text-2);
  font-size: 12px;
}

.symbol-search-input:focus {
  border-color: #2563eb;
  box-shadow: 0 0 0 2px rgba(37, 99, 235, 0.18);
}

.symbol-search-clear {
  position: absolute;
  right: 6px;
  border: none;
  background: transparent;
  color: var(--text-2);
  font-size: 15px;
  line-height: 1;
  padding: 2px 4px;
  cursor: pointer;
}

.symbol-search-clear:hover {
  color: var(--text-1);
}

.sort-head-btn {
  display: inline-flex;
  align-items: center;
  justify-content: flex-end;
  gap: 4px;
  width: 100%;
  padding: 0;
  border: none;
  background: transparent;
  color: inherit;
  font: inherit;
  cursor: pointer;
  user-select: none;
  transition: color 0.15s ease;
}

.sort-head-btn:hover {
  color: var(--text-1);
}

.sort-indicator {
  font-size: 12px;
  font-weight: 700;
  color: #2563eb;
}

.interval-tabs {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 6px;
}

.interval-tab {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  padding: 6px 12px;
  border-radius: 10px;
  border: 1px solid var(--glass-border);
  background: transparent;
  color: var(--text-2);
  font-size: 13px;
  font-weight: 500;
  cursor: pointer;
  transition: background-color 0.16s ease, color 0.16s ease, border-color 0.16s ease;
}

.interval-tab:hover {
  color: var(--text-1);
  background: rgba(91, 140, 255, 0.12);
}

.interval-tab.active {
  background: #2563eb;
  border-color: #2563eb;
  color: #ffffff;
  font-weight: 600;
}

.tab-count {
  font-size: 12px;
  font-variant-numeric: tabular-nums;
  opacity: 0.85;
}

.rate-table {
  display: flex;
  flex-direction: column;
  gap: 2px;
  max-height: clamp(320px, 52vh, 620px);
  overflow-y: auto;
  padding-right: 4px;
}

.rate-head,
.rate-row {
  display: grid;
  grid-template-columns: 1.5fr 1fr 0.6fr 1fr 1fr 0.7fr;
  align-items: center;
  gap: 10px;
  padding: 8px 10px;
}

.rate-head {
  position: sticky;
  top: 0;
  z-index: 2;
  font-size: 12px;
  color: var(--text-2);
  border-bottom: 1px solid var(--glass-border);
  padding-bottom: 9px;
  margin-bottom: 4px;
  background: var(--sticky-bg);
  backdrop-filter: blur(8px);
}

.rate-row {
  font-size: 13.5px;
  border-radius: 8px;
  cursor: pointer;
  transition: background-color 0.16s ease;
}

.rate-row:hover {
  background: rgba(148, 163, 184, 0.12);
}

.interval-muted {
  color: var(--text-2);
  font-size: 12.5px;
}

@media (max-width: 768px) {
  .rate-head,
  .rate-row {
    grid-template-columns: 1.3fr 0.9fr 1fr 0.9fr;
    gap: 6px;
    padding: 7px 6px;
  }

  .col-interval,
  .col-dir {
    display: none;
  }
}

.align-right {
  text-align: right;
}

.table-empty {
  padding: 20px 8px;
  text-align: center;
  font-size: 13px;
  color: var(--text-2);
}

.expand-bar {
  display: flex;
  justify-content: center;
  padding-top: 10px;
}

.drawer-charts {
  display: flex;
  flex-direction: column;
  gap: 18px;
}

.chart-block {
  display: flex;
  flex-direction: column;
  gap: 6px;
}

.chart-block-title {
  display: inline-flex;
  align-items: center;
  gap: 7px;
  font-size: 13px;
  font-weight: 600;
  color: var(--text-1);
}

.chart-dot {
  width: 8px;
  height: 8px;
  border-radius: 50%;
  display: inline-block;
}

.chart-dot--rate {
  background: #38bdf8;
}

.chart-dot--price {
  background: #f59e0b;
}

.price-empty-tip {
  height: 160px;
  display: flex;
  align-items: center;
  justify-content: center;
  font-size: 13px;
  color: var(--text-2);
  border: 1px dashed var(--glass-border);
  border-radius: 12px;
}
</style>
