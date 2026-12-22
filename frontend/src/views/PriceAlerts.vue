<script setup lang="ts">
import { ref, computed, watch, onMounted, onUnmounted } from 'vue'
import { NButton } from 'naive-ui'
import GlassCard from '@/components/GlassCard.vue'
import SymbolHistoryDrawer from '@/components/SymbolHistoryDrawer.vue'
import AiAnalysisModal from '@/components/AiAnalysisModal.vue'
import { useFavoritesStore } from '@/stores/favorites'
import {
  api,
  type PriceAlertConfig,
  type PriceDailyColumn,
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
const viewMode = ref<'rolling' | 'daily'>('rolling')
const dailyColumns = ref<PriceDailyColumn[]>([])
const FALLBACK_DAILY_COLUMNS: PriceDailyColumn[] = [
  { key: 'd0', label: '今日(08:00)', anchor_ts: 0 },
  { key: 'd1', label: '前1日', anchor_ts: 0 },
  { key: 'd2', label: '前2日', anchor_ts: 0 },
  { key: 'd3', label: '前3日', anchor_ts: 0 },
  { key: 'd4', label: '前4日', anchor_ts: 0 },
]
const displayDailyColumns = computed<PriceDailyColumn[]>(() =>
  dailyColumns.value.length > 0 ? dailyColumns.value : FALLBACK_DAILY_COLUMNS,
)
const dailySortIdx = ref<number>(0)
const searchQuery = ref<string>('')
const sortOrder = ref<'desc' | 'asc'>('desc') // desc=暴涨榜优先，asc=暴跌榜优先
const showAll = ref<boolean>(false)
const DEFAULT_VISIBLE = 50
const clearing = ref<boolean>(false)
let overviewReqSeq = 0

const activeWindow = computed<number>(() => selectedWindow.value ?? alertConfig.value.window_minutes)

const activeWindowLabel = computed<string>(() => {
  const m = activeWindow.value
  return m >= 60 && m % 60 === 0 ? `${m / 60}小时` : `${m}分钟`
})

const windowTabs = computed<{ minutes: number; label: string }[]>(() => {
  const presets = [5, 15, 30, 60, 240, 720, 1440]
  const set = new Set<number>(presets)
  const cfgWin = alertConfig.value.window_minutes
  if (cfgWin > 0) set.add(cfgWin)
  if (Array.isArray(alertConfig.value.rules)) {
    for (const r of alertConfig.value.rules) {
      if (r.mode === 'rolling' && r.window_minutes > 0) {
        set.add(r.window_minutes)
      }
    }
  }
  return Array.from(set)
    .sort((a, b) => a - b)
    .map((m) => ({
      minutes: m,
      label: m >= 60 && m % 60 === 0 ? `${m / 60}小时` : `${m}分钟`,
    }))
})

function formatRuleWindowText(mode: 'rolling' | 'daily', win: number): string {
  if (mode === 'daily' || win <= 0) return '今日(08:00)'
  return win >= 60 && win % 60 === 0 ? `${win / 60}小时` : `${win}分钟`
}

const activeAlertRules = computed(() => {
  if (!alertConfig.value.enabled) return []
  if (!Array.isArray(alertConfig.value.rules)) {
    const hasThr =
      alertConfig.value.up_threshold !== null || alertConfig.value.down_threshold !== null
    return hasThr
      ? [{ mode: 'rolling' as const, window_minutes: alertConfig.value.window_minutes }]
      : []
  }
  return alertConfig.value.rules.filter(
    (r) => r.enabled && (r.up_threshold !== null || r.down_threshold !== null),
  )
})

const isPriceAlertMonitoring = computed<boolean>(() => activeAlertRules.value.length > 0)

const configStatusText = computed<string>(() => {
  if (!alertConfig.value.enabled) return '价格告警未开启（可在全局设置启用）'
  if (activeAlertRules.value.length === 0) return '价格告警无生效规则（请检查规则开关与阈值）'
  const labels = activeAlertRules.value.map((r) => formatRuleWindowText(r.mode, r.window_minutes))
  return `监控中 · ${labels.join(' / ')}`
})

function itemSortMetric(item: PriceMarketItem): number | null {
  if (viewMode.value === 'daily') {
    const val = item.daily_changes?.[dailySortIdx.value]
    return typeof val === 'number' && Number.isFinite(val) ? val : null
  }
  return typeof item.change_pct === 'number' && Number.isFinite(item.change_pct)
    ? item.change_pct
    : null
}

const filteredItems = computed<PriceMarketItem[]>(() => {
  const q = searchQuery.value.trim().toUpperCase()
  const base = q
    ? marketItems.value.filter((item) => item.symbol.toUpperCase().includes(q))
    : marketItems.value

  return [...base].sort((a, b) => {
    const aFav = favoritesStore.isFavorite(a.symbol) ? 1 : 0
    const bFav = favoritesStore.isFavorite(b.symbol) ? 1 : 0
    if (aFav !== bFav) return bFav - aFav
    const av = itemSortMetric(a)
    const bv = itemSortMetric(b)
    if (av !== null && bv === null) return -1
    if (av === null && bv !== null) return 1
    if (av === null && bv === null) return a.symbol.localeCompare(b.symbol)
    return sortOrder.value === 'desc' ? (bv as number) - (av as number) : (av as number) - (bv as number)
  })
})

const visibleItems = computed<PriceMarketItem[]>(() =>
  showAll.value ? filteredItems.value : filteredItems.value.slice(0, DEFAULT_VISIBLE),
)

const drawerOpen = ref<boolean>(false)
const activeSymbol = ref<string>('')
const aiModalOpen = ref<boolean>(false)
const aiSymbol = ref<string>('')
const priceTableRef = ref<HTMLElement | null>(null)
let pollTimer: number | null = null

function scrollTableToTop(): void {
  if (priceTableRef.value) {
    priceTableRef.value.scrollTop = 0
  }
}

watch(searchQuery, () => {
  scrollTableToTop()
})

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
  scrollTableToTop()
}

function toggleDailySort(idx: number): void {
  if (dailySortIdx.value === idx) {
    sortOrder.value = sortOrder.value === 'desc' ? 'asc' : 'desc'
  } else {
    dailySortIdx.value = idx
    sortOrder.value = 'desc'
  }
  scrollTableToTop()
}

function selectWindow(minutes: number): void {
  viewMode.value = 'rolling'
  selectedWindow.value = minutes
  scrollTableToTop()
  void fetchOverview()
}

function selectDailyMode(): void {
  if (viewMode.value === 'daily') return
  viewMode.value = 'daily'
  dailySortIdx.value = 0
  sortOrder.value = 'desc'
  scrollTableToTop()
  void fetchOverview()
}

function formatPct(val: number | null | undefined, emptyText = '采集中'): string {
  if (typeof val !== 'number' || !Number.isFinite(val)) return emptyText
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
  const seq = ++overviewReqSeq
  const reqMode = viewMode.value
  const reqWin = selectedWindow.value ?? undefined
  try {
    const res = await api.priceAlertsOverview(reqWin, reqMode)
    if (seq !== overviewReqSeq) return
    triggered.value = Array.isArray(res.triggered) ? res.triggered : []
    marketItems.value = Array.isArray(res.items) ? res.items : []
    if (reqMode === 'daily') {
      dailyColumns.value = Array.isArray(res.daily_columns) ? res.daily_columns : []
    }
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
  await api.dismissPriceTriggered(item.symbol, item.direction, item.rule_key)
  triggered.value = triggered.value.filter(
    (x) =>
      !(
        x.symbol === item.symbol &&
        x.direction === item.direction &&
        (x.rule_key ?? `m${x.window_minutes}`) === (item.rule_key ?? `m${item.window_minutes}`)
      ),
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
          <span class="config-pill" :class="{ active: isPriceAlertMonitoring }">
            {{ configStatusText }}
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
          :key="`${item.symbol}-${item.direction}-${item.rule_key || item.window_minutes}`"
          class="triggered-row"
          @click="openDrawer(item.symbol)"
        >
          <span class="mono-bold">{{ item.symbol }}</span>
          <span class="num-cell" :class="pctClass(item.live_change_pct)">
            {{ formatPct(item.live_change_pct) }}
          </span>
          <span class="num-cell muted-cell">{{ item.window_label || (item.window_minutes <= 0 ? '今日(08:00)' : `${item.window_minutes}m`) }}</span>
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
              :aria-selected="viewMode === 'rolling' && activeWindow === tab.minutes"
              class="window-tab"
              :class="{ active: viewMode === 'rolling' && activeWindow === tab.minutes }"
              @click="selectWindow(tab.minutes)"
            >
              {{ tab.label }}
            </button>
            <button
              type="button"
              role="tab"
              :aria-selected="viewMode === 'daily'"
              class="window-tab window-tab--daily"
              :class="{ active: viewMode === 'daily' }"
              title="按每日北京时间 08:00 对比近 5 天各自相对前一日的涨跌幅"
              @click="selectDailyMode"
            >
              日线(5日)
            </button>
          </div>
        </div>
      </template>

      <div ref="priceTableRef" class="price-table">
        <!-- 1. 滚动时间窗口表头 -->
        <div v-if="viewMode === 'rolling'" class="price-head">
          <span>交易对</span>
          <button
            type="button"
            class="sort-head-btn align-right"
            :title="sortOrder === 'desc' ? '当前暴涨榜优先，点击切换暴跌榜优先' : '当前暴跌榜优先，点击切换暴涨榜优先'"
            @click="toggleSort"
          >
            <span>{{ activeWindowLabel }}涨跌幅</span>
            <span class="sort-indicator" aria-hidden="true">{{ sortOrder === 'desc' ? '↓' : '↑' }}</span>
          </button>
          <span class="align-right">当前标记价</span>
          <span class="align-right col-base">{{ activeWindowLabel }}前价</span>
          <span class="align-right col-rate">当前费率</span>
          <span class="align-right col-ai">AI</span>
        </div>

        <!-- 2. 日线(5日 · 08:00) 矩阵表头 -->
        <div v-else class="price-head price-head--daily">
          <span>交易对</span>
          <button
            v-for="(col, idx) in displayDailyColumns"
            :key="col.key"
            type="button"
            class="sort-head-btn align-right"
            :class="{ 'col-daily-old': idx >= 2, 'is-sorted': dailySortIdx === idx }"
            :title="`按 ${col.label} 涨跌幅排序`"
            @click="toggleDailySort(idx)"
          >
            <span>{{ col.label }}</span>
            <span v-if="dailySortIdx === idx" class="sort-indicator" aria-hidden="true">
              {{ sortOrder === 'desc' ? '↓' : '↑' }}
            </span>
          </button>
          <span class="align-right">当前标记价</span>
          <span class="align-right col-rate">当前费率</span>
          <span class="align-right col-ai">AI</span>
        </div>

        <div v-if="visibleItems.length === 0" class="table-empty">
          {{ searchQuery.trim() ? `未找到匹配 "${searchQuery.trim()}" 的交易对` : '暂无数据' }}
        </div>

        <!-- 滚动模式行 -->
        <template v-else-if="viewMode === 'rolling'">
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
                title="调用 AI 联网分析异动原因与七大所量价"
                @click.stop="openAiModal(item.symbol)"
              >
                AI
              </button>
            </span>
          </div>
        </template>

        <!-- 日线(5日 · 08:00) 矩阵行 -->
        <div v-else class="daily-rows-body">
          <!-- 整列贯通背景带：单一 DOM 覆盖首行至末行，彻底消除逐格断开 -->
          <div class="daily-col-backdrop" aria-hidden="true">
            <span />
            <span
              v-for="(col, idx) in displayDailyColumns"
              :key="`bg-${col.key}`"
              :class="{ 'col-daily-old': idx >= 2, 'is-sorted-col': dailySortIdx === idx }"
            />
            <span />
            <span class="col-rate" />
            <span class="col-ai" />
          </div>

          <div
            v-for="item in visibleItems"
            :key="item.symbol"
            class="price-row price-row--daily"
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
            <span
              v-for="(col, idx) in displayDailyColumns"
              :key="col.key"
              class="num-cell daily-pct-cell align-right"
              :class="[pctClass(item.daily_changes?.[idx]), { 'col-daily-old': idx >= 2 }]"
            >
              {{ formatPct(item.daily_changes?.[idx], '—') }}
            </span>
            <span class="num-cell align-right">{{ formatPrice(item.mark) }}</span>
            <span class="num-cell align-right col-rate muted-cell">{{ item.rate.toFixed(4) }}%</span>
            <span class="align-right col-ai">
              <button
                type="button"
                class="ai-row-btn"
                title="调用 AI 联网分析异动原因与七大所量价"
                @click.stop="openAiModal(item.symbol)"
              >
                AI
              </button>
            </span>
          </div>
        </div>
      </div>

      <div v-if="filteredItems.length > DEFAULT_VISIBLE" class="expand-bar">
        <n-button text size="small" @click="showAll = !showAll">
          {{ showAll ? '收起' : `展开全部 (${filteredItems.length})` }}
        </n-button>
      </div>
    </GlassCard>

    <SymbolHistoryDrawer v-model:show="drawerOpen" :symbol="activeSymbol" />
    <AiAnalysisModal
      v-model:show="aiModalOpen"
      :symbol="aiSymbol"
      :window-minutes="viewMode === 'rolling' && activeWindow <= 60 ? activeWindow : 60"
    />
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
  grid-template-columns: 1.2fr 0.9fr 0.85fr 1.6fr 0.55fr 1.1fr 28px;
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

.price-head--daily,
.price-row--daily,
.daily-col-backdrop {
  grid-template-columns: 1.35fr 0.95fr 0.78fr 0.78fr 0.78fr 0.78fr 0.95fr 0.75fr 44px;
  gap: 8px;
}

.daily-rows-body {
  position: relative;
  display: flex;
  flex-direction: column;
  gap: 2px;
}

.daily-col-backdrop {
  position: absolute;
  top: -6px;
  bottom: 0;
  left: 0;
  right: 0;
  display: grid;
  padding: 0 10px;
  pointer-events: none;
  z-index: 0;
}

.daily-col-backdrop .is-sorted-col {
  background: var(--sort-col-bg);
  border-radius: 0 0 8px 8px;
}

.price-row--daily {
  position: relative;
  z-index: 1;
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
  border-radius: 7px;
  background: transparent;
  color: inherit;
  font: inherit;
  cursor: pointer;
  transition: color 0.15s ease, background-color 0.15s ease;
}

.price-head--daily .sort-head-btn {
  padding: 3px 6px;
}

.sort-head-btn:hover {
  color: var(--text-1);
}

.sort-head-btn.is-sorted {
  color: var(--sort-active-fg);
  font-weight: 700;
  background: var(--sort-active-bg);
}

.daily-pct-cell {
  padding: 2px 6px;
}

.sort-indicator {
  font-size: 12px;
  font-weight: 700;
  color: var(--sort-active-fg);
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

  .price-head--daily,
  .price-row--daily,
  .daily-col-backdrop {
    grid-template-columns: 1.2fr 0.9fr 0.8fr 0.85fr 40px;
  }

  .col-base,
  .col-rate,
  .col-daily-old {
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
