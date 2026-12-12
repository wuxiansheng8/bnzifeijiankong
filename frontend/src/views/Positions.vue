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
              <th class="action-col">操作</th>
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
              <td class="action-col">
                <n-button
                  size="tiny"
                  type="error"
                  secondary
                  :loading="closingKey === rowKey(row)"
                  @click="openCloseModal(row)"
                >
                  市价平仓
                </n-button>
              </td>
            </tr>
          </tbody>
        </table>
      </div>
    </GlassCard>

    <!-- 市价平仓二次确认弹窗 -->
    <n-modal
      v-model:show="closeModalVisible"
      preset="card"
      title="确认市价平仓"
      class="close-modal"
      :mask-closable="!closingSubmitting"
      :closable="!closingSubmitting"
    >
      <div v-if="closeTarget" class="close-confirm-body">
        <div class="close-summary-grid">
          <div class="close-summary-item">
            <span class="close-label">账户</span>
            <span class="close-val">{{ closeTarget.accountLabel }}</span>
          </div>
          <div class="close-summary-item">
            <span class="close-label">交易对 / 方向</span>
            <span class="close-val">
              <strong>{{ closeTarget.position.symbol }}</strong>
              <span
                class="side-tag"
                :style="{ color: directionInfo(closeTarget.position).color, marginLeft: '6px' }"
              >
                {{ directionInfo(closeTarget.position).label }}
              </span>
            </span>
          </div>
          <div class="close-summary-item">
            <span class="close-label">平仓数量</span>
            <span class="close-val tabular">
              {{ formatNumber(Math.abs(closeTarget.position.position_amt), 4) }}
              （按币安实时持仓全平）
            </span>
          </div>
          <div class="close-summary-item">
            <span class="close-label">当前标记价</span>
            <span class="close-val tabular">{{ formatPrice(closeTarget.position.mark_price) }}</span>
          </div>
          <div class="close-summary-item">
            <span class="close-label">当前浮盈亏</span>
            <span
              class="close-val tabular pnl-cell"
              :style="{ color: pnlColor(closeTarget.position.unrealized_pnl) }"
            >
              {{ formatSignedUsd(closeTarget.position.unrealized_pnl) }} USDT
            </span>
          </div>
        </div>

        <n-alert
          v-if="!closeTarget.canTrade"
          type="error"
          :bordered="false"
          class="close-warn-alert"
        >
          该账户未检测到可用的合约交易权限，请先前往「全局设置」点击该账户的「检测」确认已开启合约且关闭提现。
        </n-alert>

        <div class="close-checkbox-row">
          <n-checkbox v-model:checked="cancelOpenOrders" :disabled="closingSubmitting || !closeTarget.canTrade">
            先撤销该交易对全部挂单（普通限价单 + 止盈/止损条件单）再平仓
          </n-checkbox>
        </div>
      </div>

      <template #footer>
        <div class="close-modal-footer">
          <n-button :disabled="closingSubmitting" @click="closeModalVisible = false">
            取消
          </n-button>
          <n-button
            type="error"
            :disabled="!closeTarget?.canTrade"
            :loading="closingSubmitting"
            @click="confirmClosePosition"
          >
            确认市价全平
          </n-button>
        </div>
      </template>
    </n-modal>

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
import { NAlert, NButton, NCheckbox, NModal, NRadioButton, NRadioGroup, useMessage } from 'naive-ui'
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
  canTrade: boolean
  position: PositionItem
  liqDistance: number | null
}

const positionsStore = usePositionsStore()
const message = useMessage()

const selectedAccountId = ref<string>('all')
const trades = ref<TradeRow[]>([])
const tradesLoading = ref<boolean>(false)
const refreshing = ref<boolean>(false)

// 市价平仓弹窗状态
const closeModalVisible = ref<boolean>(false)
const closeTarget = ref<PositionTableRow | null>(null)
const cancelOpenOrders = ref<boolean>(true)
const closingSubmitting = ref<boolean>(false)
const closingKey = ref<string | null>(null)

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
        canTrade: Boolean(acc.can_trade),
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

function rowKey(row: PositionTableRow): string {
  return `${row.accountId}-${row.position.symbol}-${row.position.position_side}`
}

function openCloseModal(row: PositionTableRow): void {
  closeTarget.value = row
  cancelOpenOrders.value = true
  closeModalVisible.value = true
}

function extractApiError(err: unknown, fallback: string): string {
  if (typeof err === 'object' && err !== null) {
    const maybe = err as { response?: { data?: { detail?: unknown; message?: unknown } }; message?: unknown }
    if (typeof maybe.response?.data?.detail === 'string' && maybe.response.data.detail.trim()) {
      return maybe.response.data.detail
    }
    if (typeof maybe.response?.data?.message === 'string' && maybe.response.data.message.trim()) {
      return maybe.response.data.message
    }
    if (typeof maybe.message === 'string' && maybe.message.trim()) {
      return maybe.message
    }
  }
  return fallback
}

async function confirmClosePosition(): Promise<void> {
  const target = closeTarget.value
  if (!target || closingSubmitting.value) return

  const key = rowKey(target)
  closingSubmitting.value = true
  closingKey.value = key
  try {
    const res = await api.closePosition({
      account_id: target.accountId,
      symbol: target.position.symbol,
      position_side: target.position.position_side || 'BOTH',
      cancel_open_orders: cancelOpenOrders.value,
    })
    closeModalVisible.value = false
    const priceText = res.avg_price > 0 ? ` @ ${formatPrice(res.avg_price)}` : ''
    const cancelText = res.cancelled_open_orders ? '（已先撤销该币挂单）' : ''
    if (res.partial) {
      message.warning(
        `部分平仓已成交 ${res.symbol} ${formatNumber(res.executed_qty, 4)}${priceText}：${res.partial_error || '请检查剩余持仓'}`,
      )
    } else {
      message.success(
        `已市价平仓 ${res.symbol} ${formatNumber(res.executed_qty, 4)}${priceText}${cancelText}`,
      )
    }
    if (res.cancel_warning) {
      message.warning(`撤单提示：${res.cancel_warning}`)
    }
    await Promise.all([safeFetchPositions(), fetchTrades()])
  } catch (err: unknown) {
    message.error(extractApiError(err, '市价平仓失败'))
  } finally {
    closingSubmitting.value = false
    closingKey.value = null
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

.data-table th.action-col,
.data-table td.action-col {
  text-align: center;
}

.close-modal {
  width: min(440px, 92vw);
}

.close-confirm-body {
  display: flex;
  flex-direction: column;
  gap: 14px;
}

.close-summary-grid {
  display: flex;
  flex-direction: column;
  gap: 8px;
  padding: 12px 14px;
  border-radius: 10px;
  background: rgba(148, 163, 184, 0.08);
}

.close-summary-item {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  font-size: 13px;
}

.close-label {
  color: var(--text-2);
}

.close-val {
  color: var(--text-1);
}

.close-warn-alert {
  font-size: 12px;
}

.close-checkbox-row {
  padding-top: 2px;
}

.close-modal-footer {
  display: flex;
  justify-content: flex-end;
  gap: 10px;
}
</style>
