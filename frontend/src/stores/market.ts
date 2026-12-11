import { defineStore } from 'pinia'
import { ref, computed } from 'vue'
import { api } from '@/api/http'
import type { RateItem, TriggeredItem } from '@/api/http'

export interface MarketStatus {
  funding_ws: string
  stale: boolean
}

export const useMarketStore = defineStore('market', () => {
  const rates = ref<Record<string, RateItem>>({})
  const status = ref<MarketStatus>({ funding_ws: 'connecting', stale: false })
  const lastTs = ref<number>(0)
  const triggered = ref<TriggeredItem[]>([])
  const negThreshold = ref<number>(-2)
  const posThreshold = ref<number | null>(null)

  function applyRates(items: RateItem[]): void {
    for (const item of items) {
      rates.value[item.symbol] = item
    }
    lastTs.value = Date.now()
  }

  function replaceRates(items: RateItem[]): void {
    const next: Record<string, RateItem> = {}
    for (const item of items) {
      next[item.symbol] = item
    }
    rates.value = next
    lastTs.value = Date.now()
  }

  function setStatus(s: MarketStatus): void {
    status.value = s
  }

  async function fetchOverview(): Promise<void> {
    const ov = await api.overview()
    if (Array.isArray(ov.triggered)) {
      triggered.value = ov.triggered
    }
    if (ov.status && typeof ov.status === 'object') {
      const s = ov.status as unknown as { funding_ws?: unknown; stale?: unknown }
      status.value = {
        funding_ws: typeof s.funding_ws === 'string' ? s.funding_ws : status.value.funding_ws,
        stale: typeof s.stale === 'boolean' ? s.stale : status.value.stale,
      }
    }
    if (ov.byInterval) {
      const all: RateItem[] = []
      for (const list of Object.values(ov.byInterval)) {
        if (Array.isArray(list)) {
          all.push(...list)
        }
      }
      // 全量替换而非增量合并，确保已下架或非白名单合约同步从前端清除
      replaceRates(all)
    }

    try {
      const raw = (await api.settings()) as unknown as Record<string, unknown>
      const neg = raw.neg_threshold ?? raw.negThreshold
      const pos = raw.pos_threshold ?? raw.posThreshold
      if (typeof neg === 'number') {
        negThreshold.value = neg
      }
      if (pos === null || typeof pos === 'number') {
        posThreshold.value = pos
      }
    } catch {
      // ignore settings fetch error
    }
  }

  async function dismissTriggered(item: TriggeredItem): Promise<void> {
    await api.dismissTriggered(item.symbol, item.kind, item.funding_time)
    triggered.value = triggered.value.filter(
      (x) =>
        !(
          x.symbol === item.symbol &&
          (item.kind === undefined || x.kind === item.kind) &&
          (item.funding_time === undefined || x.funding_time === item.funding_time)
        ),
    )
  }

  async function clearTriggered(): Promise<void> {
    await api.clearTriggered()
    triggered.value = []
  }

  function setThresholds(neg: number, pos: number | null): void {
    negThreshold.value = neg
    posThreshold.value = pos
  }

  const allRates = computed<RateItem[]>(() => {
    return Object.values(rates.value).sort((a, b) => a.rate - b.rate)
  })

  const totalCount = computed<number>(() => allRates.value.length)

  const byInterval = (iv: 1 | 4 | 8): RateItem[] => {
    return Object.values(rates.value)
      .filter((item) => item.interval_hours === iv)
      .sort((a, b) => a.rate - b.rate)
  }

  const triggeredCount = computed<number>(() => triggered.value.length)

  const intervalCount = (iv: 1 | 4 | 8): number => byInterval(iv).length

  return {
    rates,
    status,
    lastTs,
    triggered,
    negThreshold,
    posThreshold,
    applyRates,
    replaceRates,
    setStatus,
    fetchOverview,
    dismissTriggered,
    clearTriggered,
    setThresholds,
    allRates,
    totalCount,
    byInterval,
    triggeredCount,
    intervalCount,
  }
})
