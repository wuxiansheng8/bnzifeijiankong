<script setup lang="ts">
import { ref } from 'vue'
import { useRouter } from 'vue-router'
import { NInput, NButton, useMessage } from 'naive-ui'
import GlassCard from '@/components/GlassCard.vue'
import { useAuthStore } from '@/stores/auth'

const router = useRouter()
const message = useMessage()
const authStore = useAuthStore()

const username = ref<string>('admin')
const password = ref<string>('')
const loading = ref<boolean>(false)
const buildSha = __BUILD_SHA__

function extractErrorMessage(err: unknown): string {
  if (err && typeof err === 'object') {
    const e = err as {
      response?: { data?: { detail?: string; message?: string } }
      message?: string
    }
    if (e.response?.data?.detail) return e.response.data.detail
    if (e.response?.data?.message) return e.response.data.message
    if (e.message) return e.message
  }
  return '登录失败，请检查用户名或密码'
}

async function handleLogin(): Promise<void> {
  if (loading.value) return
  const u = username.value.trim()
  const p = password.value
  if (!u || !p) {
    message.error('请输入用户名和密码')
    return
  }
  loading.value = true
  try {
    await authStore.login(u, p)
    await router.push('/overview')
  } catch (err: unknown) {
    message.error(extractErrorMessage(err))
  } finally {
    loading.value = false
  }
}
</script>

<template>
  <div class="login-page">
    <div class="blob blob-1" aria-hidden="true" />
    <div class="blob blob-2" aria-hidden="true" />
    <div class="blob blob-3" aria-hidden="true" />

    <div class="login-wrap">
      <GlassCard padding="28px 26px" class="login-card">
        <div class="login-header">
          <h1 class="login-title">币安合约资费监控</h1>
          <p class="login-subtitle">USDT 永续 · 资金费率实时监控</p>
        </div>

        <form class="login-form" @submit.prevent="handleLogin">
          <div class="field">
            <label class="field-label">用户名</label>
            <n-input
              v-model:value="username"
              placeholder="请输入用户名"
              size="large"
              autocomplete="username"
              @keydown.enter.prevent="handleLogin"
            />
          </div>

          <div class="field">
            <label class="field-label">密码</label>
            <n-input
              v-model:value="password"
              type="password"
              show-password-on="click"
              placeholder="请输入密码"
              size="large"
              autocomplete="current-password"
              @keydown.enter.prevent="handleLogin"
            />
          </div>

          <n-button
            type="primary"
            size="large"
            block
            attr-type="submit"
            :loading="loading"
            class="submit-btn"
          >
            登录
          </n-button>
        </form>
      </GlassCard>

      <div class="build-sha">v{{ buildSha }}</div>
    </div>
  </div>
</template>

<style scoped>
.login-page {
  position: relative;
  min-height: 100vh;
  width: 100%;
  background: var(--bg-grad);
  display: flex;
  align-items: center;
  justify-content: center;
  padding: 24px 16px;
  overflow: hidden;
  box-sizing: border-box;
}

.blob {
  position: absolute;
  border-radius: 50%;
  filter: blur(90px);
  opacity: 0.5;
  pointer-events: none;
}

.blob-1 {
  width: 380px;
  height: 380px;
  top: -90px;
  left: -80px;
  background: rgba(56, 189, 248, 0.45);
}

.blob-2 {
  width: 420px;
  height: 420px;
  bottom: -120px;
  right: -90px;
  background: rgba(139, 92, 246, 0.45);
}

.blob-3 {
  width: 280px;
  height: 280px;
  top: 42%;
  right: 18%;
  background: rgba(236, 72, 153, 0.28);
}

.login-wrap {
  position: relative;
  z-index: 1;
  width: 400px;
  max-width: calc(100vw - 32px);
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: 14px;
}

.login-card {
  width: 100%;
  box-sizing: border-box;
}

.login-header {
  text-align: center;
  margin-bottom: 24px;
}

.login-title {
  margin: 0 0 6px;
  font-size: 22px;
  font-weight: 700;
  letter-spacing: 0.3px;
  color: var(--text-1);
}

.login-subtitle {
  margin: 0;
  font-size: 13px;
  color: var(--text-2);
}

.login-form {
  display: flex;
  flex-direction: column;
  gap: 16px;
}

.field {
  display: flex;
  flex-direction: column;
  gap: 6px;
}

.field-label {
  font-size: 13px;
  font-weight: 500;
  color: var(--text-2);
}

.submit-btn {
  margin-top: 6px;
}

.build-sha {
  font-size: 12px;
  color: var(--text-2);
  opacity: 0.75;
  font-variant-numeric: tabular-nums;
}
</style>
