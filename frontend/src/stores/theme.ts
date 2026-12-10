import { defineStore } from 'pinia'
import { ref } from 'vue'

export type ThemeMode = 'dark' | 'light'

const STORAGE_KEY = 'theme'

export const useThemeStore = defineStore('theme', () => {
  const theme = ref<ThemeMode>('dark')

  function apply(): void {
    document.documentElement.dataset.theme = theme.value
  }

  function toggle(): void {
    theme.value = theme.value === 'dark' ? 'light' : 'dark'
    localStorage.setItem(STORAGE_KEY, theme.value)
    apply()
  }

  function init(): void {
    const saved = localStorage.getItem(STORAGE_KEY)
    if (saved === 'dark' || saved === 'light') {
      theme.value = saved
    } else if (
      typeof window !== 'undefined' &&
      window.matchMedia('(prefers-color-scheme: light)').matches
    ) {
      theme.value = 'light'
    } else {
      theme.value = 'dark'
    }
    apply()
  }

  return { theme, apply, toggle, init }
})
