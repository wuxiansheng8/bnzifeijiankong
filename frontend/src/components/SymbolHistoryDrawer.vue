<script setup lang="ts">
import { ref, computed, watch, nextTick, onMounted, onUnmounted } from 'vue'
import { NModal, NSpin } from 'naive-ui'
import * as echarts from 'echarts/core'
import { BarChart, CandlestickChart, LineChart } from 'echarts/charts'
import {
  AxisPointerComponent,
  DataZoomComponent,
  GridComponent,
  MarkLineComponent,
  MarkPointComponent,
  TooltipComponent,
} from 'echarts/components'
import { CanvasRenderer } from 'echarts/renderers'
import type { EChartsType, EChartsCoreOption } from 'echarts/core'
import { useThemeStore } from '@/stores/theme'
import { usePositionsStore } from '@/stores/positions'
import AiAnalysisModal from '@/components/AiAnalysisModal.vue'
import {
  api,
  type FundingHistoryPoint,
  type TakerFlowPoint,
  type TakerFlowSection,
} from '@/api/http'

echarts.use([
  LineChart,
  BarChart,
  CandlestickChart,
  GridComponent,
  TooltipComponent,
  AxisPointerComponent,
  DataZoomComponent,
  MarkLineComponent,
  MarkPointComponent,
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
const positionsStore = usePositionsStore()

const rangeHours = ref<48 | 168>(48)
const aiModalOpen = ref<boolean>(false)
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

const hasFuturesKlines = computed<boolean>(() =>
  Boolean(
    futuresFlow.value?.available &&
      futuresFlow.value.items.some(
        (it) =>
          typeof it.o === 'number' &&
          typeof it.h === 'number' &&
          typeof it.l === 'number' &&
          typeof it.c === 'number',
      ),
  ),
)

const hasPriceChart = computed<boolean>(() => hasFuturesKlines.value || hasPricePoints.value)

const symbolPositions = computed<Array<{ entryPrice: number; isLong: boolean; label: string }>>(() => {
  const sym = (props.symbol || '').trim().toUpperCase()
  if (!sym) return []
  const list: Array<{ entryPrice: number; isLong: boolean; label: string }> = []
  for (const acc of positionsStore.accounts) {
    for (const pos of acc.positions) {
      if (pos.symbol.toUpperCase() !== sym || pos.position_amt === 0 || pos.entry_price <= 0) continue
      const isLong =
        pos.position_side === 'LONG' ? true : pos.position_side === 'SHORT' ? false : pos.position_amt > 0
      list.push({
        entryPrice: pos.entry_price,
        isLong,
        label: positionsStore.accounts.length > 1 ? `${acc.label}开仓` : '开仓均价',
      })
    }
  }
  return list
})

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

function buildSharedDataZoom(filterMode: 'weakFilter' | 'none' = 'weakFilter'): Record<string, unknown>[] {
  // Default focus on ~96 candles (8h out of 48h, or 24h out of 168h) so candlesticks look crisp & bold like Binance
  const defaultStart = rangeHours.value === 48 ? 83.33 : 85.71
  return [
    {
      type: 'inside',
      xAxisIndex: 0,
      filterMode,
      start: defaultStart,
      end: 100,
      zoomOnMouseWheel: true,
      moveOnMouseMove: true,
    },
  ]
}

function buildKlineChartOption(
  items: TakerFlowPoint[],
  minTs: number,
  maxTs: number,
): EChartsCoreOption {
  const isDark = themeStore.theme === 'dark'
  const textColor = isDark ? '#e6edff' : '#16203a'
  const splitLineColor = isDark ? 'rgba(255,255,255,.08)' : 'rgba(0,0,0,.08)'
  const tooltipBg = isDark ? 'rgba(15, 23, 42, 0.94)' : 'rgba(255, 255, 255, 0.96)'
  const tooltipBorder = isDark ? 'rgba(255,255,255,0.16)' : 'rgba(15,23,42,0.12)'

  // ECharts time-axis candlestick format: [ts, open, close, low, high]
  const klineData: Array<[number, number, number, number, number]> = []
  let highPt: { ts: number; val: number } | null = null
  let lowPt: { ts: number; val: number } | null = null
  for (const it of items) {
    if (
      typeof it.o !== 'number' ||
      typeof it.h !== 'number' ||
      typeof it.l !== 'number' ||
      typeof it.c !== 'number'
    ) {
      continue
    }
    const ts = toMs(it.ts)
    klineData.push([ts, it.o, it.c, it.l, it.h])
    if (!highPt || it.h > highPt.val) highPt = { ts, val: it.h }
    if (!lowPt || it.l < lowPt.val) lowPt = { ts, val: it.l }
  }

  const lastClose = klineData.length > 0 ? klineData[klineData.length - 1][2] : null

  const markPointData: Array<Record<string, unknown>> = []
  if (highPt) {
    const hVal = highPt.val
    markPointData.push({
      coord: [highPt.ts, hVal],
      value: formatPriceAxis(hVal),
      symbol: 'circle',
      symbolSize: 5,
      itemStyle: { color: '#16a34a' },
      label: {
        show: true,
        position: 'top',
        distance: 4,
        color: textColor,
        fontSize: 10,
        fontWeight: 600,
        formatter: () => formatPriceAxis(hVal),
      },
    })
  }
  if (lowPt) {
    const lVal = lowPt.val
    markPointData.push({
      coord: [lowPt.ts, lVal],
      value: formatPriceAxis(lVal),
      symbol: 'circle',
      symbolSize: 5,
      itemStyle: { color: '#ef4444' },
      label: {
        show: true,
        position: 'bottom',
        distance: 4,
        color: textColor,
        fontSize: 10,
        fontWeight: 600,
        formatter: () => formatPriceAxis(lVal),
      },
    })
  }

  const markLineData: Array<Record<string, unknown>> = []
  if (lastClose !== null) {
    markLineData.push({
      yAxis: lastClose,
      lineStyle: { color: isDark ? '#94a3b8' : '#64748b', type: 'dashed', width: 1 },
      label: {
        show: true,
        position: 'end',
        formatter: () => formatPriceAxis(lastClose),
        color: '#ffffff',
        backgroundColor: isDark ? '#475569' : '#334155',
        padding: [2, 5],
        borderRadius: 3,
        fontSize: 10,
      },
    })
  }
  for (const pos of symbolPositions.value) {
    const lineColor = pos.isLong ? '#16a34a' : '#ef4444'
    markLineData.push({
      yAxis: pos.entryPrice,
      lineStyle: { color: lineColor, type: 'dashed', width: 1.2 },
      label: {
        show: true,
        position: 'insideStartTop',
        formatter: () => `${pos.label} ${formatPriceAxis(pos.entryPrice)}`,
        color: '#ffffff',
        backgroundColor: lineColor,
        padding: [2, 6],
        borderRadius: 3,
        fontSize: 10,
      },
    })
  }

  return {
    animation: false,
    backgroundColor: 'transparent',
    textStyle: { color: textColor },
    dataZoom: buildSharedDataZoom('weakFilter'),
    tooltip: {
      trigger: 'axis',
      axisPointer: { type: 'line', lineStyle: { type: 'dashed' } },
      backgroundColor: tooltipBg,
      borderColor: tooltipBorder,
      textStyle: { color: textColor, fontSize: 12 },
      formatter: (params: unknown) => {
        const list = Array.isArray(params) ? params : [params]
        const first = list[0] as { value?: [number, number, number, number, number] } | undefined
        const v = first?.value
        if (!v || v.length < 5) return ''
        const [ts, o, c, l, h] = v
        const pct = o > 0 ? ((c - o) / o) * 100 : 0
        const color = c >= o ? '#16a34a' : '#ef4444'
        const sign = pct > 0 ? '+' : ''
        return [
          `<div style="font-weight:600;margin-bottom:4px">${formatTimeLabel(ts)} · 合约 K 线</div>`,
          `<div>开 <b>${formatPriceAxis(o)}</b> &nbsp; 高 <b style="color:#16a34a">${formatPriceAxis(h)}</b></div>`,
          `<div>低 <b style="color:#ef4444">${formatPriceAxis(l)}</b> &nbsp; 收 <b style="color:${color}">${formatPriceAxis(c)}</b></div>`,
          `<div>涨跌：<b style="color:${color}">${sign}${pct.toFixed(2)}%</b></div>`,
        ].join('')
      },
    },
    grid: { left: 68, right: 64, top: 18, bottom: 24 },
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
        name: '合约 K 线',
        type: 'candlestick',
        data: klineData,
        barMaxWidth: 12,
        itemStyle: {
          color: '#16a34a',
          color0: '#ef4444',
          borderColor: '#16a34a',
          borderColor0: '#ef4444',
        },
        markPoint: {
          silent: true,
          data: markPointData,
        },
        markLine: {
          silent: true,
          symbol: ['none', 'none'],
          data: markLineData,
        },
      },
    ],
  }
}

function buildNetFlowOption(
  items: TakerFlowPoint[],
  titleName: string,
  minTs: number,
  maxTs: number,
  cvdColor: string,
): EChartsCoreOption {
  const isDark = themeStore.theme === 'dark'
  const textColor = isDark ? '#e6edff' : '#16203a'
  const splitLineColor = isDark ? 'rgba(255,255,255,.08)' : 'rgba(0,0,0,.08)'
  const tooltipBg = isDark ? 'rgba(15, 23, 42, 0.94)' : 'rgba(255, 255, 255, 0.96)'
  const tooltipBorder = isDark ? 'rgba(255,255,255,0.16)' : 'rgba(15,23,42,0.12)'

  let runningCvd = 0
  const barData: Array<Record<string, unknown>> = []
  const cvdData: Array<[number, number]> = []

  for (const it of items) {
    const ts = toMs(it.ts)
    runningCvd += it.net
    const cvdRounded = Math.round(runningCvd * 100) / 100
    barData.push({
      value: [ts, it.net],
      buy: it.buy,
      sell: it.sell,
      net: it.net,
      cvd: cvdRounded,
      ts,
      itemStyle: {
        color: it.net >= 0 ? '#16a34a' : '#ef4444',
        borderRadius: it.net >= 0 ? [2, 2, 0, 0] : [0, 0, 2, 2],
      },
    })
    cvdData.push([ts, cvdRounded])
  }

  return {
    animation: false,
    backgroundColor: 'transparent',
    textStyle: { color: textColor },
    dataZoom: buildSharedDataZoom('weakFilter'),
    tooltip: {
      trigger: 'axis',
      axisPointer: { type: 'line', lineStyle: { type: 'dashed' } },
      backgroundColor: tooltipBg,
      borderColor: tooltipBorder,
      textStyle: { color: textColor, fontSize: 12 },
      formatter: (params: unknown) => {
        const list = Array.isArray(params) ? params : [params]
        const barEntry = list.find(
          (p) => (p as { seriesType?: string }).seriesType === 'bar',
        ) as { data?: { ts: number; buy: number; sell: number; net: number; cvd: number } } | undefined
        const item = barEntry?.data
        if (!item) return ''
        const total = item.buy + item.sell
        const buyRatio = total > 0 ? ((item.buy / total) * 100).toFixed(1) : '0.0'
        const netColor = item.net >= 0 ? '#16a34a' : '#ef4444'
        const cvdColorText = item.cvd >= 0 ? '#16a34a' : '#ef4444'
        return [
          `<div style="font-weight:600;margin-bottom:4px">${formatTimeLabel(item.ts)} · ${titleName}</div>`,
          `<div>主动买入：<b style="color:#16a34a">${formatUsdCompact(item.buy)}</b>（${buyRatio}%）</div>`,
          `<div>主动卖出：<b style="color:#ef4444">${formatUsdCompact(item.sell)}</b></div>`,
          `<div>单根净流入：<b style="color:${netColor}">${formatUsdCompact(item.net, true)}</b></div>`,
          `<div>累计趋势(CVD)：<b style="color:${cvdColorText}">${formatUsdCompact(item.cvd, true)}</b></div>`,
        ].join('')
      },
    },
    grid: { left: 68, right: 64, top: 14, bottom: 24 },
    xAxis: buildSharedTimeXAxis(minTs, maxTs, textColor, splitLineColor),
    yAxis: [
      {
        type: 'value',
        axisLabel: {
          color: textColor,
          fontSize: 11,
          formatter: (val: number) => formatUsdCompact(val, true),
        },
        splitLine: { lineStyle: { color: splitLineColor } },
      },
      {
        type: 'value',
        position: 'right',
        scale: true,
        axisLabel: {
          color: cvdColor,
          fontSize: 10,
          formatter: (val: number) => formatUsdCompact(val, true),
        },
        splitLine: { show: false },
      },
    ],
    series: [
      {
        name: titleName,
        type: 'bar',
        yAxisIndex: 0,
        barMaxWidth: 10,
        data: barData,
      },
      {
        name: '累计净流入(CVD)',
        type: 'line',
        yAxisIndex: 1,
        smooth: false,
        showSymbol: false,
        lineStyle: { width: 1.8, color: cvdColor },
        itemStyle: { color: cvdColor },
        data: cvdData,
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
    grid: { left: 68, right: 64, top: 12, bottom: 24 },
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
    grid: { left: 68, right: 64, top: 12, bottom: 24 },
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
  if (priceChart) {
    if (hasFuturesKlines.value && futuresFlow.value?.items.length) {
      entries.push({
        chart: priceChart,
        tsList: futuresFlow.value.items.map((it) => toMs(it.ts)),
        maxGapMs: Math.round(flowStepMs * 1.5),
      })
    } else if (lineTsList.length > 0) {
      entries.push({ chart: priceChart, tsList: lineTsList, maxGapMs: 15 * 60_000 })
    }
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

  if (priceChartEl.value && hasPriceChart.value) {
    priceChart = initOrReuseChart(priceChart, priceChartEl.value)
    if (hasFuturesKlines.value && futuresFlow.value) {
      priceChart.setOption(
        buildKlineChartOption(futuresFlow.value.items, minTs, maxTs),
        true,
      )
    } else {
      priceChart.setOption(priceOption, true)
    }
  } else if (priceChart) {
    priceChart.dispose()
    priceChart = null
  }

  if (futuresFlowChartEl.value && hasFuturesFlow.value && futuresFlow.value) {
    futuresFlowChart = initOrReuseChart(futuresFlowChart, futuresFlowChartEl.value)
    futuresFlowChart.setOption(
      buildNetFlowOption(futuresFlow.value.items, '合约净流入', minTs, maxTs, '#3b82f6'),
      true,
    )
  } else if (futuresFlowChart) {
    futuresFlowChart.dispose()
    futuresFlowChart = null
  }

  if (spotFlowChartEl.value && hasSpotFlow.value && spotFlow.value) {
    spotFlowChart = initOrReuseChart(spotFlowChart, spotFlowChartEl.value)
    spotFlowChart.setOption(
      buildNetFlowOption(spotFlow.value.items, '现货净流入', minTs, maxTs, '#8b5cf6'),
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
          <span class="modal-zoom-hint">
            四图同步 · 默认聚焦近 {{ rangeHours === 48 ? '8 小时' : '24 小时' }}，滚轮可缩放全区间
          </span>
        </div>
        <div class="header-actions-group">
          <button
            type="button"
            class="ai-header-btn"
            title="调用 AI 联网分析异动原因与六大所每 30 分钟量价"
            @click="aiModalOpen = true"
          >
            AI 分析
          </button>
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
          <div ref="rateChartEl" class="chart-canvas chart-canvas--rate" />
        </div>

        <!-- 2. 合约 K 线（降级回退至本地标记价格折线） -->
        <div class="chart-block">
          <div class="chart-block-header">
            <div class="chart-block-title">
              <span class="chart-dot chart-dot--price" />
              <span>{{ hasFuturesKlines ? '合约 K 线 (USDT)' : '标记价格 (USDT)' }}</span>
            </div>
            <span class="chart-meta">
              {{ hasFuturesKlines ? `${intervalLabel} K 线` : '每 2 分钟快照' }}
            </span>
          </div>
          <div v-if="hasPriceChart" ref="priceChartEl" class="chart-canvas chart-canvas--kline" />
          <div v-else-if="loading" class="chart-canvas chart-canvas--kline" />
          <div v-else class="price-empty-tip">
            暂无历史价格记录
          </div>
        </div>

        <!-- 3. 币安合约主动买卖（红绿净流入柱 + 累计趋势线 CVD） -->
        <div class="chart-block">
          <div class="chart-block-header">
            <div class="chart-block-title">
              <span class="chart-dot chart-dot--futures" />
              <span>币安合约 · 主动买卖（{{ intervalLabel }}净流入 + 累计趋势）</span>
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
          <div v-if="hasFuturesFlow" ref="futuresFlowChartEl" class="chart-canvas chart-canvas--flow" />
          <div v-else-if="loading" class="chart-canvas chart-canvas--flow" />
          <div v-else class="price-empty-tip">
            {{ futuresFlow?.error || futuresFlow?.reason || '暂无合约主动买卖数据' }}
          </div>
        </div>

        <!-- 4. 币安现货主动买卖（红绿净流入柱 + 累计趋势线 CVD） -->
        <div class="chart-block">
          <div class="chart-block-header">
            <div class="chart-block-title">
              <span class="chart-dot chart-dot--spot" />
              <span>币安现货 · 主动买卖（{{ intervalLabel }}净流入 + 累计趋势）</span>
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
          <div v-if="hasSpotFlow" ref="spotFlowChartEl" class="chart-canvas chart-canvas--flow" />
          <div v-else-if="loading" class="chart-canvas chart-canvas--flow" />
          <div v-else class="price-empty-tip">
            {{ spotFlow?.reason || spotFlow?.error || '币安现货无此交易对或暂无数据' }}
          </div>
        </div>
      </div>
    </n-spin>
  </n-modal>
  <AiAnalysisModal v-model:show="aiModalOpen" :symbol="symbol" />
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

.header-actions-group {
  display: inline-flex;
  align-items: center;
  gap: 8px;
}

.ai-header-btn {
  border: 1px solid rgba(99, 102, 241, 0.4);
  background: rgba(99, 102, 241, 0.1);
  color: #4f46e5;
  font-size: 12px;
  font-weight: 600;
  padding: 4px 10px;
  border-radius: 999px;
  cursor: pointer;
  transition: all 0.15s ease;
}

.ai-header-btn:hover {
  background: linear-gradient(135deg, #2563eb, #7c3aed);
  border-color: transparent;
  color: #ffffff;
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
  width: 100%;
}

.chart-canvas--rate {
  height: 150px;
}

.chart-canvas--kline {
  height: 240px;
}

.chart-canvas--flow {
  height: 165px;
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
