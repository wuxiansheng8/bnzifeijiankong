<script setup lang="ts">
import { ref, reactive, computed, onMounted, onUnmounted } from 'vue'
import { NButton } from 'naive-ui'
import GlassCard from '@/components/GlassCard.vue'
import Countdown from '@/components/Countdown.vue'
import SymbolHistoryDrawer from '@/components/SymbolHistoryDrawer.vue'
import AiAnalysisModal from '@/components/AiAnalysisModal.vue'
import { useFavoritesStore } from '@/stores/favorites'
import { useMarketStore } from '@/stores/market'
import type { RateItem, TriggeredItem } from '@/api/http'

const marketStore = useMarketStore()
const favoritesStore = useFavoritesStore()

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

  return [...filtered].sort((a, b) => {
    const aFav = favoritesStore.isFavorite(a.symbol) ? 1 : 0
    const bFav = favoritesStore.isFavorite(b.symbol) ? 1 : 0
    if (aFav !== bFav) return bFav - aFav
    return rateSortOrder.value === 'asc' ? a.rate - b.rate : b.rate - a.rate
  })
})

const visibleRows = computed<RateItem[]>(() => {
  const list = activeFullRows.value
  return showAll[activeTab.value] ? list : list.slice(0, DEFAULT_VISIBLE_ROWS)
})

const drawerOpen = ref<boolean>(false)
const activeSymbol = ref<string>('')
const aiModalOpen = ref<boolean>(false)
const aiSymbol = ref<string>('')
let refreshTimer: number | null = null

function openDrawer(symbol: string): void {
  activeSymbol.value = symbol
  drawerOpen.value = true
}

function openAiModal(symbol: string): void {
  aiSymbol.value = symbol
  aiModalOpen.value = true
}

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

onMounted(() => {
  void marketStore.fetchOverview()
  refreshTimer = window.setInterval(() => {
    void marketStore.fetchOverview()
  }, 30000)
})

onUnmounted(() => {
  if (refreshTimer !== null) {
    clearInterval(refreshTimer)
    refreshTimer = null
  }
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
          <span class="align-right col-ai">AI</span>
        </div>

        <div v-if="visibleRows.length === 0" class="table-empty">
          {{ searchQuery.trim() ? `未找到匹配 "${searchQuery.trim()}" 的交易对` : '暂无数据' }}
        </div>

        <div
          v-for="item in visibleRows"
          :key="item.symbol"
          class="rate-row"
          :class="{ 'is-favorite': favoritesStore.isFavorite(item.symbol) }"
          @click="openDrawer(item.symbol)"
        >
          <span class="symbol-with-star">
            <button
              type="button"
              class="star-btn"
              :class="{ active: favoritesStore.isFavorite(item.symbol) }"
              :title="favoritesStore.isFavorite(item.symbol) ? '取消置顶收藏' : '星标置顶（资费监控与价格异动同步）'"
              :aria-label="favoritesStore.isFavorite(item.symbol) ? `取消收藏 ${item.symbol}` : `收藏 ${item.symbol}`"
              @click.stop="favoritesStore.toggle(item.symbol)"
            >
              {{ favoritesStore.isFavorite(item.symbol) ? '★' : '☆' }}
            </button>
            <span class="mono-bold">{{ item.symbol }}</span>
          </span>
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
          <span class="align-right col-ai">
            <button
              type="button"
              class="ai-row-btn"
              title="调用 AI 联网分析异动原因与六大所量价"
              @click.stop="openAiModal(item.symbol)"
            >
              AI
            </button>
          </span>
        </div>
      </div>

      <div v-if="activeFullRows.length > DEFAULT_VISIBLE_ROWS" class="expand-bar">
        <n-button text size="small" @click="showAll[activeTab] = !showAll[activeTab]">
          {{ showAll[activeTab] ? '收起' : `展开全部 (${activeFullRows.length})` }}
        </n-button>
      </div>
    </GlassCard>

    <SymbolHistoryDrawer v-model:show="drawerOpen" :symbol="activeSymbol" />
    <AiAnalysisModal v-model:show="aiModalOpen" :symbol="aiSymbol" />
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
  grid-template-columns: 1.5fr 1fr 0.6fr 1fr 1fr 0.7fr 46px;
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

.rate-row.is-favorite {
  background: rgba(245, 158, 11, 0.09);
}

.rate-row.is-favorite:hover {
  background: rgba(245, 158, 11, 0.16);
}

.symbol-with-star {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  min-width: 0;
}

.star-btn {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 20px;
  height: 20px;
  padding: 0;
  border: none;
  border-radius: 4px;
  background: transparent;
  color: var(--text-2);
  font-size: 14px;
  line-height: 1;
  cursor: pointer;
  flex-shrink: 0;
  opacity: 0.65;
  transition: color 0.15s ease, opacity 0.15s ease, transform 0.15s ease;
}

.star-btn:hover {
  opacity: 1;
  color: #f59e0b;
  transform: scale(1.12);
}

.star-btn.active {
  opacity: 1;
  color: #f59e0b;
}

.interval-muted {
  color: var(--text-2);
  font-size: 12.5px;
}

@media (max-width: 768px) {
  .rate-head,
  .rate-row {
    grid-template-columns: 1.3fr 0.9fr 1fr 0.9fr 42px;
    gap: 6px;
    padding: 7px 6px;
  }

  .col-interval,
  .col-dir {
    display: none;
  }
}

.ai-row-btn {
  padding: 2px 8px;
  border-radius: 6px;
  border: 1px solid rgba(99, 102, 241, 0.35);
  background: rgba(99, 102, 241, 0.08);
  color: #4f46e5;
  font-size: 11px;
  font-weight: 700;
  cursor: pointer;
  transition: all 0.15s ease;
}

.ai-row-btn:hover {
  background: linear-gradient(135deg, #2563eb, #7c3aed);
  border-color: transparent;
  color: #ffffff;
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
