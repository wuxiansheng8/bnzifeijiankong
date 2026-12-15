<script setup lang="ts">
import { ref, computed, onMounted, onUnmounted } from 'vue'
import { NButton } from 'naive-ui'
import GlassCard from '@/components/GlassCard.vue'
import SymbolHistoryDrawer from '@/components/SymbolHistoryDrawer.vue'
import AiAnalysisModal from '@/components/AiAnalysisModal.vue'
import { useFavoritesStore } from '@/stores/favorites'
import {
  api,
  type PriceAlertConfig,
  type PriceMarketItem,
  type PriceTriggeredItem,
} from '@/api/http'

const favoritesStore = useFavoritesStore()

const triggered = ref<PriceTriggeredItem[]>([])
const marketItems = ref<PriceMarketItem[]>([])
const alertConfig = ref<PriceAlertConfig>({
  enabled: false,
  window_minutes: 30,
  up_threshold: 30,
  down_threshold: -30,
  cooldown_minutes: 5,
})

const selectedWindow = ref<number | null>(null)
const searchQuery = ref<string>('')
const sortOrder = ref<'desc' | 'asc'>('desc') // desc=暴涨榜优先，asc=暴跌榜优先
const showAll = ref<boolean>(false)
const DEFAULT_VISIBLE = 50
const clearing = ref<boolean>(false)

const activeWindow = computed<number>(() => selectedWindow.value ?? alertConfig.value.window_minutes)

const windowTabs = computed<{ minutes: number; label: string }[]>(() => {
  const presets = [5, 15, 30, 60]
  const cfgWin = alertConfig.value.window_minutes
  const set = new Set<number>(presets)
  if (cfgWin > 0) set.add(cfgWin)
  return Array.from(set)
    .sort((a, b) => a - b)
    .map((m) => ({
      minutes: m,
      label: m >= 60 && m % 60 === 0 ? `${m / 60} 小时` : `${m} 分钟`,
    }))
})

const filteredItems = computed<PriceMarketItem[]>(() => {
  const q = searchQuery.value.trim().toUpperCase()
  const base = q
    ? marketItems.value.filter((item) => item.symbol.toUpperCase().includes(q))
    : marketItems.value

  return [...base].sort((a, b) => {
    const aFav = favoritesStore.isFavorite(a.symbol) ? 1 : 0
    const bFav = favoritesStore.isFavorite(b.symbol) ? 1 : 0
    if (aFav !== bFav) return bFav - aFav
    const aHas = typeof a.change_pct === 'number' && Number.isFinite(a.change_pct)
    const bHas = typeof b.change_pct === 'number' && Number.isFinite(b.change_pct)
    if (aHas && !bHas) return -1
    if (!aHas && bHas) return 1
    if (!aHas && !bHas) return a.symbol.localeCompare(b.symbol)
    const av = a.change_pct as number
    const bv = b.change_pct as number
    return sortOrder.value === 'desc' ? bv - av : av - bv
  })
})

const visibleItems = computed<PriceMarketItem[]>(() =>
  showAll.value ? filteredItems.value : filteredItems.value.slice(0, DEFAULT_VISIBLE),
)

const drawerOpen = ref<boolean>(false)
const activeSymbol = ref<string>('')
const aiModalOpen = ref<boolean>(false)
const aiSymbol = ref<string>('')
let pollTimer: number | null = null

function openDrawer(symbol: string): void {
  activeSymbol.value = symbol
  drawerOpen.value = true
}

function openAiModal(symbol: string): void {
  aiSymbol.value = symbol
  aiModalOpen.value = true
}

function toggleSort(): void {
  sortOrder.value = sortOrder.value === 'desc' ? 'asc' : 'desc'
}

function selectWindow(minutes: number): void {
  selectedWindow.value = minutes
  void fetchOverview()
}

function formatPct(val: number | null | undefined): string {
  if (typeof val !== 'number' || !Number.isFinite(val)) return '采集中'
  const sign = val > 0 ? '+' : ''
  return `${sign}${val.toFixed(2)}%`
}

function pctClass(val: number | null | undefined): string {
  if (typeof val !== 'number' || !Number.isFinite(val)) return 'pct-muted'
  if (val > 0) return 'pct-up'
  if (val < 0) return 'pct-down'
  return ''
}

function formatPrice(val: number | null | undefined): string {
  if (typeof val !== 'number' || !Number.isFinite(val) || val <= 0) return '-'
  return val.toLocaleString('en-US', { maximumFractionDigits: 6 })
}

function formatTime(ts: number): string {
  if (!ts) return '-'
  const d = new Date(ts)
  const pad = (n: number) => String(n).padStart(2, '0')
  return `${pad(d.getMonth() + 1)}-${pad(d.getDate())} ${pad(d.getHours())}:${pad(d.getMinutes())}:${pad(d.getSeconds())}`
}

async function fetchOverview(): Promise<void> {
  try {
    const res = await api.priceAlertsOverview(selectedWindow.value ?? undefined)
    triggered.value = Array.isArray(res.triggered) ? res.triggered : []
    marketItems.value = Array.isArray(res.items) ? res.items : []
    if (res.config) {
      alertConfig.value = res.config
    }
  } catch {
    // ignore transient poll error
  }
}

async function handleClearTriggered(): Promise<void> {
  if (clearing.value || triggered.value.length === 0) return
  clearing.value = true
  try {
    await api.clearPriceTriggered()
    triggered.value = []
  } finally {
    clearing.value = false
  }
}

async function handleDismissTriggered(item: PriceTriggeredItem): Promise<void> {
  await api.dismissPriceTriggered(item.symbol, item.direction)
  triggered.value = triggered.value.filter(
    (x) => !(x.symbol === item.symbol && x.direction === item.direction),
  )
}

onMounted(() => {
  void fetchOverview()
  pollTimer = window.setInterval(() => {
    void fetchOverview()
  }, 5000)
})

onUnmounted(() => {
  if (pollTimer !== null) {
    clearInterval(pollTimer)
    pollTimer = null
  }
})
</script>

<template>
  <div class="price-page">
    <!-- 卡片 1：已触发告警 -->
    <GlassCard title="已触发告警" class="triggered-card">
      <template #extra>
        <div class="triggered-extra">
          <span class="config-pill" :class="{ active: alertConfig.enabled }">
            {{ alertConfig.enabled ? `监控中 · ${alertConfig.window_minutes}分钟` : '价格告警未开启（可在全局设置启用）' }}
          </span>
          <button
            v-if="triggered.length > 0"
            type="button"
            class="clear-triggered-btn"
            :disabled="clearing"
            @click="handleClearTriggered"
          >
            {{ clearing ? '清空中...' : '清空' }}
          </button>
          <span class="alert-count-badge">{{ triggered.length }}</span>
        </div>
      </template>

      <div v-if="triggered.length === 0" class="empty-state">
        <div class="empty-icon" aria-hidden="true">🔔</div>
        <div class="empty-text">当前无价格异动告警</div>
      </div>

      <div v-else class="triggered-list">
        <div
          v-for="item in triggered"
          :key="`${item.symbol}-${item.direction}`"
          class="triggered-row"
          @click="openDrawer(item.symbol)"
        >
          <span class="mono-bold">{{ item.symbol }}</span>
          <span class="num-cell" :class="pctClass(item.live_change_pct)">
            {{ formatPct(item.live_change_pct) }}
          </span>
          <span class="num-cell muted-cell">{{ item.window_minutes }}m</span>
          <span class="num-cell price-range">
            {{ formatPrice(item.base_price) }} → {{ formatPrice(item.current_price) }}
          </span>
          <span class="dir-tag" :class="item.direction === 'up' ? 'dir-up' : 'dir-down'">
            {{ item.direction === 'up' ? '暴涨' : '暴跌' }}
          </span>
          <span class="num-cell muted-cell">{{ formatTime(item.fired_at) }}</span>
          <button
            type="button"
            class="dismiss-row-btn"
            title="从已触发告警中移除"
            aria-label="移除告警"
            @click.stop="handleDismissTriggered(item)"
          >
            ×
          </button>
        </div>
      </div>
    </GlassCard>

    <!-- 卡片 2：全市场价格异动排行 -->
    <GlassCard title="全市场价格异动" class="market-card">
      <template #extra>
        <div class="market-toolbar">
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
          <div class="window-tabs" role="tablist" aria-label="观察时间窗口">
            <button
              v-for="tab in windowTabs"
              :key="tab.minutes"
              type="button"
              role="tab"
              :aria-selected="activeWindow === tab.minutes"
              class="window-tab"
              :class="{ active: activeWindow === tab.minutes }"
              @click="selectWindow(tab.minutes)"
            >
              {{ tab.label }}
            </button>
          </div>
        </div>
      </template>

      <div class="price-table">
        <div class="price-head">
          <span>交易对</span>
          <button
            type="button"
            class="sort-head-btn align-right"
            :title="sortOrder === 'desc' ? '当前暴涨榜优先，点击切换暴跌榜优先' : '当前暴跌榜优先，点击切换暴涨榜优先'"
            @click="toggleSort"
          >
            <span>{{ activeWindow }}分钟涨跌幅</span>
            <span class="sort-indicator" aria-hidden="true">{{ sortOrder === 'desc' ? '↓' : '↑' }}</span>
          </button>
          <span class="align-right">当前标记价</span>
          <span class="align-right col-base">{{ activeWindow }}分钟前价</span>
          <span class="align-right col-rate">当前费率</span>
          <span class="align-right col-ai">AI</span>
        </div>

        <div v-if="visibleItems.length === 0" class="table-empty">
          {{ searchQuery.trim() ? `未找到匹配 "${searchQuery.trim()}" 的交易对` : '暂无数据' }}
        </div>

        <div
          v-for="item in visibleItems"
          :key="item.symbol"
          class="price-row"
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
          <span class="num-cell align-right" :class="pctClass(item.change_pct)">
            {{ formatPct(item.change_pct) }}
          </span>
          <span class="num-cell align-right">{{ formatPrice(item.mark) }}</span>
          <span class="num-cell align-right col-base muted-cell">{{ formatPrice(item.base_price) }}</span>
          <span class="num-cell align-right col-rate muted-cell">{{ item.rate.toFixed(4) }}%</span>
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

      <div v-if="filteredItems.length > DEFAULT_VISIBLE" class="expand-bar">
        <n-button text size="small" @click="showAll = !showAll">
          {{ showAll ? '收起' : `展开全部 (${filteredItems.length})` }}
        </n-button>
      </div>
    </GlassCard>

    <SymbolHistoryDrawer v-model:show="drawerOpen" :symbol="activeSymbol" />
    <AiAnalysisModal v-model:show="aiModalOpen" :symbol="aiSymbol" :window-minutes="activeWindow" />
  </div>
</template>

<style scoped>
.price-page {
  display: flex;
  flex-direction: column;
  gap: 14px;
}

.triggered-extra {
  display: inline-flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px;
}

.config-pill {
  font-size: 12px;
  padding: 3px 10px;
  border-radius: 999px;
  border: 1px solid var(--glass-border);
  color: var(--text-2);
}

.config-pill.active {
  color: #16a34a;
  border-color: rgba(22, 163, 74, 0.35);
  background: rgba(22, 163, 74, 0.08);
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
  padding: 26px 12px;
  gap: 8px;
}

.empty-icon {
  font-size: 30px;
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
  grid-template-columns: 1.2fr 0.9fr 0.55fr 1.6fr 0.6fr 1.1fr 28px;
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
}

.dismiss-row-btn:hover {
  color: #ef4444;
  background: rgba(239, 68, 68, 0.1);
  border-color: rgba(239, 68, 68, 0.35);
}

.dir-tag {
  font-size: 12px;
  font-weight: 700;
}

.dir-up {
  color: #16a34a;
}

.dir-down {
  color: #ef4444;
}

.market-toolbar {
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
  cursor: pointer;
}

.window-tabs {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
}

.window-tab {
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

.window-tab:hover {
  color: var(--text-1);
  background: rgba(91, 140, 255, 0.12);
}

.window-tab.active {
  background: #2563eb;
  border-color: #2563eb;
  color: #ffffff;
  font-weight: 600;
}

.price-table {
  display: flex;
  flex-direction: column;
  gap: 2px;
  max-height: clamp(320px, 52vh, 620px);
  overflow-y: auto;
  padding-right: 4px;
}

.price-head,
.price-row {
  display: grid;
  grid-template-columns: 1.5fr 1.1fr 1fr 1fr 0.9fr 46px;
  align-items: center;
  gap: 10px;
  padding: 8px 10px;
}

.price-head {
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

.price-row {
  font-size: 13.5px;
  border-radius: 8px;
  cursor: pointer;
  transition: background-color 0.16s ease;
}

.price-row:hover {
  background: rgba(148, 163, 184, 0.12);
}

.price-row.is-favorite {
  background: rgba(245, 158, 11, 0.09);
}

.price-row.is-favorite:hover {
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
}

.sort-head-btn:hover {
  color: var(--text-1);
}

.sort-indicator {
  font-size: 12px;
  font-weight: 700;
  color: #2563eb;
}

.mono-bold {
  font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
  font-weight: 700;
}

.num-cell {
  font-variant-numeric: tabular-nums;
}

.muted-cell {
  color: var(--text-2);
  font-size: 12.5px;
}

.pct-up {
  color: #16a34a;
  font-weight: 600;
}

.pct-down {
  color: #ef4444;
  font-weight: 600;
}

.pct-muted {
  color: var(--text-2);
  font-size: 12px;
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

@media (max-width: 768px) {
  .price-head,
  .price-row {
    grid-template-columns: 1.3fr 1fr 1fr 42px;
  }

  .col-base,
  .col-rate {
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
</style>
