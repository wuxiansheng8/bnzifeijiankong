<script setup lang="ts">
import { ref, reactive, watch, nextTick, onMounted, onUnmounted } from 'vue'
import { NDrawer, NDrawerContent, NButton, NSpin } from 'naive-ui'
// 按需引入 echarts：全量 `import * as echarts from 'echarts'` 会把整个 echarts
// （含所有图表类型/坐标系/渲染器）打进构建，Node 构建时堆内存撑到 250MB 上限而 OOM。
// 折线图只需要 LineChart + GridComponent + TooltipComponent + CanvasRenderer。
import * as echarts from 'echarts/core'
import { LineChart } from 'echarts/charts'
import { GridComponent, TooltipComponent } from 'echarts/components'
import { CanvasRenderer } from 'echarts/renderers'
import type { EChartsType, EChartsCoreOption } from 'echarts/core'
import GlassCard from '@/components/GlassCard.vue'
import Countdown from '@/components/Countdown.vue'
import { useMarketStore } from '@/stores/market'
import { useThemeStore } from '@/stores/theme'
import { api, type RateItem, type FundingHistoryPoint } from '@/api/http'

echarts.use([LineChart, GridComponent, TooltipComponent, CanvasRenderer])

const marketStore = useMarketStore()
const themeStore = useThemeStore()

const intervals: (1 | 4 | 8)[] = [1, 4, 8]
const showAll = reactive<Record<number, boolean>>({ 1: false, 4: false, 8: false })

const drawerOpen = ref<boolean>(false)
const activeSymbol = ref<string>('')
const historyLoading = ref<boolean>(false)
const historyPoints = ref<FundingHistoryPoint[]>([])
const chartEl = ref<HTMLDivElement | null>(null)
let chart: EChartsType | null = null
let refreshTimer: number | null = null

function rateClass(rate: number): string {
  if (rate < 0) return 'rate-neg'
  if (rate > 0) return 'rate-pos'
  return ''
}

function formatRate(rate: number): string {
  return `${rate.toFixed(4)}%`
}

function formatMark(mark: number): string {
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

function buildOption(): EChartsCoreOption {
  const isDark = themeStore.theme === 'dark'
  const textColor = isDark ? '#e6edff' : '#16203a'
  const splitLineColor = isDark ? 'rgba(255,255,255,.08)' : 'rgba(0,0,0,.08)'

  const sorted = [...historyPoints.value].sort((a, b) => a.ts - b.ts)
  const xData = sorted.map((p) => formatTimeLabel(p.ts))
  const yData = sorted.map((p) => p.rate)

  return {
    backgroundColor: 'transparent',
    textStyle: {
      color: textColor,
    },
    tooltip: {
      trigger: 'axis',
      backgroundColor: isDark ? 'rgba(15, 23, 42, 0.92)' : 'rgba(255, 255, 255, 0.95)',
      borderColor: isDark ? 'rgba(255,255,255,0.16)' : 'rgba(15,23,42,0.12)',
      textStyle: {
        color: textColor,
      },
      valueFormatter: (val: unknown) => (typeof val === 'number' ? `${val.toFixed(4)}%` : String(val ?? '')),
    },
    grid: {
      left: 56,
      right: 18,
      top: 24,
      bottom: 36,
    },
    xAxis: {
      type: 'category',
      boundaryGap: false,
      data: xData,
      axisLabel: {
        color: textColor,
        fontSize: 11,
      },
      axisLine: {
        lineStyle: { color: splitLineColor },
      },
    },
    yAxis: {
      type: 'value',
      axisLabel: {
        color: textColor,
        fontSize: 11,
        formatter: (val: number) => `${val.toFixed(3)}%`,
      },
      splitLine: {
        lineStyle: {
          color: splitLineColor,
        },
      },
    },
    series: [
      {
        name: '资金费率',
        type: 'line',
        smooth: true,
        showSymbol: false,
        data: yData,
        lineStyle: {
          width: 2,
          color: '#38bdf8',
        },
        itemStyle: {
          color: '#38bdf8',
        },
        areaStyle: {
          color: new echarts.graphic.LinearGradient(0, 0, 0, 1, [
            { offset: 0, color: 'rgba(56, 189, 248, 0.36)' },
            { offset: 1, color: 'rgba(56, 189, 248, 0.02)' },
          ]),
        },
      },
    ],
  }
}

function handleResize(): void {
  chart?.resize()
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
  if (!chartEl.value) return
  const instance = chart ?? echarts.init(chartEl.value)
  chart = instance
  instance.setOption(buildOption(), true)
}

function onDrawerClosed(): void {
  chart?.dispose()
  chart = null
}

function visibleRows(iv: 1 | 4 | 8): RateItem[] {
  const list = marketStore.byInterval(iv)
  return showAll[iv] ? list : list.slice(0, 20)
}

watch(
  () => themeStore.theme,
  () => {
    if (chart) {
      chart.setOption(buildOption(), true)
    }
  },
)

watch(drawerOpen, (open) => {
  if (!open) {
    chart?.dispose()
    chart = null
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
  chart?.dispose()
  chart = null
})
</script>

<template>
  <div class="overview-page">
    <GlassCard title="已触发告警" class="triggered-card">
      <template #extra>
        <span class="alert-count-badge">{{ marketStore.triggeredCount }}</span>
      </template>

      <div v-if="marketStore.triggered.length === 0" class="empty-state">
        <div class="empty-icon" aria-hidden="true">🔔</div>
        <div class="empty-text">当前无触发告警</div>
      </div>

      <div v-else class="triggered-list">
        <div
          v-for="item in marketStore.triggered"
          :key="item.symbol"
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
        </div>
      </div>
    </GlassCard>

    <div class="interval-grid">
      <GlassCard
        v-for="iv in intervals"
        :key="iv"
        :title="`${iv} 小时`"
        class="interval-card"
      >
        <template #extra>
          <span class="interval-count">{{ marketStore.intervalCount(iv) }} 个合约</span>
        </template>

        <div class="rate-table">
          <div class="rate-head">
            <span>交易对</span>
            <span class="align-right">费率</span>
            <span class="align-right">标记价</span>
            <span class="align-right">下次结算</span>
          </div>

          <div v-if="visibleRows(iv).length === 0" class="table-empty">暂无数据</div>

          <div
            v-for="item in visibleRows(iv)"
            :key="item.symbol"
            class="rate-row"
            @click="openDrawer(item.symbol)"
          >
            <span class="mono-bold">{{ item.symbol }}</span>
            <span class="num-cell align-right" :class="rateClass(item.rate)">
              {{ formatRate(item.rate) }}
            </span>
            <span class="num-cell align-right">{{ formatMark(item.mark) }}</span>
            <span class="num-cell align-right">
              <Countdown :to="item.next_funding_time" />
            </span>
          </div>
        </div>

        <div v-if="marketStore.intervalCount(iv) > 20" class="expand-bar">
          <n-button text size="small" @click="showAll[iv] = !showAll[iv]">
            {{ showAll[iv] ? '收起' : `展开全部 (${marketStore.intervalCount(iv)})` }}
          </n-button>
        </div>
      </GlassCard>
    </div>

    <n-drawer v-model:show="drawerOpen" placement="right" :width="720" @after-leave="onDrawerClosed">
      <n-drawer-content :title="`${activeSymbol} 7 天费率`" closable>
        <n-spin :show="historyLoading">
          <div ref="chartEl" style="height: 420px; width: 100%" />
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
  grid-template-columns: 1.4fr 1fr 0.6fr 1fr 1fr 0.8fr 1fr;
  align-items: center;
  gap: 10px;
  padding: 9px 10px;
  border-radius: 10px;
  cursor: pointer;
  transition: background-color 0.16s ease;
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

.interval-grid {
  display: grid;
  grid-template-columns: repeat(3, 1fr);
  gap: 12px;
}

@media (max-width: 1200px) {
  .interval-grid {
    grid-template-columns: 1fr;
  }
}

.interval-count {
  font-size: 12px;
  color: var(--text-2);
  font-variant-numeric: tabular-nums;
}

.rate-table {
  display: flex;
  flex-direction: column;
  gap: 2px;
}

.rate-head,
.rate-row {
  display: grid;
  grid-template-columns: 1.3fr 0.9fr 1fr 0.9fr;
  align-items: center;
  gap: 8px;
  padding: 6px 8px;
}

.rate-head {
  font-size: 12px;
  color: var(--text-2);
  border-bottom: 1px solid var(--glass-border);
  padding-bottom: 8px;
  margin-bottom: 4px;
}

.rate-row {
  font-size: 13px;
  border-radius: 8px;
  cursor: pointer;
  transition: background-color 0.16s ease;
}

.rate-row:hover {
  background: rgba(148, 163, 184, 0.12);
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
</style>
