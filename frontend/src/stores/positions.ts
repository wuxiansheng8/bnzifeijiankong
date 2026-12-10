import { defineStore } from 'pinia'
import { ref, computed } from 'vue'
import { api } from '@/api/http'
import type { PositionItem } from '@/api/http'

export interface AccountView {
  id: string
  label: string
  total_margin_balance: number
  available_balance: number
  total_unrealized_profit: number
  positions: PositionItem[]
}

export const usePositionsStore = defineStore('positions', () => {
  const updatedAt = ref<number>(0)
  const accounts = ref<AccountView[]>([])

  function apply(msg: { updated_at: number; accounts: unknown[] }): void {
    updatedAt.value = msg.updated_at
    accounts.value = msg.accounts as AccountView[]
  }

  async function fetchPositions(): Promise<void> {
    const res = await api.positions()
    apply(res as unknown as { updated_at: number; accounts: unknown[] })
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
    apply,
    fetchPositions,
    totalEquity,
    totalAvailable,
    totalUnrealized,
    totalNotional,
  }
})
