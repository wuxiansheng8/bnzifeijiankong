import { defineStore } from 'pinia'
import { ref } from 'vue'
import { api } from '@/api/http'

export const useAuthStore = defineStore('auth', () => {
  const loggedIn = ref<boolean>(localStorage.getItem('logged_in') === '1')

  async function login(u: string, p: string): Promise<void> {
    await api.login(u, p)
    loggedIn.value = true
    localStorage.setItem('logged_in', '1')
  }

  async function logout(): Promise<void> {
    try {
      await api.logout()
    } catch {
      // ignore logout error
    }
    loggedIn.value = false
    localStorage.removeItem('logged_in')
  }

  async function checkAuth(): Promise<void> {
    try {
      await api.version()
      loggedIn.value = true
    } catch {
      loggedIn.value = false
    }
  }

  return { loggedIn, login, logout, checkAuth }
})
