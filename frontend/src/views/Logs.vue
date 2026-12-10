<template>
  <div class="logs-page">
    <GlassCard title="实时日志" padding="16px 20px">
      <template #extra>
        <n-button size="small" :loading="refreshing" @click="handleRefresh">
          ↻ 刷新
        </n-button>
      </template>

      <div class="toolbar">
        <n-select
          v-model:value="selectedLevel"
          :options="levelOptions"
          size="small"
          class="filter-select"
          placeholder="级别"
        />
        <n-select
          v-model:value="selectedModule"
          :options="moduleOptions"
          size="small"
          class="filter-select module-select"
          placeholder="模块"
        />
        <n-input
          v-model:value="searchInput"
          size="small"
          clearable
          class="search-input"
          placeholder="搜索消息…"
        />
        <n-button
          size="small"
          :type="store.paused ? 'primary' : 'default'"
          :secondary="!store.paused"
          :class="['latest-btn', { 'is-paused': store.paused }]"
          @click="scrollToLatest"
        >
          回到最新
        </n-button>
      </div>
    </GlassCard>

    <GlassCard padding="12px 16px">
      <div v-if="store.paused" class="paused-banner">
        <span>⏸ 已暂停自动跟随，新日志不再置顶</span>
        <n-button size="tiny" type="primary" @click="scrollToLatest">
          回到最新
        </n-button>
      </div>

      <div ref="scrollRef" class="log-scroll" @scroll="handleScroll">
        <div v-if="refreshing && filteredItems.length === 0" class="empty-state">
          <n-spin size="small" />
          <span>加载中</span>
        </div>

        <div v-else-if="filteredItems.length === 0" class="empty-state">
          暂无日志
        </div>

        <div v-else class="log-list">
          <div
            v-for="(item, index) in filteredItems"
            :key="getItemKey(item, index)"
            class="log-entry"
          >
            <div class="log-row">
              <span class="log-time">{{ formatTimestamp(item.ts) }}</span>
              <span
                class="log-level"
                :style="{ backgroundColor: levelColorMap[item.level] }"
              >
                {{ item.level }}
              </span>
              <span class="log-module">{{ item.module }}</span>
              <span class="log-message">{{ item.message }}</span>
              <button
                v-if="item.detail"
                type="button"
                class="detail-toggle"
                :aria-expanded="expandedKeys.has(getItemKey(item, index))"
                title="展开或收起详情"
                @click="toggleDetail(getItemKey(item, index))"
              >
                {{ expandedKeys.has(getItemKey(item, index)) ? '▾' : '▸' }}
              </button>
            </div>

            <pre
              v-if="item.detail && expandedKeys.has(getItemKey(item, index))"
              class="log-detail"
            >{{ item.detail }}</pre>
          </div>

          <div v-if="loadingMore" class="load-more-status">
            <n-spin size="small" />
            <span>加载更多日志</span>
          </div>
          <div v-else-if="!store.hasMore && filteredItems.length > 0" class="load-more-status">
            已加载全部 {{ store.total }} 条日志
          </div>
        </div>
      </div>
    </GlassCard>
  </div>
</template>

<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { NButton, NInput, NSelect, NSpin } from 'naive-ui'
import type { SelectOption } from 'naive-ui'
import GlassCard from '@/components/GlassCard.vue'
import { useLogsStore } from '@/stores/logs'
import type { LogItem } from '@/api/http'

type LevelFilter = 'ALL' | LogItem['level']

const store = useLogsStore()

const scrollRef = ref<HTMLElement | null>(null)
const selectedLevel = ref<LevelFilter>('ALL')
const selectedModule = ref<string>('ALL')
const searchInput = ref<string>('')
const debouncedQuery = ref<string>('')
const refreshing = ref<boolean>(false)
const loadingMore = ref<boolean>(false)
const expandedKeys = ref<Set<string>>(new Set())

let debounceTimer: ReturnType<typeof setTimeout> | null = null

const levelOptions: SelectOption[] = [
  { label: '全部级别', value: 'ALL' },
  { label: 'INFO', value: 'INFO' },
  { label: 'WARN', value: 'WARN' },
  { label: 'ERROR', value: 'ERROR' },
]

const levelColorMap: Record<LogItem['level'], string> = {
  INFO: '#3b82f6',
  WARN: '#f59e0b',
  ERROR: '#ef4444',
}

const moduleOptions = computed<SelectOption[]>(() => {
  const modules = Array.from(new Set(store.items.map((item) => item.module).filter(Boolean)))
  return [
    { label: '全部模块', value: 'ALL' },
    ...modules.map((mod) => ({ label: mod, value: mod })),
  ]
})

watch(searchInput, (val) => {
  if (debounceTimer !== null) {
    clearTimeout(debounceTimer)
  }
  debounceTimer = setTimeout(() => {
    debouncedQuery.value = val.trim().toLowerCase()
    debounceTimer = null
  }, 300)
})

const filteredItems = computed<LogItem[]>(() => {
  const level = selectedLevel.value
  const mod = selectedModule.value
  const q = debouncedQuery.value

  return store.items.filter((item) => {
    if (level !== 'ALL' && item.level !== level) {
      return false
    }
    if (mod !== 'ALL' && item.module !== mod) {
      return false
    }
    if (q !== '') {
      const msgMatch = item.message.toLowerCase().includes(q)
      const modMatch = item.module.toLowerCase().includes(q)
      if (!msgMatch && !modMatch) {
        return false
      }
    }
    return true
  })
})

function formatTimestamp(ts: number): string {
  const date = new Date(ts)
  const base = date.toLocaleString('zh-CN', {
    timeZone: 'Asia/Shanghai',
    hour12: false,
    year: 'numeric',
    month: '2-digit',
    day: '2-digit',
    hour: '2-digit',
    minute: '2-digit',
    second: '2-digit',
  })
  const ms = String(date.getMilliseconds()).padStart(3, '0')
  return `${base}.${ms}`
}

function getItemKey(item: LogItem, index: number): string {
  return `${item.ts}-${item.module}-${index}`
}

function toggleDetail(key: string): void {
  const next = new Set(expandedKeys.value)
  if (next.has(key)) {
    next.delete(key)
  } else {
    next.add(key)
  }
  expandedKeys.value = next
}

async function handleRefresh(): Promise<void> {
  if (refreshing.value) {
    return
  }
  refreshing.value = true
  try {
    await store.fetchLogs({ limit: 200 })
  } finally {
    refreshing.value = false
  }
}

function scrollToLatest(): void {
  if (scrollRef.value) {
    scrollRef.value.scrollTop = 0
  }
  store.setPaused(false)
}

async function handleScroll(e: Event): Promise<void> {
  const target = e.target as HTMLElement | null
  if (!target) {
    return
  }

  if (target.scrollTop > 40) {
    if (!store.paused) {
      store.setPaused(true)
    }
  } else if (store.paused) {
    store.setPaused(false)
  }

  const distanceToBottom = target.scrollHeight - target.scrollTop - target.clientHeight
  if (distanceToBottom < 60 && store.hasMore && !loadingMore.value) {
    loadingMore.value = true
    try {
      await store.loadMore()
    } finally {
      loadingMore.value = false
    }
  }
}

onMounted(() => {
  void handleRefresh()
})

onBeforeUnmount(() => {
  if (debounceTimer !== null) {
    clearTimeout(debounceTimer)
    debounceTimer = null
  }
})
</script>

<style scoped>
.logs-page {
  display: flex;
  flex-direction: column;
  gap: 16px;
}

.toolbar {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 12px;
}

.filter-select {
  width: 130px;
}

.module-select {
  width: 170px;
}

.search-input {
  flex: 1;
  min-width: 200px;
}

.latest-btn.is-paused {
  box-shadow: 0 0 12px rgba(59, 130, 246, 0.45);
}

.paused-banner {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  padding: 8px 12px;
  margin-bottom: 10px;
  border-radius: 10px;
  background: rgba(245, 158, 11, 0.16);
  border: 1px solid rgba(245, 158, 11, 0.38);
  color: var(--text-1);
  font-size: 13px;
}

.log-scroll {
  height: calc(100vh - 260px);
  overflow-y: auto;
  padding-right: 4px;
}

.empty-state {
  height: 100%;
  min-height: 180px;
  display: flex;
  align-items: center;
  justify-content: center;
  gap: 8px;
  color: var(--text-2);
  font-size: 14px;
}

.log-list {
  display: flex;
  flex-direction: column;
}

.log-entry {
  border-radius: 8px;
  transition: background-color 0.15s ease;
}

.log-entry:nth-child(even) {
  background: rgba(255, 255, 255, 0.03);
}

.log-entry:hover {
  background: rgba(255, 255, 255, 0.08);
}

.log-row {
  display: flex;
  align-items: baseline;
  gap: 10px;
  padding: 6px 10px;
  font-size: 13px;
  line-height: 1.5;
}

.log-time {
  flex-shrink: 0;
  color: var(--text-2);
  font-variant-numeric: tabular-nums;
  font-family: ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, monospace;
  font-size: 12px;
  white-space: nowrap;
}

.log-level {
  flex-shrink: 0;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  min-width: 48px;
  padding: 1px 8px;
  border-radius: 999px;
  color: #ffffff;
  font-size: 11px;
  font-weight: 600;
  letter-spacing: 0.03em;
  line-height: 1.4;
}

.log-module {
  flex-shrink: 0;
  min-width: 96px;
  max-width: 180px;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  color: var(--text-2);
  font-family: ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, monospace;
  font-size: 12px;
}

.log-message {
  flex: 1;
  min-width: 0;
  color: var(--text-1);
  word-break: break-word;
}

.detail-toggle {
  flex-shrink: 0;
  width: 22px;
  height: 22px;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  border: none;
  border-radius: 6px;
  background: transparent;
  color: var(--text-2);
  cursor: pointer;
  font-size: 12px;
  transition: background-color 0.15s ease, color 0.15s ease;
}

.detail-toggle:hover {
  background: rgba(255, 255, 255, 0.12);
  color: var(--text-1);
}

.log-detail {
  margin: 0 10px 8px 10px;
  padding: 10px 12px;
  border-radius: 8px;
  background: rgba(11, 16, 32, 0.72);
  border: 1px solid rgba(255, 255, 255, 0.12);
  color: #e2e8f0;
  font-family: ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, monospace;
  font-size: 12px;
  line-height: 1.5;
  white-space: pre-wrap;
  word-break: break-word;
  overflow-x: auto;
}

.load-more-status {
  display: flex;
  align-items: center;
  justify-content: center;
  gap: 8px;
  padding: 12px 0 4px;
  color: var(--text-2);
  font-size: 12px;
  font-variant-numeric: tabular-nums;
}
</style>
