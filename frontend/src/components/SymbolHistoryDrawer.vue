<script setup lang="ts">
import { ref, computed, watch, nextTick, onMounted, onUnmounted } from 'vue'
import { NModal, NSpin } from 'naive-ui'
import * as echarts from 'echarts/core'
import { BarChart, LineChart } from 'echarts/charts'
import {
  AxisPointerComponent,
  DataZoomComponent,
  GridComponent,
  TooltipComponent,
} from 'echarts/components'
import { CanvasRenderer } from 'echarts/renderers'
import type { EChartsType, EChartsCoreOption } from 'echarts/core'
import { useThemeStore } from '@/stores/theme'
import {
  api,
  type FundingHistoryPoint,
  type TakerFlowPoint,
  type TakerFlowSection,
} from '@/api/http'

echarts.use([
  LineChart,
  BarChart,
  GridComponent,
  TooltipComponent,
  AxisPointerComponent,
  DataZoomComponent,
  CanvasRenderer,
])

const props = defineProps<{
  show: boolean
  symbol: string
}>()

const emit = defineEmits<{
  (e: 'update:show', value: boolean): void
}>()

const themeStore = useThemeStore()

const rangeHours = ref<48 | 168>(48)
const loading = ref<boolean>(false)
const points = ref<FundingHistoryPoint[]>([])
const futuresFlow = ref<TakerFlowSection | null>(null)
const spotFlow = ref<TakerFlowSection | null>(null)
const flowInterval = ref<string>('5m')

const rateChartEl = ref<HTMLDivElement | null>(null)
const priceChartEl = ref<HTMLDivElement | null>(null)
const futuresFlowChartEl = ref<HTMLDivElement | null>(null)
const spotFlowChartEl = ref<HTMLDivElement | null>(null)

let rateChart: EChartsType | null = null
let priceChart: EChartsType | null = null
let futuresFlowChart: EChartsType | null = null
let spotFlowChart: EChartsType | null = null
let syncCleanupFns: Array<() => void> = []
let loadSeq = 0

const hasPricePoints = computed<boolean>(() =>
  points.value.some((p) => typeof p.mark === 'number' && Number.isFinite(p.mark)),
)

const hasFuturesFlow = computed<boolean>(
  () => Boolean(futuresFlow.value?.available && futuresFlow.value.items.length > 0),
)

const hasSpotFlow = computed<boolean>(
  () => Boolean(spotFlow.value?.available && spotFlow.value.items.length > 0),
)

const rangeLabel = computed<string>(() => (rangeHours.value === 48 ? '48 小时' : '7 天'))
const intervalLabel = computed<string>(() => {
  if (flowInterval.value === '5m') return '每 5 分钟'
  if (flowInterval.value === '15m') return '每 15 分钟'
  if (flowInterval.value === '1h') return '每小时'
  if (flowInterval.value === '4h') return '每 4 小时'
  return flowInterval.value
})

function toMs(ts: number): number {
  return ts < 1e12 ? ts * 1000 : ts
}

function formatTimeLabel(ts: number): string {
  const d = new Date(toMs(ts))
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

function formatUsdCompact(val: number, signed = false): string {
  if (!Number.isFinite(val)) return '$0'
  const sign = signed ? (val > 0 ? '+' : val < 0 ? '-' : '') : val < 0 ? '-' : ''
  const abs = Math.abs(val)
  if (abs >= 1e9) return `${sign}$${(abs / 1e9).toFixed(2)}B`
  if (abs >= 1e6) return `${sign}$${(abs / 1e6).toFixed(2)}M`
  if (abs >= 1e3) return `${sign}$${(abs / 1e3).toFixed(1)}K`
  return `${sign}$${abs.toFixed(0)}`
}

function computeUnifiedTimeRange(): { minTs: number; maxTs: number } {
  const candidates: number[] = []
  for (const p of points.value) {
    if (Number.isFinite(p.ts)) candidates.push(toMs(p.ts))
  }
  for (const it of futuresFlow.value?.items ?? []) {
    if (Number.isFinite(it.ts)) candidates.push(toMs(it.ts))
  }
  for (const it of spotFlow.value?.items ?? []) {
    if (Number.isFinite(it.ts)) candidates.push(toMs(it.ts))
  }
  const maxTs = candidates.length > 0 ? Math.max(...candidates) : Date.now()
  const minTs = maxTs - rangeHours.value * 3600 * 1000
  return { minTs, maxTs }
}

function buildSharedTimeXAxis(
  minTs: number,
  maxTs: number,
  textColor: string,
  splitLineColor: string,
): Record<string, unknown> {
  return {
    type: 'time',
    min: minTs,
    max: maxTs,
    axisPointer: {
      show: true,
      snap: true,
      lineStyle: { type: 'dashed' },
    },
    axisLabel: {
      color: textColor,
      fontSize: 11,
      formatter: (val: number) => formatTimeLabel(val),
    },
    axisLine: { lineStyle: { color: splitLineColor } },
    splitLine: { show: false },
  }
}

function buildSharedDataZoom(): Record<string, unknown>[] {
  return [
    {
      type: 'inside',
      xAxisIndex: 0,
      filterMode: 'none',
      zoomOnMouseWheel: true,
      moveOnMouseMove: true,
    },
  ]
}

function buildNetFlowOption(
  items: TakerFlowPoint[],
  titleName: string,
  minTs: number,
  maxTs: number,
): EChartsCoreOption {
  const isDark = themeStore.theme === 'dark'
  const textColor = isDark ? '#e6edff' : '#16203a'
  const splitLineColor = isDark ? 'rgba(255,255,255,.08)' : 'rgba(0,0,0,.08)'
  const tooltipBg = isDark ? 'rgba(15, 23, 42, 0.94)' : 'rgba(255, 255, 255, 0.96)'
  const tooltipBorder = isDark ? 'rgba(255,255,255,0.16)' : 'rgba(15,23,42,0.12)'

  const barData = items.map((it) => ({
    value: [toMs(it.ts), it.net],
    buy: it.buy,
    sell: it.sell,
    net: it.net,
    ts: toMs(it.ts),
    itemStyle: {
      color: it.net >= 0 ? '#16a34a' : '#ef4444',
      borderRadius: it.net >= 0 ? [2, 2, 0, 0] : [0, 0, 2, 2],
    },
  }))

  return {
    animation: false,
    backgroundColor: 'transparent',
    textStyle: { color: textColor },
    dataZoom: buildSharedDataZoom(),
    tooltip: {
      trigger: 'axis',
      axisPointer: { type: 'line', lineStyle: { type: 'dashed' } },
      backgroundColor: tooltipBg,
      borderColor: tooltipBorder,
      textStyle: { color: textColor, fontSize: 12 },
      formatter: (params: unknown) => {
        const list = Array.isArray(params) ? params : [params]
        const first = list[0] as { data?: { ts: number; buy: number; sell: number; net: number } } | undefined
        const item = first?.data
        if (!item) return ''
        const total = item.buy + item.sell
        const buyRatio = total > 0 ? ((item.buy / total) * 100).toFixed(1) : '0.0'
        const netColor = item.net >= 0 ? '#16a34a' : '#ef4444'
        return [
          `<div style="font-weight:600;margin-bottom:4px">${formatTimeLabel(item.ts)} · ${titleName}</div>`,
          `<div>主动买入：<b style="color:#16a34a">${formatUsdCompact(item.buy)}</b>（${buyRatio}%）</div>`,
          `<div>主动卖出：<b style="color:#ef4444">${formatUsdCompact(item.sell)}</b></div>`,
          `<div>净流入：<b style="color:${netColor}">${formatUsdCompact(item.net, true)}</b></div>`,
        ].join('')
      },
    },
    grid: { left: 68, right: 34, top: 12, bottom: 24 },
    xAxis: buildSharedTimeXAxis(minTs, maxTs, textColor, splitLineColor),
    yAxis: {
      type: 'value',
      axisLabel: {
        color: textColor,
        fontSize: 11,
        formatter: (val: number) => formatUsdCompact(val, true),
      },
      splitLine: { lineStyle: { color: splitLineColor } },
    },
    series: [
      {
        name: titleName,
        type: 'bar',
        barMaxWidth: 10,
        data: barData,
      },
    ],
  }
}

function buildLineChartOptions(
  minTs: number,
  maxTs: number,
): { rateOption: EChartsCoreOption; priceOption: EChartsCoreOption } {
  const isDark = themeStore.theme === 'dark'
  const textColor = isDark ? '#e6edff' : '#16203a'
  const splitLineColor = isDark ? 'rgba(255,255,255,.08)' : 'rgba(0,0,0,.08)'
  const tooltipBg = isDark ? 'rgba(15, 23, 42, 0.94)' : 'rgba(255, 255, 255, 0.96)'
  const tooltipBorder = isDark ? 'rgba(255,255,255,0.16)' : 'rgba(15,23,42,0.12)'

  const sorted = [...points.value].sort((a, b) => a.ts - b.ts)
  const rateData = sorted.map((p) => [toMs(p.ts), p.rate])
  const priceData = sorted.map((p) => [
    toMs(p.ts),
    typeof p.mark === 'number' && Number.isFinite(p.mark) ? p.mark : null,
  ])

  const rateOption: EChartsCoreOption = {
    animation: false,
    backgroundColor: 'transparent',
    textStyle: { color: textColor },
    dataZoom: buildSharedDataZoom(),
    tooltip: {
      trigger: 'axis',
      axisPointer: { type: 'line', lineStyle: { type: 'dashed' } },
      backgroundColor: tooltipBg,
      borderColor: tooltipBorder,
      textStyle: { color: textColor, fontSize: 12 },
      formatter: (params: unknown) => {
        const list = Array.isArray(params) ? params : [params]
        const first = list[0] as { value?: [number, number] } | undefined
        if (!first?.value) return ''
        return `<div style="font-weight:600;margin-bottom:3px">${formatTimeLabel(first.value[0])}</div><div>资金费率：<b>${first.value[1].toFixed(4)}%</b></div>`
      },
    },
    grid: { left: 68, right: 34, top: 12, bottom: 24 },
    xAxis: buildSharedTimeXAxis(minTs, maxTs, textColor, splitLineColor),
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
    animation: false,
    backgroundColor: 'transparent',
    textStyle: { color: textColor },
    dataZoom: buildSharedDataZoom(),
    tooltip: {
      trigger: 'axis',
      axisPointer: { type: 'line', lineStyle: { type: 'dashed' } },
      backgroundColor: tooltipBg,
      borderColor: tooltipBorder,
      textStyle: { color: textColor, fontSize: 12 },
      formatter: (params: unknown) => {
        const list = Array.isArray(params) ? params : [params]
        const first = list[0] as { value?: [number, number | null] } | undefined
        if (!first?.value || first.value[1] === null) return ''
        const pStr = first.value[1].toLocaleString('en-US', { maximumFractionDigits: 6 })
        return `<div style="font-weight:600;margin-bottom:3px">${formatTimeLabel(first.value[0])}</div><div>标记价格：<b>${pStr} USDT</b></div>`
      },
    },
    grid: { left: 68, right: 34, top: 12, bottom: 24 },
    xAxis: buildSharedTimeXAxis(minTs, maxTs, textColor, splitLineColor),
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

/** Reuse chart only when its mounted DOM element is still identical (fixes v-if remount blank bug). */
function initOrReuseChart(existing: EChartsType | null, el: HTMLDivElement): EChartsType {
  if (existing && !existing.isDisposed() && existing.getDom() === el) {
    return existing
  }
  existing?.dispose()
  return echarts.init(el)
}

/** Binary search for the index in a sorted ms-timestamp array closest to targetTs. */
function findNearestIndex(tsList: number[], targetTs: number): number {
  const n = tsList.length
  if (n === 0) return -1
  let lo = 0
  let hi = n - 1
  while (lo < hi) {
    const mid = (lo + hi) >> 1
    if (tsList[mid] < targetTs) {
      lo = mid + 1
    } else {
      hi = mid
    }
  }
  if (lo > 0 && Math.abs(tsList[lo - 1] - targetTs) <= Math.abs(tsList[lo] - targetTs)) {
    return lo - 1
  }
  return lo
}

function clearChartSync(): void {
  for (const fn of syncCleanupFns) {
    try {
      fn()
    } catch {
      // ignore disposed chart listener errors
    }
  }
  syncCleanupFns = []
}

function bindCrossChartSync(): void {
  clearChartSync()

  const sortedPoints = [...points.value].sort((a, b) => a.ts - b.ts)
  const lineTsList = sortedPoints.map((p) => toMs(p.ts))
  const flowStepMs =
    flowInterval.value === '15m'
      ? 15 * 60_000
      : flowInterval.value === '1h'
        ? 60 * 60_000
        : flowInterval.value === '4h'
          ? 4 * 60 * 60_000
          : 5 * 60_000

  const entries: Array<{ chart: EChartsType; tsList: number[]; maxGapMs: number }> = []
  if (rateChart && lineTsList.length > 0) {
    entries.push({ chart: rateChart, tsList: lineTsList, maxGapMs: 15 * 60_000 })
  }
  if (priceChart && lineTsList.length > 0) {
    entries.push({ chart: priceChart, tsList: lineTsList, maxGapMs: 15 * 60_000 })
  }
  if (futuresFlowChart && futuresFlow.value?.items.length) {
    entries.push({
      chart: futuresFlowChart,
      tsList: futuresFlow.value.items.map((it) => toMs(it.ts)),
      maxGapMs: Math.round(flowStepMs * 1.5),
    })
  }
  if (spotFlowChart && spotFlow.value?.items.length) {
    entries.push({
      chart: spotFlowChart,
      tsList: spotFlow.value.items.map((it) => toMs(it.ts)),
      maxGapMs: Math.round(flowStepMs * 1.5),
    })
  }
  if (entries.length < 2) return

  // Shared guards across all charts: rAF coalescing + per-chart index dedup prevent stutter
  let syncingZoom = false
  let moveRafId: number | null = null
  let zoomRafId: number | null = null
  const lastTipIdx = new Map<EChartsType, number>()

  syncCleanupFns.push(() => {
    if (moveRafId !== null) {
      cancelAnimationFrame(moveRafId)
      moveRafId = null
    }
    if (zoomRafId !== null) {
      cancelAnimationFrame(zoomRafId)
      zoomRafId = null
    }
  })

  function hideOtherTips(exclude: EChartsType): void {
    for (const other of entries) {
      if (other.chart === exclude) continue
      if (lastTipIdx.get(other.chart) !== -1) {
        lastTipIdx.set(other.chart, -1)
        other.chart.dispatchAction({ type: 'hideTip' })
      }
    }
  }

  for (const srcEntry of entries) {
    const zr = srcEntry.chart.getZr()

    // ZRender mousemove only fires on real pointer movement (never on programmatic dispatchAction),
    // which completely eliminates feedback loops and mismatched dataIndex broadcasts from echarts.connect.
    const onMouseMove = (e: { offsetX: number; offsetY: number }) => {
      const ox = e.offsetX
      const oy = e.offsetY
      if (moveRafId !== null) cancelAnimationFrame(moveRafId)
      moveRafId = requestAnimationFrame(() => {
        moveRafId = null
        if (srcEntry.chart.isDisposed()) return
        if (!srcEntry.chart.containPixel('grid', [ox, oy])) {
          hideOtherTips(srcEntry.chart)
          return
        }
        const coord = srcEntry.chart.convertFromPixel('grid', [ox, oy])
        const ts =
          Array.isArray(coord) && typeof coord[0] === 'number' && Number.isFinite(coord[0])
            ? coord[0]
            : null
        if (ts === null) return

        for (const other of entries) {
          if (other.chart === srcEntry.chart || other.chart.isDisposed()) continue
          const idx = findNearestIndex(other.tsList, ts)
          const valid = idx >= 0 && Math.abs(other.tsList[idx] - ts) <= other.maxGapMs
          const nextIdx = valid ? idx : -1
          if (lastTipIdx.get(other.chart) === nextIdx) continue
          lastTipIdx.set(other.chart, nextIdx)
          if (valid) {
            other.chart.dispatchAction({
              type: 'showTip',
              seriesIndex: 0,
              dataIndex: idx,
            })
          } else {
            other.chart.dispatchAction({ type: 'hideTip' })
          }
        }
      })
    }

    const onGlobalOut = () => {
      if (moveRafId !== null) {
        cancelAnimationFrame(moveRafId)
        moveRafId = null
      }
      hideOtherTips(srcEntry.chart)
    }

    const onDataZoom = () => {
      if (syncingZoom) return
      if (zoomRafId !== null) cancelAnimationFrame(zoomRafId)
      zoomRafId = requestAnimationFrame(() => {
        zoomRafId = null
        if (syncingZoom || srcEntry.chart.isDisposed()) return
        const opt = srcEntry.chart.getOption() as { dataZoom?: Array<{ start?: number; end?: number }> }
        const dz = opt.dataZoom?.[0]
        if (!dz || typeof dz.start !== 'number' || typeof dz.end !== 'number') return
        syncingZoom = true
        try {
          for (const other of entries) {
            if (other.chart === srcEntry.chart || other.chart.isDisposed()) continue
            other.chart.dispatchAction({
              type: 'dataZoom',
              dataZoomIndex: 0,
              start: dz.start,
              end: dz.end,
            })
          }
        } finally {
          syncingZoom = false
        }
      })
    }

    zr.on('mousemove', onMouseMove)
    zr.on('globalout', onGlobalOut)
    srcEntry.chart.on('datazoom', onDataZoom)

    syncCleanupFns.push(() => {
      if (!srcEntry.chart.isDisposed()) {
        zr.off('mousemove', onMouseMove)
        zr.off('globalout', onGlobalOut)
        srcEntry.chart.off('datazoom', onDataZoom)
      }
    })
  }
}

function renderCharts(): void {
  const { minTs, maxTs } = computeUnifiedTimeRange()
  const { rateOption, priceOption } = buildLineChartOptions(minTs, maxTs)

  if (rateChartEl.value) {
    rateChart = initOrReuseChart(rateChart, rateChartEl.value)
    rateChart.setOption(rateOption, true)
  }

  if (priceChartEl.value && hasPricePoints.value) {
    priceChart = initOrReuseChart(priceChart, priceChartEl.value)
    priceChart.setOption(priceOption, true)
  } else if (priceChart) {
    priceChart.dispose()
    priceChart = null
  }

  if (futuresFlowChartEl.value && hasFuturesFlow.value && futuresFlow.value) {
    futuresFlowChart = initOrReuseChart(futuresFlowChart, futuresFlowChartEl.value)
    futuresFlowChart.setOption(
      buildNetFlowOption(futuresFlow.value.items, '合约净流入', minTs, maxTs),
      true,
    )
  } else if (futuresFlowChart) {
    futuresFlowChart.dispose()
    futuresFlowChart = null
  }

  if (spotFlowChartEl.value && hasSpotFlow.value && spotFlow.value) {
    spotFlowChart = initOrReuseChart(spotFlowChart, spotFlowChartEl.value)
    spotFlowChart.setOption(
      buildNetFlowOption(spotFlow.value.items, '现货净流入', minTs, maxTs),
      true,
    )
  } else if (spotFlowChart) {
    spotFlowChart.dispose()
    spotFlowChart = null
  }

  // Synchronize crosshair tooltips & dataZoom across all active charts via ZRender mousemove + timestamp lookup
  bindCrossChartSync()
}

function disposeCharts(): void {
  clearChartSync()
  rateChart?.dispose()
  rateChart = null
  priceChart?.dispose()
  priceChart = null
  futuresFlowChart?.dispose()
  futuresFlowChart = null
  spotFlowChart?.dispose()
  spotFlowChart = null
}

function handleResize(): void {
  rateChart?.resize()
  priceChart?.resize()
  futuresFlowChart?.resize()
  spotFlowChart?.resize()
}

async function loadAll(sym: string, hours: 48 | 168): Promise<void> {
  if (!sym) return
  const seq = ++loadSeq
  // Dispose existing chart instances BEFORE clearing reactive data (prevents detached-DOM blank charts)
  disposeCharts()
  points.value = []
  futuresFlow.value = null
  spotFlow.value = null
  loading.value = true
  try {
    const [histRes, flowRes] = await Promise.allSettled([
      api.fundingHistory(sym, hours),
      api.takerFlow(sym, hours),
    ])
    if (seq !== loadSeq) return
    if (histRes.status === 'fulfilled') {
      points.value = Array.isArray(histRes.value.items) ? histRes.value.items : []
    }
    if (flowRes.status === 'fulfilled') {
      flowInterval.value = flowRes.value.interval || (hours <= 48 ? '5m' : '15m')
      futuresFlow.value = flowRes.value.futures
      spotFlow.value = flowRes.value.spot
    }
  } finally {
    if (seq === loadSeq) {
      loading.value = false
    }
  }
  if (seq !== loadSeq || !props.show || props.symbol !== sym) return
  await nextTick()
  renderCharts()
}

function switchRange(hours: 48 | 168): void {
  if (rangeHours.value === hours) return
  rangeHours.value = hours
  if (props.show && props.symbol) {
    void loadAll(props.symbol, hours)
  }
}

watch(
  () => [props.show, props.symbol] as const,
  ([visible, sym]) => {
    if (visible && sym) {
      void loadAll(sym, rangeHours.value)
    } else if (!visible) {
      disposeCharts()
    }
  },
)

watch(
  () => themeStore.theme,
  () => {
    if (rateChart || priceChart || futuresFlowChart || spotFlowChart) {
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
  <n-modal
    :show="show"
    preset="card"
    class="symbol-detail-modal"
    :bordered="false"
    @update:show="(val: boolean) => emit('update:show', val)"
    @after-leave="disposeCharts"
  >
    <template #header>
      <div class="modal-header-bar">
        <div class="modal-title-group">
          <span class="modal-title-text">{{ symbol }} {{ rangeLabel }}详情</span>
          <span class="modal-zoom-hint">四图时间轴同步 · 支持鼠标滚轮缩放</span>
        </div>
        <div class="range-pills">
          <button
            type="button"
            class="range-pill"
            :class="{ active: rangeHours === 48 }"
            @click="switchRange(48)"
          >
            48 小时
          </button>
          <button
            type="button"
            class="range-pill"
            :class="{ active: rangeHours === 168 }"
            @click="switchRange(168)"
          >
            7 天
          </button>
        </div>
      </div>
    </template>

    <n-spin :show="loading">
      <div class="modal-charts">
        <!-- 1. 资金费率 -->
        <div class="chart-block">
          <div class="chart-block-header">
            <div class="chart-block-title">
              <span class="chart-dot chart-dot--rate" />
              <span>资金费率 (%)</span>
            </div>
            <span class="chart-meta">每 2 分钟快照</span>
          </div>
          <div ref="rateChartEl" class="chart-canvas" />
        </div>

        <!-- 2. 标记价格 -->
        <div class="chart-block">
          <div class="chart-block-header">
            <div class="chart-block-title">
              <span class="chart-dot chart-dot--price" />
              <span>标记价格 (USDT)</span>
            </div>
            <span class="chart-meta">每 2 分钟快照</span>
          </div>
          <div v-if="hasPricePoints" ref="priceChartEl" class="chart-canvas" />
          <div v-else-if="loading" class="chart-canvas" />
          <div v-else class="price-empty-tip">
            暂无历史价格记录（每 2 分钟自动采集标记价格并绘制曲线）
          </div>
        </div>

        <!-- 3. 币安合约主动买卖（样式 A：红绿双向净流入柱） -->
        <div class="chart-block">
          <div class="chart-block-header">
            <div class="chart-block-title">
              <span class="chart-dot chart-dot--futures" />
              <span>币安合约 · 主动买卖（{{ intervalLabel }}净流入）</span>
            </div>
            <div v-if="hasFuturesFlow && futuresFlow" class="flow-summary tabular">
              <span>买 <b class="pos-val">{{ formatUsdCompact(futuresFlow.summary.buy) }}</b></span>
              <span>卖 <b class="neg-val">{{ formatUsdCompact(futuresFlow.summary.sell) }}</b></span>
              <span>
                净
                <b :class="futuresFlow.summary.net >= 0 ? 'pos-val' : 'neg-val'">
                  {{ formatUsdCompact(futuresFlow.summary.net, true) }}
                </b>
              </span>
            </div>
          </div>
          <div v-if="hasFuturesFlow" ref="futuresFlowChartEl" class="chart-canvas" />
          <div v-else-if="loading" class="chart-canvas" />
          <div v-else class="price-empty-tip">
            {{ futuresFlow?.error || futuresFlow?.reason || '暂无合约主动买卖数据' }}
          </div>
        </div>

        <!-- 4. 币安现货主动买卖（样式 A：红绿双向净流入柱） -->
        <div class="chart-block">
          <div class="chart-block-header">
            <div class="chart-block-title">
              <span class="chart-dot chart-dot--spot" />
              <span>币安现货 · 主动买卖（{{ intervalLabel }}净流入）</span>
            </div>
            <div v-if="hasSpotFlow && spotFlow" class="flow-summary tabular">
              <span>买 <b class="pos-val">{{ formatUsdCompact(spotFlow.summary.buy) }}</b></span>
              <span>卖 <b class="neg-val">{{ formatUsdCompact(spotFlow.summary.sell) }}</b></span>
              <span>
                净
                <b :class="spotFlow.summary.net >= 0 ? 'pos-val' : 'neg-val'">
                  {{ formatUsdCompact(spotFlow.summary.net, true) }}
                </b>
              </span>
            </div>
          </div>
          <div v-if="hasSpotFlow" ref="spotFlowChartEl" class="chart-canvas" />
          <div v-else-if="loading" class="chart-canvas" />
          <div v-else class="price-empty-tip">
            {{ spotFlow?.reason || spotFlow?.error || '币安现货无此交易对或暂无数据' }}
          </div>
        </div>
      </div>
    </n-spin>
  </n-modal>
</template>

<style scoped>
.symbol-detail-modal {
  width: min(1180px, 94vw);
  max-height: 92vh;
}

.modal-header-bar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  width: 100%;
  padding-right: 12px;
  flex-wrap: wrap;
}

.modal-title-group {
  display: inline-flex;
  align-items: baseline;
  gap: 10px;
  flex-wrap: wrap;
}

.modal-title-text {
  font-size: 16px;
  font-weight: 600;
  color: var(--text-1);
}

.modal-zoom-hint {
  font-size: 12px;
  color: var(--text-2);
}

.range-pills {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  padding: 2px;
  border-radius: 999px;
  background: rgba(148, 163, 184, 0.14);
}

.range-pill {
  border: none;
  background: transparent;
  color: var(--text-2);
  font-size: 12px;
  font-weight: 500;
  padding: 4px 12px;
  border-radius: 999px;
  cursor: pointer;
  transition: all 0.15s ease;
}

.range-pill.active {
  background: #2563eb;
  color: #ffffff;
}

.modal-charts {
  display: flex;
  flex-direction: column;
  gap: 12px;
  max-height: calc(88vh - 80px);
  overflow-y: auto;
  padding-right: 2px;
}

.chart-block {
  display: flex;
  flex-direction: column;
  gap: 2px;
}

.chart-canvas {
  height: 155px;
  width: 100%;
}

.chart-block-header {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  flex-wrap: wrap;
}

.chart-block-title {
  display: inline-flex;
  align-items: center;
  gap: 7px;
  font-size: 13px;
  font-weight: 600;
  color: var(--text-1);
}

.chart-meta {
  font-size: 11px;
  color: var(--text-2);
}

.flow-summary {
  display: inline-flex;
  align-items: center;
  gap: 12px;
  font-size: 12px;
  color: var(--text-2);
}

.tabular {
  font-variant-numeric: tabular-nums;
}

.pos-val {
  color: #16a34a;
}

.neg-val {
  color: #ef4444;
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

.chart-dot--futures {
  background: #16a34a;
}

.chart-dot--spot {
  background: #6366f1;
}

.price-empty-tip {
  height: 92px;
  display: flex;
  align-items: center;
  justify-content: center;
  font-size: 13px;
  color: var(--text-2);
  border: 1px dashed var(--glass-border);
  border-radius: 12px;
}
</style>
