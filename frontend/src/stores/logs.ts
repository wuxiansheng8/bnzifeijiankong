import { defineStore } from 'pinia'
import { ref } from 'vue'
import { api } from '@/api/http'
import type { LogItem } from '@/api/http'

export interface LogsFetchParams {
  level?: string
  module?: string
  q?: string
  limit?: number
}

export const useLogsStore = defineStore('logs', () => {
  const items = ref<LogItem[]>([])
  const paused = ref<boolean>(false)
  const total = ref<number>(0)
  const hasMore = ref<boolean>(false)

  function append(l: LogItem): void {
    if (paused.value) {
      return
    }
    items.value.unshift(l)
    if (items.value.length > 2000) {
      items.value.length = 2000
    }
  }

  async function fetchLogs(params?: LogsFetchParams): Promise<void> {
    const res = await api.logs({ limit: 200, ...params })
    items.value = [...res.items].sort((a, b) => b.ts - a.ts)
    total.value = res.total ?? 0
    const raw = res as unknown as { has_more?: boolean; hasMore?: boolean }
    hasMore.value = Boolean(raw.has_more ?? raw.hasMore ?? false)
  }

  async function loadMore(): Promise<void> {
    if (items.value.length === 0) {
      return
    }
    const before_ts = items.value[items.value.length - 1].ts
    const res = await api.logs({ before_ts, limit: 200 })
    const seen = new Set(items.value.map((it) => `${it.ts}\0${it.message}`))
    const incoming = [...res.items].sort((a, b) => b.ts - a.ts)
    for (const it of incoming) {
      const key = `${it.ts}\0${it.message}`
      if (!seen.has(key)) {
        seen.add(key)
        items.value.push(it)
      }
    }
    if (typeof res.total === 'number') {
      total.value = res.total
    }
    const raw = res as unknown as { has_more?: boolean; hasMore?: boolean }
    hasMore.value = Boolean(raw.has_more ?? raw.hasMore ?? false)
  }

  function setPaused(v: boolean): void {
    paused.value = v
  }

  return {
    items,
    paused,
    total,
    hasMore,
    append,
    fetchLogs,
    loadMore,
    setPaused,
  }
})
