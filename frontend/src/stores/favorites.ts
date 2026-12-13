import { defineStore } from 'pinia'
import { ref } from 'vue'

const STORAGE_KEY = 'bn_favorite_symbols_v1'

function loadInitialFavorites(): string[] {
  try {
    const raw = localStorage.getItem(STORAGE_KEY)
    if (!raw) return []
    const parsed: unknown = JSON.parse(raw)
    if (!Array.isArray(parsed)) return []
    return parsed
      .filter((s): s is string => typeof s === 'string' && s.trim().length > 0)
      .map((s) => s.trim().toUpperCase())
  } catch {
    return []
  }
}

export const useFavoritesStore = defineStore('favorites', () => {
  const list = ref<string[]>(loadInitialFavorites())

  function persist(): void {
    try {
      localStorage.setItem(STORAGE_KEY, JSON.stringify(list.value))
    } catch {
      // Ignore storage quota/privacy mode errors
    }
  }

  function isFavorite(symbol: string): boolean {
    return list.value.includes(symbol.toUpperCase())
  }

  function toggle(symbol: string): void {
    const sym = symbol.trim().toUpperCase()
    if (!sym) return
    const idx = list.value.indexOf(sym)
    if (idx >= 0) {
      list.value = list.value.filter((s) => s !== sym)
    } else {
      list.value = [sym, ...list.value]
    }
    persist()
  }

  return {
    list,
    isFavorite,
    toggle,
  }
})
