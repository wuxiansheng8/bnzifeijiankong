import { defineStore } from 'pinia'
import { ref, computed } from 'vue'
import { api } from '@/api/http'
import type { AccountView } from '@/api/http'

export type { AccountView }

export const usePositionsStore = defineStore('positions', () => {
  const updatedAt = ref<number>(0)
  const accounts = ref<AccountView[]>([])
  const ordersChangeSeq = ref<number>(0)
  const lastOrderChangeAccountId = ref<string | null>(null)

  function notifyOrdersChanged(accountId?: string): void {
    lastOrderChangeAccountId.value = accountId ?? null
    ordersChangeSeq.value += 1
  }

  function apply(msg: { updated_at: number; accounts: unknown[] }): void {
    updatedAt.value = msg.updated_at
    const prevCanTrade = new Map<string, boolean>()
    for (const acc of accounts.value) {
      if (typeof acc.can_trade === 'boolean') {
        prevCanTrade.set(acc.id, acc.can_trade)
      }
    }
    const incoming = (msg.accounts ?? []) as AccountView[]
    accounts.value = incoming.map((acc) => ({
      ...acc,
      can_trade: typeof acc.can_trade === 'boolean' ? acc.can_trade : prevCanTrade.get(acc.id),
    }))
  }

  async function fetchPositions(refresh = false): Promise<void> {
    const res = await api.positions(refresh)
    const incomingTs = res.updated_at ?? 0
    if (!refresh && updatedAt.value > 0 && incomingTs > 0 && incomingTs < updatedAt.value) {
      return
    }
    updatedAt.value = incomingTs
    accounts.value = res.accounts ?? []
  }

  const totalEquity = computed<number>(() =>
    accounts.value.reduce((sum, acc) => sum + acc.total_margin_balance, 0),
  )

  const totalAvailable = computed<number>(() =>
    accounts.value.reduce((sum, acc) => sum + acc.available_balance, 0),
  )

  const totalUnrealized = computed<number>(() =>
    accounts.value.reduce((sum, acc) => sum + acc.total_unrealized_profit, 0),
  )

  const totalNotional = computed<number>(() =>
    accounts.value.reduce(
      (sum, acc) =>
        sum + acc.positions.reduce((pSum, pos) => pSum + Math.abs(pos.notional), 0),
      0,
    ),
  )

  return {
    updatedAt,
    accounts,
    ordersChangeSeq,
    lastOrderChangeAccountId,
    notifyOrdersChanged,
    apply,
    fetchPositions,
    totalEquity,
    totalAvailable,
    totalUnrealized,
    totalNotional,
  }
})
