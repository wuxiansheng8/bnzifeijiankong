<script setup lang="ts">
import { ref, computed, watch, nextTick, onMounted, onUnmounted } from 'vue'
import { NDrawer, NDrawerContent, NSpin } from 'naive-ui'
import * as echarts from 'echarts/core'
import { LineChart } from 'echarts/charts'
import { GridComponent, TooltipComponent, AxisPointerComponent } from 'echarts/components'
import { CanvasRenderer } from 'echarts/renderers'
import type { EChartsType, EChartsCoreOption } from 'echarts/core'
import { useThemeStore } from '@/stores/theme'
import { api, type FundingHistoryPoint } from '@/api/http'

echarts.use([LineChart, GridComponent, TooltipComponent, AxisPointerComponent, CanvasRenderer])

const props = defineProps<{
  show: boolean
  symbol: string
}>()

const emit = defineEmits<{
  (e: 'update:show', value: boolean): void
}>()

const themeStore = useThemeStore()

const loading = ref<boolean>(false)
const points = ref<FundingHistoryPoint[]>([])
const rateChartEl = ref<HTMLDivElement | null>(null)
const priceChartEl = ref<HTMLDivElement | null>(null)
let rateChart: EChartsType | null = null
let priceChart: EChartsType | null = null

const hasPricePoints = computed<boolean>(() =>
  points.value.some((p) => typeof p.mark === 'number' && Number.isFinite(p.mark)),
)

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

  const sorted = [...points.value].sort((a, b) => a.ts - b.ts)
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

async function loadHistory(sym: string): Promise<void> {
  if (!sym) return
  points.value = []
  loading.value = true
  try {
    const res = await api.fundingHistory(sym, 168)
    points.value = Array.isArray(res.items) ? res.items : []
  } catch {
    points.value = []
  } finally {
    loading.value = false
  }
  if (!props.show || props.symbol !== sym) return
  await nextTick()
  renderCharts()
}

watch(
  () => [props.show, props.symbol] as const,
  ([visible, sym]) => {
    if (visible && sym) {
      void loadHistory(sym)
    } else if (!visible) {
      disposeCharts()
    }
  },
)

watch(
  () => themeStore.theme,
  () => {
    if (rateChart || priceChart) {
      renderCharts()
    }
  },
)

onMounted(() => {
  window.addEventListener('resize', handleResize)
})

onUnmounted(() => {
  window.removeEventListener('resize', handleResize)
  disposeCharts()
})
</script>

<template>
  <n-drawer
    :show="show"
    placement="right"
    :width="720"
    @update:show="(val: boolean) => emit('update:show', val)"
    @after-leave="disposeCharts"
  >
    <n-drawer-content :title="`${symbol} 7 天费率与价格`" closable>
      <n-spin :show="loading">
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
</template>

<style scoped>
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
