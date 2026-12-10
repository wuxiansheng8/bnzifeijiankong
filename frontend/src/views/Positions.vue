<!-- 涨跌配色统一约定：正/多 = #16a34a（绿），负/空 = #ef4444（红） -->
<template>
  <div class="positions-page">
    <!-- 顶部 4 个核心指标卡 -->
    <section class="stats-grid">
      <StatCard
        label="总权益"
        :value="formatUsd(positionsStore.totalEquity)"
        unit="USDT"
      />
      <StatCard
        label="可用余额"
        :value="formatUsd(positionsStore.totalAvailable)"
        unit="USDT"
      />
      <StatCard
        label="总持仓价值"
        :value="formatUsd(positionsStore.totalNotional)"
        unit="USDT"
      />
      <StatCard
        label="总浮盈亏"
        :value="formatSignedUsd(positionsStore.totalUnrealized)"
        unit="USDT"
        :trend="unrealizedTrend"
        :color="pnlColor(positionsStore.totalUnrealized)"
      />
    </section>

    <!-- 账户切换器 + 同步时间条 + 手动刷新 -->
    <GlassCard title="账户视图">
      <template #extra>
        <div class="sync-bar">
          <span class="sync-time tabular">最近同步 {{ syncText }}</span>
          <n-button
            size="small"
            type="primary"
            ghost
            :loading="refreshing"
            @click="handleManualRefresh"
          >
            刷新
          </n-button>
        </div>
      </template>

      <n-radio-group
        v-model:value="selectedAccountId"
        size="small"
        class="account-radio-group"
      >
        <n-radio-button value="all">
          <span class="account-option">全部账户</span>
        </n-radio-button>
        <n-radio-button
          v-for="acc in positionsStore.accounts"
          :key="acc.id"
          :value="acc.id"
        >
          <span class="account-option">
            <span class="status-dot" aria-hidden="true" />
            <span>{{ acc.label }}</span>
          </span>
        </n-radio-button>
      </n-radio-group>
    </GlassCard>

    <!-- 当前持仓表 -->
    <GlassCard title="当前持仓">
      <template #extra>
        <span class="count-badge tabular">{{ filteredPositions.length }} 笔</span>
      </template>

      <div v-if="filteredPositions.length === 0" class="empty-state">
        当前无持仓
      </div>
      <div v-else class="table-wrap">
        <table class="data-table">
          <thead>
            <tr>
              <th>账户</th>
              <th>交易对</th>
              <th>方向</th>
              <th>模式</th>
              <th class="num">数量</th>
              <th class="num">开仓均价</th>
              <th class="num">标记价</th>
              <th class="num">强平价</th>
              <th class="num">距强平</th>
              <th class="num">杠杆</th>
              <th class="num">持仓价值</th>
              <th class="num">占用保证金</th>
              <th class="num">浮盈亏</th>
            </tr>
          </thead>
          <tbody>
            <tr
              v-for="row in filteredPositions"
              :key="`${row.accountId}-${row.position.symbol}-${row.position.position_side}`"
            >
              <td>{{ row.accountLabel }}</td>
              <td class="symbol-cell">{{ row.position.symbol }}</td>
              <td>
                <span
                  class="side-tag"
                  :style="{ color: directionInfo(row.position).color }"
                >
                  {{ directionInfo(row.position).label }}
                </span>
              </td>
              <td>{{ marginTypeLabel(row.position.margin_type) }}</td>
              <td class="num tabular">{{ formatNumber(Math.abs(row.position.position_amt), 4) }}</td>
              <td class="num tabular">{{ formatPrice(row.position.entry_price) }}</td>
              <td class="num tabular">{{ formatPrice(row.position.mark_price) }}</td>
              <td class="num tabular">
                {{
                  row.position.liquidation_price && row.position.liquidation_price > 0
                    ? formatPrice(row.position.liquidation_price)
                    : '—'
                }}
              </td>
              <td
                class="num tabular"
                :class="{ 'liq-danger': row.liqDistance !== null && row.liqDistance < 10 }"
              >
                {{ row.liqDistance !== null ? `${row.liqDistance.toFixed(2)}%` : '—' }}
              </td>
              <td class="num tabular">{{ row.position.leverage }}x</td>
              <td class="num tabular">{{ formatUsd(Math.abs(row.position.notional)) }}</td>
              <td class="num tabular">
                <span>{{ formatUsd(calcUsedMargin(row.position)) }}</span>
                <span class="est-note">估算</span>
              </td>
              <td
                class="num tabular pnl-cell"
                :style="{ color: pnlColor(row.position.unrealized_pnl) }"
              >
                {{ formatSignedUsd(row.position.unrealized_pnl) }}
              </td>
            </tr>
          </tbody>
        </table>
      </div>
    </GlassCard>

    <!-- 账户近期操作表 -->
    <GlassCard title="账户近期操作">
      <template #extra>
        <span class="count-badge tabular">{{ trades.length }} 条</span>
      </template>

      <div v-if="tradesLoading && trades.length === 0" class="empty-state">
        加载中...
      </div>
      <div v-else-if="trades.length === 0" class="empty-state">
        暂无近期操作
      </div>
      <div v-else class="table-wrap">
        <table class="data-table">
          <thead>
            <tr>
              <th>时间</th>
              <th>账户</th>
              <th>交易对</th>
              <th>操作</th>
              <th class="num">数量</th>
              <th class="num">成交价</th>
              <th class="num">已实现盈亏</th>
            </tr>
          </thead>
          <tbody>
            <tr
              v-for="(trade, idx) in trades"
              :key="`${trade.trade_time}-${trade.symbol}-${trade.side}-${idx}`"
            >
              <td class="tabular">{{ formatTime(trade.trade_time) }}</td>
              <td>{{ resolveTradeAccountLabel(trade) }}</td>
              <td class="symbol-cell">{{ trade.symbol }}</td>
              <td>
                <span
                  class="side-tag"
                  :style="{ color: tradeActionInfo(trade).color }"
                >
                  {{ tradeActionInfo(trade).label }}
                </span>
              </td>
              <td class="num tabular">{{ formatNumber(trade.qty, 4) }}</td>
              <td class="num tabular">{{ formatPrice(trade.price) }}</td>
              <td
                class="num tabular pnl-cell"
                :style="{ color: pnlColor(trade.realized_pnl) }"
              >
                {{ formatSignedUsd(trade.realized_pnl) }}
              </td>
            </tr>
          </tbody>
        </table>
      </div>
    </GlassCard>
  </div>
</template>

<script setup lang="ts">
import { computed, onMounted, onUnmounted, ref, watch } from 'vue'
import { NButton, NRadioButton, NRadioGroup } from 'naive-ui'
import GlassCard from '@/components/GlassCard.vue'
import StatCard from '@/components/StatCard.vue'
import { api, type PositionItem, type TradeItem } from '@/api/http'
import { usePositionsStore } from '@/stores/positions'

const COLOR_POS = '#16a34a'
const COLOR_NEG = '#ef4444'

interface TradeRow extends TradeItem {
  account_id?: string
  account_label?: string
}

interface PositionTableRow {
  accountId: string
  accountLabel: string
  position: PositionItem
  liqDistance: number | null
}

const positionsStore = usePositionsStore()

const selectedAccountId = ref<string>('all')
const trades = ref<TradeRow[]>([])
const tradesLoading = ref<boolean>(false)
const refreshing = ref<boolean>(false)

let pollTimer: ReturnType<typeof setInterval> | null = null

const syncText = computed<string>(() => {
  const ts = positionsStore.updatedAt
  if (!ts || ts <= 0) return '—'
  const ms = ts < 1e12 ? ts * 1000 : ts
  return new Date(ms).toLocaleString('zh-CN', {
    timeZone: 'Asia/Shanghai',
    hour12: false,
  })
})

const unrealizedTrend = computed<'up' | 'down' | 'flat'>(() => {
  if (positionsStore.totalUnrealized > 0) return 'up'
  if (positionsStore.totalUnrealized < 0) return 'down'
  return 'flat'
})

const accountLabelMap = computed<Map<string, string>>(() => {
  const map = new Map<string, string>()
  for (const acc of positionsStore.accounts) {
    map.set(acc.id, acc.label)
  }
  return map
})

function isLongPosition(pos: PositionItem): boolean {
  if (pos.position_side === 'LONG') return true
  if (pos.position_side === 'SHORT') return false
  return pos.position_amt >= 0
}

function calcLiqDistance(pos: PositionItem): number | null {
  if (pos.liquidation_price === null || pos.liquidation_price <= 0 || pos.mark_price <= 0) {
    return null
  }
  if (isLongPosition(pos)) {
    return ((pos.mark_price - pos.liquidation_price) / pos.mark_price) * 100
  }
  return ((pos.liquidation_price - pos.mark_price) / pos.mark_price) * 100
}

const filteredPositions = computed<PositionTableRow[]>(() => {
  const rows: PositionTableRow[] = []
  for (const acc of positionsStore.accounts) {
    if (selectedAccountId.value !== 'all' && acc.id !== selectedAccountId.value) {
      continue
    }
    for (const pos of acc.positions) {
      rows.push({
        accountId: acc.id,
        accountLabel: acc.label,
        position: pos,
        liqDistance: calcLiqDistance(pos),
      })
    }
  }
  return rows
})

function directionInfo(pos: PositionItem): { label: string; color: string } {
  if (pos.position_side === 'LONG') {
    return { label: '多', color: COLOR_POS }
  }
  if (pos.position_side === 'SHORT') {
    return { label: '空', color: COLOR_NEG }
  }
  return pos.position_amt >= 0
    ? { label: '多', color: COLOR_POS }
    : { label: '空', color: COLOR_NEG }
}

function marginTypeLabel(marginType: string): string {
  const normalized = marginType.toLowerCase()
  if (normalized === 'cross') return '全仓'
  if (normalized === 'isolated') return '逐仓'
  return marginType
}

function calcUsedMargin(pos: PositionItem): number {
  if (pos.margin_type.toLowerCase() === 'isolated') {
    return pos.isolated_wallet
  }
  if (pos.leverage <= 0) return 0
  return Math.abs(pos.notional) / pos.leverage
}

function pnlColor(value: number): string | undefined {
  if (value > 0) return COLOR_POS
  if (value < 0) return COLOR_NEG
  return undefined
}

function formatUsd(value: number): string {
  return value.toLocaleString('en-US', {
    minimumFractionDigits: 2,
    maximumFractionDigits: 2,
  })
}

function formatSignedUsd(value: number): string {
  const absFormatted = Math.abs(value).toLocaleString('en-US', {
    minimumFractionDigits: 2,
    maximumFractionDigits: 2,
  })
  if (value > 0) return `+${absFormatted}`
  if (value < 0) return `-${absFormatted}`
  return absFormatted
}

function formatNumber(value: number, maxDecimals: number): string {
  return value.toLocaleString('en-US', {
    minimumFractionDigits: 0,
    maximumFractionDigits: maxDecimals,
  })
}

function formatPrice(value: number): string {
  if (value >= 1000) return formatNumber(value, 2)
  if (value >= 1) return formatNumber(value, 4)
  return formatNumber(value, 6)
}

function formatTime(ts: number): string {
  if (!ts || ts <= 0) return '—'
  const ms = ts < 1e12 ? ts * 1000 : ts
  return new Date(ms).toLocaleString('zh-CN', {
    timeZone: 'Asia/Shanghai',
    hour12: false,
  })
}

function resolveTradeAccountLabel(trade: TradeRow): string {
  if (trade.account_label) return trade.account_label
  if (trade.account_id) {
    return accountLabelMap.value.get(trade.account_id) ?? trade.account_id
  }
  if (selectedAccountId.value !== 'all') {
    return accountLabelMap.value.get(selectedAccountId.value) ?? selectedAccountId.value
  }
  return '—'
}

function tradeActionInfo(trade: TradeItem): { label: string; color: string } {
  const side = trade.side.toUpperCase()
  const posSide = trade.position_side.toUpperCase()

  if (posSide === 'BOTH') {
    return side === 'BUY'
      ? { label: '开多/平空', color: COLOR_POS }
      : { label: '平多/开空', color: COLOR_NEG }
  }
  if (side === 'BUY' && posSide === 'LONG') {
    return { label: '开多', color: COLOR_POS }
  }
  if (side === 'BUY' && posSide === 'SHORT') {
    return { label: '平空', color: COLOR_POS }
  }
  if (side === 'SELL' && posSide === 'LONG') {
    return { label: '平多', color: COLOR_NEG }
  }
  if (side === 'SELL' && posSide === 'SHORT') {
    return { label: '开空', color: COLOR_NEG }
  }
  return { label: `${side} ${posSide}`, color: side === 'BUY' ? COLOR_POS : COLOR_NEG }
}

async function fetchTrades(): Promise<void> {
  tradesLoading.value = true
  try {
    const accountId = selectedAccountId.value === 'all' ? undefined : selectedAccountId.value
    const res = await api.trades(accountId, 50)
    trades.value = (res.items ?? []) as TradeRow[]
  } catch {
    trades.value = []
  } finally {
    tradesLoading.value = false
  }
}

async function safeFetchPositions(): Promise<void> {
  try {
    await positionsStore.fetchPositions()
  } catch {
    // 轮询失败时保持当前数据，等待下一次轮询恢复
  }
}

async function handleManualRefresh(): Promise<void> {
  if (refreshing.value) return
  refreshing.value = true
  try {
    await Promise.all([safeFetchPositions(), fetchTrades()])
  } finally {
    refreshing.value = false
  }
}

watch(selectedAccountId, () => {
  void fetchTrades()
})

onMounted(() => {
  void safeFetchPositions()
  void fetchTrades()
  pollTimer = setInterval(() => {
    void safeFetchPositions()
  }, 3000)
})

onUnmounted(() => {
  if (pollTimer !== null) {
    clearInterval(pollTimer)
    pollTimer = null
  }
})
</script>

<style scoped>
.positions-page {
  display: flex;
  flex-direction: column;
  gap: 16px;
}

.stats-grid {
  display: grid;
  grid-template-columns: repeat(4, minmax(0, 1fr));
  gap: 14px;
}

@media (max-width: 1199px) {
  .stats-grid {
    grid-template-columns: repeat(2, minmax(0, 1fr));
  }
}

@media (max-width: 699px) {
  .stats-grid {
    grid-template-columns: minmax(0, 1fr);
  }
}

.sync-bar {
  display: flex;
  align-items: center;
  gap: 12px;
  flex-wrap: wrap;
}

.sync-time {
  font-size: 12px;
  color: var(--text-2);
}

.account-radio-group {
  display: flex;
  flex-wrap: wrap;
}

.account-option {
  display: inline-flex;
  align-items: center;
  gap: 6px;
}

.status-dot {
  width: 7px;
  height: 7px;
  border-radius: 50%;
  background: #16a34a;
  box-shadow: 0 0 6px rgba(22, 163, 74, 0.7);
  flex-shrink: 0;
}

.count-badge {
  font-size: 12px;
  color: var(--text-2);
}

.empty-state {
  padding: 28px 12px;
  text-align: center;
  color: var(--text-2);
  font-size: 14px;
}

.table-wrap {
  width: 100%;
  overflow-x: auto;
}

.data-table {
  width: 100%;
  border-collapse: collapse;
  font-size: 13px;
  white-space: nowrap;
}

.data-table th,
.data-table td {
  padding: 10px 12px;
  text-align: left;
  border-bottom: 1px solid rgba(148, 163, 184, 0.16);
}

.data-table th {
  font-weight: 600;
  color: var(--text-2);
  font-size: 12px;
}

.data-table tbody tr:last-child td {
  border-bottom: none;
}

.data-table tbody tr:hover {
  background: rgba(148, 163, 184, 0.08);
}

.data-table th.num,
.data-table td.num {
  text-align: right;
}

.tabular {
  font-variant-numeric: tabular-nums;
}

.symbol-cell {
  font-weight: 600;
}

.side-tag {
  font-weight: 600;
}

.liq-danger {
  color: #ef4444;
  font-weight: 700;
}

.est-note {
  margin-left: 4px;
  font-size: 11px;
  color: var(--text-2);
}

.pnl-cell {
  font-weight: 600;
}
</style>
