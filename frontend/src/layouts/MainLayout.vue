<script setup lang="ts">
import { ref, computed, onMounted, onUnmounted } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { NDrawer } from 'naive-ui'
import { useMarketStore } from '@/stores/market'
import type { MarketStatus } from '@/stores/market'
import { useThemeStore } from '@/stores/theme'
import { useAuthStore } from '@/stores/auth'
import { usePositionsStore } from '@/stores/positions'
import { useLogsStore } from '@/stores/logs'
import { WsClient } from '@/api/ws'
import { api, type LogItem } from '@/api/http'

interface NavItem {
  label: string
  to: string
}

const navItems: NavItem[] = [
  { label: '资费监控', to: '/overview' },
  { label: '价格异动', to: '/price-alerts' },
  { label: '仓位与订单', to: '/positions' },
  { label: '全局设置', to: '/settings' },
  { label: '日志', to: '/logs' },
]

const buildSha = __BUILD_SHA__
const appVersion = ref<string>('')
const versionDisplay = computed<string>(() =>
  appVersion.value ? `v${appVersion.value.replace(/^v/i, '')}` : buildSha,
)

const route = useRoute()
const router = useRouter()
const marketStore = useMarketStore()
const themeStore = useThemeStore()
const authStore = useAuthStore()
const positionsStore = usePositionsStore()
const logsStore = useLogsStore()

const isMobile = ref<boolean>(typeof window !== 'undefined' ? window.innerWidth < 900 : false)
const drawerOpen = ref<boolean>(false)
let wsClient: WsClient | null = null

const pageTitle = computed<string>(() => {
  const metaTitle = route.meta?.title
  return typeof metaTitle === 'string' && metaTitle.length > 0 ? metaTitle : '合约监控'
})

const lastUpdateText = computed<string>(() => {
  const ts = marketStore.lastTs
  if (!ts) return '--:--:--'
  const d = new Date(ts)
  const pad = (n: number): string => String(n).padStart(2, '0')
  return `${pad(d.getHours())}:${pad(d.getMinutes())}:${pad(d.getSeconds())}`
})

const wsDotColor = computed<string>(() => {
  const ws = marketStore.status.funding_ws
  if (ws === 'connected') return '#16a34a'
  if (ws === 'connecting' || ws === 'reconnecting') return '#eab308'
  return '#ef4444'
})

const wsStatusText = computed<string>(() => {
  const ws = marketStore.status.funding_ws
  if (ws === 'connected') return '已连接'
  if (ws === 'connecting' || ws === 'reconnecting') return '重连中'
  return '断开'
})

function handleResize(): void {
  const mobile = window.innerWidth < 900
  isMobile.value = mobile
  if (!mobile) {
    drawerOpen.value = false
  }
}

function closeDrawerOnMobile(): void {
  if (isMobile.value) {
    drawerOpen.value = false
  }
}

async function handleLogout(): Promise<void> {
  await authStore.logout()
  await router.push('/login')
}

onMounted(() => {
  window.addEventListener('resize', handleResize)
  void api
    .version()
    .then((res) => {
      if (typeof res.version === 'string' && res.version.trim()) {
        appVersion.value = res.version.trim()
      }
    })
    .catch(() => {
      // ignore version fetch error, fallback to buildSha
    })
  void marketStore.fetchOverview()
  void positionsStore.fetchPositions()
  wsClient = new WsClient({
    onRates: (items) => marketStore.applyRates(items),
    onStatus: (s) => marketStore.setStatus(s as MarketStatus),
    onPositions: (msg) => positionsStore.apply(msg),
    onOrdersChanged: (ev) => positionsStore.notifyOrdersChanged(ev.account_id),
    onLog: (l) => logsStore.append(l as LogItem),
    onReconnect: () => {
      void marketStore.fetchOverview()
      void positionsStore.fetchPositions()
      positionsStore.notifyOrdersChanged()
    },
  })
  wsClient.connect()
})

onUnmounted(() => {
  window.removeEventListener('resize', handleResize)
  wsClient?.close()
  wsClient = null
})
</script>

<template>
  <div class="layout-root">
    <aside v-if="!isMobile" class="glass sidebar">
      <div class="sidebar-brand">
        <div class="sidebar-brand__row">
          <svg class="sidebar-brand__icon" viewBox="0 0 32 32" width="22" height="22" aria-hidden="true">
            <path
              fill="#F3BA2F"
              d="M16 3l8.5 8.5-2.8 2.8L16 8.6l-5.7 5.7-2.8-2.8L16 3zm0 26l-8.5-8.5 2.8-2.8L16 23.4l5.7-5.7 2.8 2.8L16 29zm0-16.8L19.8 16 16 19.8 12.2 16 16 12.2zM5.6 13.2L8.4 16l-2.8 2.8L2.8 16l2.8-2.8zm20.8 0L29.2 16l-2.8 2.8-2.8-2.8 2.8-2.8z"
            />
          </svg>
          <span class="sidebar-brand__title">合约监控</span>
        </div>
        <div class="sidebar-brand__version tabular-nums" :title="`Build: ${buildSha}`">{{ versionDisplay }}</div>
      </div>

      <nav class="sidebar-nav" aria-label="主导航">
        <router-link
          v-for="item in navItems"
          :key="item.to"
          :to="item.to"
          class="sidebar-link"
          :class="{ active: route.path === item.to }"
        >
          {{ item.label }}
        </router-link>
      </nav>

      <div class="sidebar-footer">
        <div class="sidebar-status-row">
          <span class="status-dot" :style="{ backgroundColor: wsDotColor }" aria-hidden="true" />
          <span>监控: 运行中</span>
        </div>
        <div class="sidebar-ws-row">WS: {{ wsStatusText }}</div>
      </div>
    </aside>

    <NDrawer v-else v-model:show="drawerOpen" placement="left" :width="240">
      <div class="drawer-sidebar">
        <div class="sidebar-brand">
          <div class="sidebar-brand__row">
            <svg class="sidebar-brand__icon" viewBox="0 0 32 32" width="22" height="22" aria-hidden="true">
              <path
                fill="#F3BA2F"
                d="M16 3l8.5 8.5-2.8 2.8L16 8.6l-5.7 5.7-2.8-2.8L16 3zm0 26l-8.5-8.5 2.8-2.8L16 23.4l5.7-5.7 2.8 2.8L16 29zm0-16.8L19.8 16 16 19.8 12.2 16 16 12.2zM5.6 13.2L8.4 16l-2.8 2.8L2.8 16l2.8-2.8zm20.8 0L29.2 16l-2.8 2.8-2.8-2.8 2.8-2.8z"
              />
            </svg>
            <span class="sidebar-brand__title">合约监控</span>
          </div>
          <div class="sidebar-brand__version tabular-nums" :title="`Build: ${buildSha}`">{{ versionDisplay }}</div>
        </div>

        <nav class="sidebar-nav" aria-label="主导航">
          <router-link
            v-for="item in navItems"
            :key="item.to"
            :to="item.to"
            class="sidebar-link"
            :class="{ active: route.path === item.to }"
            @click="closeDrawerOnMobile"
          >
            {{ item.label }}
          </router-link>
        </nav>

        <div class="sidebar-footer">
          <div class="sidebar-status-row">
            <span class="status-dot" :style="{ backgroundColor: wsDotColor }" aria-hidden="true" />
            <span>监控: 运行中</span>
          </div>
          <div class="sidebar-ws-row">WS: {{ wsStatusText }}</div>
        </div>
      </div>
    </NDrawer>

    <div class="layout-right">
      <header class="glass topbar">
        <div class="topbar-left">
          <button
            v-if="isMobile"
            type="button"
            class="icon-btn hamburger-btn"
            aria-label="打开菜单"
            @click="drawerOpen = true"
          >
            ☰
          </button>
          <span class="topbar-dot" aria-hidden="true">●</span>
          <h1 class="topbar-title">{{ pageTitle }}</h1>
        </div>

        <div class="topbar-right">
          <span class="topbar-updated tabular-nums">最后更新 {{ lastUpdateText }}</span>
          <button
            type="button"
            class="icon-btn"
            aria-label="切换主题"
            @click="themeStore.toggle()"
          >
            {{ themeStore.theme === 'dark' ? '☀️' : '🌙' }}
          </button>
          <button type="button" class="logout-btn" @click="handleLogout">退出</button>
        </div>
      </header>

      <main class="layout-main">
        <router-view />
      </main>
    </div>
  </div>
</template>

<style scoped>
.layout-root {
  display: flex;
  height: 100vh;
  overflow: hidden;
}

.sidebar {
  width: 220px;
  flex-shrink: 0;
  margin: 12px;
  border-radius: 18px;
  padding: 18px 12px;
  display: flex;
  flex-direction: column;
  justify-content: space-between;
}

.drawer-sidebar {
  height: 100%;
  padding: 18px 12px;
  display: flex;
  flex-direction: column;
  justify-content: space-between;
  box-sizing: border-box;
}

.sidebar-brand {
  padding: 4px 10px 16px;
  border-bottom: 1px solid var(--glass-border);
}

.sidebar-brand__row {
  display: flex;
  align-items: center;
  gap: 8px;
}

.sidebar-brand__icon {
  width: 22px;
  height: 22px;
  flex-shrink: 0;
  display: block;
}

.sidebar-brand__title {
  font-size: 16px;
  font-weight: 700;
  color: var(--text-1);
}

.sidebar-brand__version {
  margin-top: 6px;
  font-size: 11px;
  color: var(--text-2);
  font-variant-numeric: tabular-nums;
  word-break: break-all;
}

.sidebar-nav {
  flex: 1;
  display: flex;
  flex-direction: column;
  gap: 6px;
  padding: 16px 0;
}

.sidebar-link {
  display: flex;
  align-items: center;
  padding: 10px 12px;
  border-radius: 10px;
  border-left: 3px solid transparent;
  color: var(--text-2);
  text-decoration: none;
  font-size: 14px;
  font-weight: 500;
  transition: background-color 0.18s ease, color 0.18s ease;
}

.sidebar-link:hover {
  color: var(--text-1);
  background: rgba(91, 140, 255, 0.08);
}

.sidebar-link.active {
  color: var(--text-1);
  border-left-color: var(--text-1);
  background: rgba(91, 140, 255, 0.18);
}

.sidebar-footer {
  padding: 12px 10px 4px;
  border-top: 1px solid var(--glass-border);
  display: flex;
  flex-direction: column;
  gap: 6px;
  font-size: 12px;
  color: var(--text-2);
}

.sidebar-status-row {
  display: flex;
  align-items: center;
  gap: 8px;
  color: var(--text-1);
}

.status-dot {
  width: 8px;
  height: 8px;
  border-radius: 999px;
  flex-shrink: 0;
}

.sidebar-ws-row {
  padding-left: 16px;
}

.layout-right {
  flex: 1;
  min-width: 0;
  display: flex;
  flex-direction: column;
  overflow: hidden;
}

.topbar {
  height: 56px;
  flex-shrink: 0;
  margin: 12px 12px 0;
  padding: 0 18px;
  border-radius: 18px;
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
}

.topbar-left {
  display: flex;
  align-items: center;
  gap: 10px;
  min-width: 0;
}

.topbar-dot {
  font-size: 10px;
  color: var(--text-2);
  flex-shrink: 0;
}

.topbar-title {
  margin: 0;
  font-size: 16px;
  font-weight: 600;
  color: var(--text-1);
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}

.topbar-right {
  display: flex;
  align-items: center;
  gap: 12px;
  flex-shrink: 0;
}

.topbar-updated {
  font-size: 12px;
  color: var(--text-2);
  font-variant-numeric: tabular-nums;
}

.icon-btn,
.logout-btn {
  border: 1px solid var(--glass-border);
  background: transparent;
  color: var(--text-1);
  border-radius: 10px;
  padding: 6px 10px;
  font-size: 13px;
  line-height: 1;
  cursor: pointer;
  transition: background-color 0.18s ease;
}

.icon-btn:hover,
.logout-btn:hover {
  background: rgba(91, 140, 255, 0.14);
}

.hamburger-btn {
  font-size: 16px;
  padding: 6px 9px;
}

.layout-main {
  flex: 1;
  overflow-y: auto;
  padding: 12px;
}

.tabular-nums {
  font-variant-numeric: tabular-nums;
}

@media (max-width: 900px) {
  .topbar-updated {
    display: none;
  }
}
</style>
