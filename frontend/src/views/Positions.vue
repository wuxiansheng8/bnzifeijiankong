<!-- 涨跌配色统一约定：正/多 = #16a34a（绿），负/空 = #ef4444（红） -->
<template>
  <div class="positions-page">
    <!-- 顶部 4 个核心指标卡（跟随当前选中账户动态联动） -->
    <section class="stats-grid">
      <StatCard
        :label="selectedAccountId === 'all' ? '总权益' : '账户权益'"
        :value="formatUsd(displayEquity)"
        unit="USDT"
      />
      <StatCard
        label="可用余额"
        :value="formatUsd(displayAvailable)"
        unit="USDT"
      />
      <StatCard
        :label="selectedAccountId === 'all' ? '总持仓价值' : '持仓价值'"
        :value="formatUsd(displayNotional)"
        unit="USDT"
      />
      <StatCard
        :label="selectedAccountId === 'all' ? '总浮盈亏' : '账户浮盈亏'"
        :value="formatSignedUsd(displayUnrealized)"
        unit="USDT"
        :trend="unrealizedTrend"
        :color="pnlColor(displayUnrealized)"
      />
    </section>

    <!-- 账户切换器（分账户余额小卡） + 同步时间条 + 手动刷新 -->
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

      <div class="account-cards-grid" role="tablist" aria-label="账户视图切换">
        <button
          type="button"
          role="tab"
          :aria-selected="selectedAccountId === 'all'"
          class="account-card"
          :class="{ active: selectedAccountId === 'all' }"
          @click="selectedAccountId = 'all'"
        >
          <div class="account-card-head">
            <span class="account-card-name">全部账户</span>
            <span class="account-card-count tabular">{{ positionsStore.accounts.length }} 个</span>
          </div>
          <div class="account-card-metrics tabular">
            <span>权益 <b>{{ formatUsd(positionsStore.totalEquity) }}</b></span>
            <span>可用 <b>{{ formatUsd(positionsStore.totalAvailable) }}</b></span>
          </div>
        </button>

        <button
          v-for="acc in positionsStore.accounts"
          :key="acc.id"
          type="button"
          role="tab"
          :aria-selected="selectedAccountId === acc.id"
          class="account-card"
          :class="{ active: selectedAccountId === acc.id }"
          @click="selectedAccountId = acc.id"
        >
          <div class="account-card-head">
            <span class="account-option">
              <span
                class="status-dot"
                :class="{ 'status-dot--err': Boolean(acc.last_error) || isAccountStale(acc.last_sync_at) }"
                aria-hidden="true"
              />
              <span class="account-card-name">{{ acc.label }}</span>
            </span>
            <span
              class="account-card-pnl tabular"
              :style="{ color: pnlColor(acc.total_unrealized_profit) }"
            >
              {{ formatSignedUsd(acc.total_unrealized_profit) }}
            </span>
          </div>
          <div class="account-card-metrics tabular">
            <span>权益 <b>{{ formatUsd(acc.total_margin_balance) }}</b></span>
            <span>可用 <b>{{ formatUsd(acc.available_balance) }}</b></span>
          </div>
        </button>
      </div>

      <n-alert
        v-if="visibleAccountWarnings.length > 0"
        type="error"
        :bordered="false"
        class="account-sync-alert"
      >
        <div v-for="w in visibleAccountWarnings" :key="w">{{ w }}</div>
      </n-alert>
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
              <td class="symbol-cell">
                <button
                  type="button"
                  class="symbol-link"
                  title="点击查看资金费率、标记价与主动买卖详情"
                  @click="openSymbolHistory(row.position.symbol)"
                >
                  {{ row.position.symbol }}
                </button>
              </td>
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
                <div class="action-btns">
                  <n-button
                    size="tiny"
                    type="error"
                    secondary
                    :loading="closingKey === rowKey(row)"
                    @click="openCloseModal(row)"
                  >
                    市价平仓
                  </n-button>
                  <n-button
                    size="tiny"
                    type="info"
                    secondary
                    :loading="limitSubmittingKey === rowKey(row)"
                    @click="openLimitModal(row)"
                  >
                    限价平仓
                  </n-button>
                </div>
              </td>
            </tr>
          </tbody>
        </table>
      </div>
    </GlassCard>

    <!-- 当前挂单表 -->
    <GlassCard title="当前挂单">
      <template #extra>
        <span class="count-badge tabular">{{ openOrders.length }} 笔</span>
      </template>

      <div v-if="openOrdersLoading && openOrders.length === 0 && !openOrdersError" class="empty-state">
        加载中...
      </div>
      <div v-else-if="openOrdersError && openOrders.length === 0" class="empty-state error-state">
        {{ openOrdersError }}
      </div>
      <div v-else-if="openOrders.length === 0" class="empty-state">
        当前无挂单
      </div>
      <div v-else class="table-wrap">
        <n-alert
          v-if="openOrdersError"
          type="warning"
          :bordered="false"
          class="close-warn-alert"
          style="margin-bottom: 10px"
        >
          {{ openOrdersError }}（当前展示上次加载结果）
        </n-alert>
        <table class="data-table">
          <thead>
            <tr>
              <th>账户</th>
              <th>交易对</th>
              <th>类型</th>
              <th>方向</th>
              <th class="num">委托价 / 触发价</th>
              <th class="num">数量</th>
              <th>只减仓</th>
              <th>挂单时间</th>
              <th class="action-col">操作</th>
            </tr>
          </thead>
          <tbody>
            <tr
              v-for="ord in openOrders"
              :key="orderKey(ord)"
            >
              <td>{{ ord.account_label }}</td>
              <td class="symbol-cell">
                <button
                  type="button"
                  class="symbol-link"
                  title="点击查看资金费率、标记价与主动买卖详情"
                  @click="openSymbolHistory(ord.symbol)"
                >
                  {{ ord.symbol }}
                </button>
              </td>
              <td>{{ orderTypeLabel(ord.order_type) }}</td>
              <td>
                <span
                  class="side-tag"
                  :style="{ color: orderSideInfo(ord).color }"
                >
                  {{ orderSideInfo(ord).label }}
                </span>
              </td>
              <td class="num tabular">
                <span v-if="ord.price > 0">{{ formatPrice(ord.price) }}</span>
                <span v-else-if="ord.trigger_price > 0">触发 {{ formatPrice(ord.trigger_price) }}</span>
                <span v-else>市价</span>
              </td>
              <td class="num tabular">
                <span v-if="ord.orig_qty > 0">
                  {{ formatNumber(ord.executed_qty, 4) }} / {{ formatNumber(ord.orig_qty, 4) }}
                </span>
                <span v-else>全部平仓</span>
              </td>
              <td>{{ ord.reduce_only ? '是' : '否' }}</td>
              <td class="tabular">{{ formatTime(ord.time) }}</td>
              <td class="action-col">
                <n-popconfirm
                  positive-text="确认撤单"
                  negative-text="取消"
                  @positive-click="handleCancelOrder(ord)"
                >
                  <template #trigger>
                    <n-button
                      size="tiny"
                      type="warning"
                      secondary
                      :loading="cancellingOrderId === orderKey(ord)"
                    >
                      撤单
                    </n-button>
                  </template>
                  确定撤销【{{ ord.account_label }}】{{ ord.symbol }} 挂单 #{{ ord.order_id }}？
                </n-popconfirm>
              </td>
            </tr>
          </tbody>
        </table>
      </div>
    </GlassCard>

    <!-- 限价平仓弹窗 -->
    <n-modal
      v-model:show="limitModalVisible"
      preset="card"
      title="限价平仓"
      class="close-modal"
      :mask-closable="!limitSubmitting"
      :closable="!limitSubmitting"
    >
      <div v-if="limitTarget" class="close-confirm-body">
        <div class="close-summary-grid">
          <div class="close-summary-item">
            <span class="close-label">账户</span>
            <span class="close-val">{{ limitTarget.accountLabel }}</span>
          </div>
          <div class="close-summary-item">
            <span class="close-label">交易对 / 方向</span>
            <span class="close-val">
              <strong>{{ limitTarget.position.symbol }}</strong>
              <span
                class="side-tag"
                :style="{ color: directionInfo(limitTarget.position).color, marginLeft: '6px' }"
              >
                {{ directionInfo(limitTarget.position).label }}
              </span>
            </span>
          </div>
          <div class="close-summary-item">
            <span class="close-label">开仓均价 / 标记价</span>
            <span class="close-val tabular">
              {{ formatPrice(limitTarget.position.entry_price) }} /
              {{ formatPrice(limitTarget.position.mark_price) }}
            </span>
          </div>
          <div class="close-summary-item">
            <span class="close-label">平仓数量</span>
            <span class="close-val tabular">
              {{ formatNumber(Math.abs(limitTarget.position.position_amt), 4) }}
              （按币安实时持仓全平）
            </span>
          </div>
        </div>

        <div class="limit-price-block">
          <div class="limit-price-header">
            <span class="close-label">委托平仓价格 (USDT)</span>
            <div class="quick-price-btns">
              <n-button size="tiny" quaternary type="primary" @click="fillLimitPrice(limitTarget.position.entry_price)">
                开仓价(保本)
              </n-button>
              <n-button size="tiny" quaternary type="primary" @click="fillLimitPrice(limitTarget.position.mark_price)">
                当前标记价
              </n-button>
            </div>
          </div>
          <n-input
            v-model:value="limitPriceInput"
            placeholder="请输入期望平仓价格"
            inputmode="decimal"
            :disabled="limitSubmitting || !limitTarget.canTrade"
          />
        </div>

        <div v-if="limitPreview" class="limit-pnl-preview">
          <span class="close-label">预计平仓盈亏</span>
          <div class="limit-pnl-values">
            <span
              class="limit-pnl-main tabular"
              :style="{ color: pnlColor(limitPreview.pnl) }"
            >
              {{ formatSignedUsd(limitPreview.pnl) }} USDT
            </span>
            <span
              v-if="limitPreview.roi !== null"
              class="limit-pnl-roi tabular"
              :style="{ color: pnlColor(limitPreview.pnl) }"
            >
              ({{ limitPreview.roi >= 0 ? '+' : '' }}{{ limitPreview.roi.toFixed(2) }}%)
            </span>
          </div>
          <span class="limit-pnl-note">预估盈亏不含手续费与资金费率，价格提交时将自动对齐币安最小步长</span>
        </div>

        <n-alert
          v-if="limitPreview?.willCrossMarket"
          type="warning"
          :bordered="false"
          class="close-warn-alert"
        >
          注意：该价格已达到或优于当前标记价，提交后可能按市价立即成交（吃单）。
        </n-alert>

        <n-alert
          v-if="limitPositionDrift"
          :type="limitPositionDrift.blocked ? 'error' : 'warning'"
          :bordered="false"
          class="close-warn-alert"
        >
          {{ limitPositionDrift.message }}
        </n-alert>

        <n-alert
          v-if="!limitTarget.canTrade"
          type="error"
          :bordered="false"
          class="close-warn-alert"
        >
          该账户未检测到可用的合约交易权限，请先前往「全局设置」点击该账户的「检测」确认已开启合约且关闭提现。
        </n-alert>

        <div class="limit-safe-tip">
          限价平仓仅提交新限价平仓单，不会撤销你原有的止盈/止损单；如需替换旧挂单，请先在「当前挂单」撤单。
        </div>
      </div>

      <template #footer>
        <div class="close-modal-footer">
          <n-button :disabled="limitSubmitting" @click="limitModalVisible = false">
            取消
          </n-button>
          <n-button
            type="primary"
            :disabled="!limitTarget?.canTrade || !limitPreview || Boolean(limitPositionDrift?.blocked)"
            :loading="limitSubmitting"
            @click="confirmLimitClose"
          >
            确认限价平仓
          </n-button>
        </div>
      </template>
    </n-modal>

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
          v-if="closePositionDrift"
          :type="closePositionDrift.blocked ? 'error' : 'warning'"
          :bordered="false"
          class="close-warn-alert"
        >
          {{ closePositionDrift.message }}
        </n-alert>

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
            :disabled="!closeTarget?.canTrade || Boolean(closePositionDrift?.blocked)"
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
              <td class="symbol-cell">
                <button
                  type="button"
                  class="symbol-link"
                  title="点击查看资金费率、标记价与主动买卖详情"
                  @click="openSymbolHistory(trade.symbol)"
                >
                  {{ trade.symbol }}
                </button>
              </td>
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

    <SymbolHistoryDrawer v-model:show="historyOpen" :symbol="historySymbol" />
  </div>
</template>

<script setup lang="ts">
import { computed, onMounted, onUnmounted, ref, watch } from 'vue'
import {
  NAlert,
  NButton,
  NCheckbox,
  NInput,
  NModal,
  NPopconfirm,
  useMessage,
} from 'naive-ui'
import GlassCard from '@/components/GlassCard.vue'
import StatCard from '@/components/StatCard.vue'
import SymbolHistoryDrawer from '@/components/SymbolHistoryDrawer.vue'
import { api, type OpenOrderItem, type PositionItem, type TradeItem } from '@/api/http'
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

// 当前挂单状态
const openOrders = ref<OpenOrderItem[]>([])
const openOrdersLoading = ref<boolean>(false)
const openOrdersError = ref<string | null>(null)
const cancellingOrderId = ref<string | null>(null)
let openOrdersReqSeq = 0
let tradesReqSeq = 0

// 市价平仓弹窗状态
const closeModalVisible = ref<boolean>(false)
const closeTarget = ref<PositionTableRow | null>(null)
const cancelOpenOrders = ref<boolean>(true)
const closingSubmitting = ref<boolean>(false)
const closingKey = ref<string | null>(null)

// 交易对详情弹窗状态
const historyOpen = ref<boolean>(false)
const historySymbol = ref<string>('')

function openSymbolHistory(symbol: string): void {
  const sym = (symbol || '').trim().toUpperCase()
  if (!sym) return
  historySymbol.value = sym
  historyOpen.value = true
}

// 限价平仓弹窗状态
const limitModalVisible = ref<boolean>(false)
const limitTarget = ref<PositionTableRow | null>(null)
const limitPriceInput = ref<string>('')
const limitSubmitting = ref<boolean>(false)
const limitSubmittingKey = ref<string | null>(null)

let pollTimer: ReturnType<typeof setInterval> | null = null
let openOrdersTimer: ReturnType<typeof setInterval> | null = null
let clockTimer: ReturnType<typeof setInterval> | null = null
const nowTick = ref<number>(Date.now())

function isAccountStale(ts: number | null | undefined): boolean {
  if (!ts || ts <= 0) return false
  const ms = ts < 1e12 ? ts * 1000 : ts
  return nowTick.value - ms > 60_000
}

const syncText = computed<string>(() => {
  let ts: number | null = positionsStore.updatedAt
  if (selectedAccountId.value !== 'all') {
    const acc = positionsStore.accounts.find((a) => a.id === selectedAccountId.value)
    ts = acc?.last_sync_at ?? null
  }
  if (!ts || ts <= 0) return '—'
  const ms = ts < 1e12 ? ts * 1000 : ts
  return new Date(ms).toLocaleString('zh-CN', {
    timeZone: 'Asia/Shanghai',
    hour12: false,
  })
})

const visibleAccountWarnings = computed<string[]>(() => {
  const warnings: string[] = []
  for (const acc of positionsStore.accounts) {
    if (selectedAccountId.value !== 'all' && acc.id !== selectedAccountId.value) continue
    if (acc.last_error) {
      const lastOk = acc.last_sync_at ? formatTime(acc.last_sync_at) : '从未成功'
      warnings.push(`账户「${acc.label}」同步异常（上次成功 ${lastOk}）：${acc.last_error}`)
    } else if (isAccountStale(acc.last_sync_at)) {
      warnings.push(`账户「${acc.label}」超过 1 分钟未更新（上次同步 ${formatTime(acc.last_sync_at ?? 0)}）`)
    }
  }
  return warnings
})

const activeAccounts = computed(() =>
  selectedAccountId.value === 'all'
    ? positionsStore.accounts
    : positionsStore.accounts.filter((a) => a.id === selectedAccountId.value),
)

const displayEquity = computed<number>(() =>
  activeAccounts.value.reduce((sum, acc) => sum + acc.total_margin_balance, 0),
)

const displayAvailable = computed<number>(() =>
  activeAccounts.value.reduce((sum, acc) => sum + acc.available_balance, 0),
)

const displayNotional = computed<number>(() =>
  activeAccounts.value.reduce(
    (sum, acc) =>
      sum + acc.positions.reduce((pSum, pos) => pSum + Math.abs(pos.notional), 0),
    0,
  ),
)

const displayUnrealized = computed<number>(() =>
  activeAccounts.value.reduce((sum, acc) => sum + acc.total_unrealized_profit, 0),
)

const unrealizedTrend = computed<'up' | 'down' | 'flat'>(() => {
  if (displayUnrealized.value > 0) return 'up'
  if (displayUnrealized.value < 0) return 'down'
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
  const seq = ++tradesReqSeq
  tradesLoading.value = true
  try {
    const accountId = selectedAccountId.value === 'all' ? undefined : selectedAccountId.value
    const res = await api.trades(accountId, 50)
    if (seq !== tradesReqSeq) return
    trades.value = (res.items ?? []) as TradeRow[]
  } catch {
    if (seq !== tradesReqSeq) return
    trades.value = []
  } finally {
    if (seq === tradesReqSeq) {
      tradesLoading.value = false
    }
  }
}

async function safeFetchPositions(refresh = false): Promise<void> {
  try {
    await positionsStore.fetchPositions(refresh)
  } catch {
    // 轮询失败时保持当前数据，等待下一次轮询恢复
  }
}

async function fetchOpenOrders(): Promise<void> {
  const seq = ++openOrdersReqSeq
  openOrdersLoading.value = true
  try {
    const accountId = selectedAccountId.value === 'all' ? undefined : selectedAccountId.value
    const res = await api.openOrders(accountId)
    if (seq !== openOrdersReqSeq) return
    openOrders.value = res.items ?? []
    if (res.partial && Array.isArray(res.errors) && res.errors.length > 0) {
      openOrdersError.value = res.errors.map((e) => e.message).join('；')
    } else if (res.partial) {
      openOrdersError.value = '部分挂单查询失败，请点击右上角刷新重试'
    } else {
      openOrdersError.value = null
    }
  } catch (err: unknown) {
    if (seq !== openOrdersReqSeq) return
    openOrdersError.value = extractApiError(err, '当前挂单加载失败，请点击右上角刷新重试')
  } finally {
    if (seq === openOrdersReqSeq) {
      openOrdersLoading.value = false
    }
  }
}

async function handleManualRefresh(): Promise<void> {
  if (refreshing.value) return
  refreshing.value = true
  try {
    await Promise.all([safeFetchPositions(true), fetchTrades(), fetchOpenOrders()])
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
      expected_direction: isLongPosition(target.position) ? 'LONG' : 'SHORT',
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
    await Promise.all([safeFetchPositions(), fetchTrades(), fetchOpenOrders()])
  } catch (err: unknown) {
    message.error(extractApiError(err, '市价平仓失败'))
    // 平仓失败或结果未知时同步刷新持仓、成交与挂单表，让用户立即看到真实状态
    void Promise.all([safeFetchPositions(), fetchTrades(), fetchOpenOrders()])
  } finally {
    closingSubmitting.value = false
    closingKey.value = null
  }
}

function formatInputPrice(val: number): string {
  if (!Number.isFinite(val) || val <= 0) return ''
  return String(Number(val.toPrecision(8)))
}

function openLimitModal(row: PositionTableRow): void {
  limitTarget.value = row
  limitPriceInput.value = formatInputPrice(row.position.mark_price)
  limitModalVisible.value = true
}

function fillLimitPrice(val: number): void {
  limitPriceInput.value = formatInputPrice(val)
}

const limitPreview = computed<{
  price: number
  pnl: number
  roi: number | null
  willCrossMarket: boolean
} | null>(() => {
  const target = limitTarget.value
  if (!target) return null
  const parsed = Number(limitPriceInput.value.trim())
  if (!Number.isFinite(parsed) || parsed <= 0) return null

  const pos = target.position
  const absQty = Math.abs(pos.position_amt)
  if (absQty <= 0) return null

  const isLong = isLongPosition(pos)
  const pnl = isLong ? (parsed - pos.entry_price) * absQty : (pos.entry_price - parsed) * absQty
  const margin = calcUsedMargin(pos)
  const roi = margin > 0 ? (pnl / margin) * 100 : null
  const willCrossMarket =
    pos.mark_price > 0 && (isLong ? parsed <= pos.mark_price : parsed >= pos.mark_price)

  return { price: parsed, pnl, roi, willCrossMarket }
})

async function confirmLimitClose(): Promise<void> {
  const target = limitTarget.value
  const preview = limitPreview.value
  if (!target || !preview || limitSubmitting.value) return

  const key = rowKey(target)
  limitSubmitting.value = true
  limitSubmittingKey.value = key
  try {
    const res = await api.closePosition({
      account_id: target.accountId,
      symbol: target.position.symbol,
      position_side: target.position.position_side || 'BOTH',
      order_type: 'LIMIT',
      price: limitPriceInput.value.trim(),
      expected_direction: isLongPosition(target.position) ? 'LONG' : 'SHORT',
    })
    limitModalVisible.value = false
    const priceLabel = res.price ? formatPrice(res.price) : limitPriceInput.value.trim()
    if (res.partial) {
      message.warning(res.partial_error || `限价平仓单仅部分成交 ${res.symbol} ${formatNumber(res.executed_qty, 4)}`)
    } else if (res.status === 'FILLED') {
      message.success(
        `限价平仓已立即成交 ${res.symbol} ${formatNumber(res.executed_qty, 4)} @ ${formatPrice(res.avg_price || res.price || preview.price)}`,
      )
    } else {
      const oidText = res.order_ids?.[0] ? ` (#${res.order_ids[0]})` : ''
      message.success(
        `已挂出限价平仓单 ${res.symbol} ${formatNumber(res.orig_qty ?? Math.abs(target.position.position_amt), 4)} @ ${priceLabel}${oidText}`,
      )
    }
    await Promise.all([safeFetchPositions(), fetchTrades(), fetchOpenOrders()])
  } catch (err: unknown) {
    message.error(extractApiError(err, '限价平仓提交失败'))
  } finally {
    limitSubmitting.value = false
    limitSubmittingKey.value = null
  }
}

function orderTypeLabel(orderType: string): string {
  const map: Record<string, string> = {
    LIMIT: '限价',
    MARKET: '市价',
    STOP: '止损限价',
    STOP_MARKET: '止损市价',
    TAKE_PROFIT: '止盈限价',
    TAKE_PROFIT_MARKET: '止盈市价',
    TRAILING_STOP_MARKET: '跟踪止损',
  }
  return map[orderType.toUpperCase()] || orderType
}

function orderSideInfo(ord: OpenOrderItem): { label: string; color: string } {
  const side = ord.side.toUpperCase()
  const pside = ord.position_side.toUpperCase()
  if (pside === 'LONG') {
    return side === 'SELL'
      ? { label: '平多', color: COLOR_NEG }
      : { label: '开多', color: COLOR_POS }
  }
  if (pside === 'SHORT') {
    return side === 'BUY'
      ? { label: '平空', color: COLOR_POS }
      : { label: '开空', color: COLOR_NEG }
  }
  if (ord.reduce_only) {
    return side === 'SELL'
      ? { label: '平多', color: COLOR_NEG }
      : { label: '平空', color: COLOR_POS }
  }
  return side === 'BUY'
    ? { label: '买入', color: COLOR_POS }
    : { label: '卖出', color: COLOR_NEG }
}

function orderKey(ord: OpenOrderItem): string {
  return `${ord.account_id}-${ord.source}-${ord.symbol}-${ord.order_id}`
}

function findLivePosition(target: PositionTableRow | null): PositionItem | null {
  if (!target) return null
  const acc = positionsStore.accounts.find((a) => a.id === target.accountId)
  if (!acc) return null
  return (
    acc.positions.find(
      (p) => p.symbol === target.position.symbol && p.position_side === target.position.position_side,
    ) ?? null
  )
}

function computePositionDrift(
  target: PositionTableRow | null,
): { blocked: boolean; message: string } | null {
  if (!target) return null
  const live = findLivePosition(target)
  if (!live || live.position_amt === 0) {
    return { blocked: true, message: '最新同步显示该仓位已平仓或消失，无需重复提交。' }
  }
  const origAmt = target.position.position_amt
  const liveAmt = live.position_amt
  const origDir = origAmt > 0 ? '多' : '空'
  const liveDir = liveAmt > 0 ? '多' : '空'
  if (origDir !== liveDir) {
    return {
      blocked: true,
      message: `持仓方向已反转（从「${origDir} ${formatNumber(Math.abs(origAmt), 4)}」变为「${liveDir} ${formatNumber(Math.abs(liveAmt), 4)}」），已禁止提交，请关闭弹窗后重新操作！`,
    }
  }
  if (Math.abs(liveAmt) > Math.abs(origAmt)) {
    return {
      blocked: true,
      message: `持仓数量已增加（从 ${formatNumber(Math.abs(origAmt), 4)} 增至 ${formatNumber(Math.abs(liveAmt), 4)}），已禁止提交，请关闭弹窗后重新确认！`,
    }
  }
  if (Math.abs(liveAmt) < Math.abs(origAmt)) {
    return {
      blocked: false,
      message: `注意：最新持仓数量已从 ${formatNumber(Math.abs(origAmt), 4)} 减至 ${formatNumber(Math.abs(liveAmt), 4)}，提交将按币安最新实时数量平仓。`,
    }
  }
  return null
}

const closePositionDrift = computed(() =>
  closeModalVisible.value ? computePositionDrift(closeTarget.value) : null,
)
const limitPositionDrift = computed(() =>
  limitModalVisible.value ? computePositionDrift(limitTarget.value) : null,
)

async function handleCancelOrder(ord: OpenOrderItem): Promise<void> {
  if (selectedAccountId.value !== 'all' && ord.account_id !== selectedAccountId.value) {
    message.warning('当前视图已切换到其他账户，已拦截跨账户撤单，请刷新后重试')
    return
  }
  const key = orderKey(ord)
  cancellingOrderId.value = key
  try {
    await api.cancelOpenOrder({
      account_id: ord.account_id,
      symbol: ord.symbol,
      order_id: ord.order_id,
      source: ord.source,
    })
    message.success(`已撤销【${ord.account_label}】${ord.symbol} 挂单 #${ord.order_id}`)
    await fetchOpenOrders()
  } catch (err: unknown) {
    message.error(extractApiError(err, '撤单失败'))
  } finally {
    cancellingOrderId.value = null
  }
}

let orderRefreshDebounceTimer: ReturnType<typeof setTimeout> | null = null
let lastFocusRefreshTs = 0

function scheduleOrdersAndTradesRefresh(): void {
  if (orderRefreshDebounceTimer !== null) {
    clearTimeout(orderRefreshDebounceTimer)
  }
  orderRefreshDebounceTimer = setTimeout(() => {
    orderRefreshDebounceTimer = null
    void fetchOpenOrders()
    void fetchTrades()
  }, 250)
}

function handleForegroundRefresh(): void {
  if (document.visibilityState !== 'visible') return
  const now = Date.now()
  if (now - lastFocusRefreshTs < 2000) return
  lastFocusRefreshTs = now
  void safeFetchPositions()
  void fetchOpenOrders()
  void fetchTrades()
}

// 币安 User Data Stream 推送 ORDER_TRADE_UPDATE / ALGO_UPDATE 时立即联动刷新挂单与成交
watch(
  () => positionsStore.ordersChangeSeq,
  () => {
    const changedAcc = positionsStore.lastOrderChangeAccountId
    if (
      changedAcc &&
      selectedAccountId.value !== 'all' &&
      changedAcc !== selectedAccountId.value
    ) {
      return
    }
    scheduleOrdersAndTradesRefresh()
  },
)

// 当持仓笔数或数量发生变化时，同步联动刷新挂单与近期操作（兜底覆盖非本端成交）
const positionsSignature = computed<string>(() =>
  positionsStore.accounts
    .map(
      (acc) =>
        `${acc.id}:${acc.positions
          .map((p) => `${p.symbol}@${p.position_side}=${p.position_amt}`)
          .sort()
          .join(',')}`,
    )
    .sort()
    .join('|'),
)

watch(positionsSignature, (next, prev) => {
  if (prev && next !== prev) {
    scheduleOrdersAndTradesRefresh()
  }
})

watch(selectedAccountId, () => {
  // 切换账户时立刻清空旧账户挂单与成交，避免新账户加载超时时残留旧账户订单导致跨账户误撤
  openOrders.value = []
  openOrdersError.value = null
  trades.value = []
  void fetchTrades()
  void fetchOpenOrders()
})

onMounted(() => {
  void safeFetchPositions()
  void fetchTrades()
  void fetchOpenOrders()
  document.addEventListener('visibilitychange', handleForegroundRefresh)
  window.addEventListener('focus', handleForegroundRefresh)
  pollTimer = setInterval(() => {
    void safeFetchPositions()
  }, 3000)
  // User Data Stream 负责实时事件驱动；此处保留 60 秒低频兜底对账（仅可见时执行）
  openOrdersTimer = setInterval(() => {
    if (document.visibilityState === 'visible') {
      void fetchOpenOrders()
    }
  }, 60000)
  // 每 15 秒推进时钟，确保后端停推时「超过 1 分钟未同步」提示能按时变红
  clockTimer = setInterval(() => {
    nowTick.value = Date.now()
  }, 15000)
})

onUnmounted(() => {
  document.removeEventListener('visibilitychange', handleForegroundRefresh)
  window.removeEventListener('focus', handleForegroundRefresh)
  if (orderRefreshDebounceTimer !== null) {
    clearTimeout(orderRefreshDebounceTimer)
    orderRefreshDebounceTimer = null
  }
  if (pollTimer !== null) {
    clearInterval(pollTimer)
    pollTimer = null
  }
  if (openOrdersTimer !== null) {
    clearInterval(openOrdersTimer)
    openOrdersTimer = null
  }
  if (clockTimer !== null) {
    clearInterval(clockTimer)
    clockTimer = null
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

.account-cards-grid {
  display: flex;
  flex-wrap: wrap;
  gap: 10px;
}

.account-card {
  display: flex;
  flex-direction: column;
  gap: 5px;
  min-width: 196px;
  padding: 9px 13px;
  border-radius: 10px;
  border: 1px solid var(--glass-border);
  background: rgba(148, 163, 184, 0.06);
  color: var(--text-1);
  text-align: left;
  cursor: pointer;
  transition: border-color 0.16s ease, background-color 0.16s ease, box-shadow 0.16s ease;
}

.account-card:hover {
  border-color: rgba(37, 99, 235, 0.45);
  background: rgba(37, 99, 235, 0.06);
}

.account-card.active {
  border-color: #2563eb;
  background: rgba(37, 99, 235, 0.1);
  box-shadow: 0 0 0 1px rgba(37, 99, 235, 0.2);
}

.account-card-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
}

.account-card-name {
  font-size: 13px;
  font-weight: 600;
  color: var(--text-1);
}

.account-card-count {
  font-size: 11.5px;
  color: var(--text-2);
}

.account-card-pnl {
  font-size: 12px;
  font-weight: 600;
}

.account-card-metrics {
  display: flex;
  align-items: center;
  gap: 10px;
  font-size: 12px;
  color: var(--text-2);
}

.account-card-metrics b {
  color: var(--text-1);
  font-weight: 600;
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

.status-dot--err {
  background: #ef4444;
  box-shadow: 0 0 6px rgba(239, 68, 68, 0.75);
}

.account-sync-alert {
  margin-top: 10px;
  font-size: 12px;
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

.error-state {
  color: #ef4444;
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

.symbol-link {
  padding: 0;
  border: none;
  background: transparent;
  color: inherit;
  font: inherit;
  font-weight: 600;
  cursor: pointer;
  text-align: left;
  transition: color 0.15s ease;
}

.symbol-link:hover {
  color: #2563eb;
  text-decoration: underline;
  text-underline-offset: 3px;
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

.action-btns {
  display: inline-flex;
  align-items: center;
  gap: 6px;
}

.close-modal {
  width: min(460px, 92vw);
}

.limit-price-block {
  display: flex;
  flex-direction: column;
  gap: 6px;
}

.limit-price-header {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  font-size: 13px;
}

.quick-price-btns {
  display: inline-flex;
  align-items: center;
  gap: 4px;
}

.limit-pnl-preview {
  display: flex;
  flex-direction: column;
  gap: 4px;
  padding: 12px 14px;
  border-radius: 10px;
  background: rgba(148, 163, 184, 0.08);
  font-size: 13px;
}

.limit-pnl-values {
  display: flex;
  align-items: baseline;
  gap: 8px;
}

.limit-pnl-main {
  font-size: 20px;
  font-weight: 700;
}

.limit-pnl-roi {
  font-size: 13px;
  font-weight: 600;
}

.limit-pnl-note {
  font-size: 11px;
  color: var(--text-2);
}

.limit-safe-tip {
  font-size: 12px;
  line-height: 1.5;
  color: var(--text-2);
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
