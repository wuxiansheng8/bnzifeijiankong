<script setup lang="ts">
import { ref, reactive, onMounted } from 'vue'
import {
  NButton,
  NCollapse,
  NCollapseItem,
  NInput,
  NModal,
  NPopconfirm,
  NSelect,
  NSpace,
  NSwitch,
  NTag,
  useMessage,
} from 'naive-ui'
import GlassCard from '@/components/GlassCard.vue'
import { api, type AiApiFormat, type AiProviderItem } from '@/api/http'

const message = useMessage()

const providers = ref<AiProviderItem[]>([])
const loading = ref<boolean>(false)
const testingId = ref<string | null>(null)

const modalVisible = ref<boolean>(false)
const editingId = ref<string | null>(null)
const saving = ref<boolean>(false)
const fetchingModels = ref<boolean>(false)
const modalTesting = ref<boolean>(false)
const modelOptions = ref<Array<{ label: string; value: string }>>([])

const form = reactive({
  name: '',
  base_url: '',
  api_key: '',
  api_format: 'auto' as AiApiFormat,
  model: '',
  enable_web_search: true,
  is_default: false,
  custom_prompt: '',
})

const formatOptions: Array<{ label: string; value: AiApiFormat }> = [
  { label: '自动识别（推荐）', value: 'auto' },
  { label: 'OpenAI Chat (/v1/chat/completions)', value: 'openai_chat' },
  { label: 'OpenAI Responses (/v1/responses · 支持联网工具)', value: 'openai_responses' },
  { label: 'Anthropic (/v1/messages)', value: 'anthropic' },
  { label: 'Gemini 原生接口', value: 'gemini' },
]

function formatLabel(fmt: string): string {
  const map: Record<string, string> = {
    auto: '自动',
    openai_chat: 'OpenAI Chat',
    openai_responses: 'OpenAI Responses',
    anthropic: 'Anthropic',
    gemini: 'Gemini',
  }
  return map[fmt] || fmt
}

function extractErr(err: unknown, fallback: string): string {
  if (typeof err === 'object' && err !== null) {
    const maybe = err as { response?: { data?: { detail?: string } }; message?: string }
    if (maybe.response?.data?.detail) return maybe.response.data.detail
    if (maybe.message) return maybe.message
  }
  return fallback
}

async function loadProviders(): Promise<void> {
  loading.value = true
  try {
    const res = await api.aiProviders()
    providers.value = res.items ?? []
  } catch {
    // ignore load error
  } finally {
    loading.value = false
  }
}

function openAddModal(): void {
  editingId.value = null
  form.name = ''
  form.base_url = ''
  form.api_key = ''
  form.api_format = 'auto'
  form.model = ''
  form.enable_web_search = true
  form.is_default = providers.value.length === 0
  form.custom_prompt = ''
  modelOptions.value = []
  modalVisible.value = true
}

function openEditModal(item: AiProviderItem): void {
  editingId.value = item.id
  form.name = item.name
  form.base_url = item.base_url
  form.api_key = ''
  form.api_format = item.api_format
  form.model = item.model
  form.enable_web_search = item.enable_web_search
  form.is_default = item.is_default
  form.custom_prompt = item.custom_prompt ?? ''
  modelOptions.value = item.model ? [{ label: item.model, value: item.model }] : []
  modalVisible.value = true
}

async function handleFetchModels(): Promise<void> {
  if (!form.base_url.trim()) {
    message.warning('请先填写 Base URL')
    return
  }
  if (!editingId.value && !form.api_key.trim()) {
    message.warning('请先填写 API Key')
    return
  }
  fetchingModels.value = true
  try {
    const res = await api.fetchAiModels({
      provider_id: editingId.value ?? undefined,
      base_url: form.base_url.trim(),
      api_key: form.api_key.trim() || undefined,
      api_format: form.api_format,
    })
    const list = res.models ?? []
    modelOptions.value = list.map((m) => ({ label: m, value: m }))
    if (list.length === 0) {
      message.warning('该中转站返回了空模型列表，请手动输入模型名称')
    } else {
      message.success(`已拉取 ${list.length} 个可用模型`)
      if (!form.model && list.length > 0) {
        form.model = list[0]
      }
    }
  } catch (err: unknown) {
    message.error(extractErr(err, '拉取模型列表失败，请检查地址或手动输入模型名'))
  } finally {
    fetchingModels.value = false
  }
}

async function handleModalTest(): Promise<void> {
  if (!form.base_url.trim() || !form.model.trim()) {
    message.warning('请先填写 Base URL 和模型名称')
    return
  }
  if (!editingId.value && !form.api_key.trim()) {
    message.warning('请先填写 API Key')
    return
  }
  modalTesting.value = true
  try {
    const res = await api.testAiProvider({
      provider_id: editingId.value ?? undefined,
      base_url: form.base_url.trim(),
      api_key: form.api_key.trim() || undefined,
      api_format: form.api_format,
      model: form.model.trim(),
      enable_web_search: form.enable_web_search,
    })
    message.success(`连接成功（${res.resolved_format} · ${res.latency_ms}ms）`)
  } catch (err: unknown) {
    message.error(extractErr(err, '连接测试失败'))
  } finally {
    modalTesting.value = false
  }
}

async function handleLoadDefaultPrompt(): Promise<void> {
  try {
    const res = await api.aiDefaultPrompt()
    form.custom_prompt = res.prompt
    message.info('已载入默认内置提示词，可直接修改或清空恢复默认')
  } catch {
    message.error('获取默认提示词失败')
  }
}

async function handleSave(): Promise<void> {
  if (!form.name.trim()) {
    message.warning('请填写中转站备注名称（方便区分不同中转站）')
    return
  }
  if (!form.base_url.trim()) {
    message.warning('请填写 Base URL')
    return
  }
  if (!editingId.value && !form.api_key.trim()) {
    message.warning('请填写 API Key')
    return
  }
  if (!form.model.trim()) {
    message.warning('请选择或填写模型名称')
    return
  }

  saving.value = true
  try {
    if (editingId.value) {
      await api.updateAiProvider(editingId.value, {
        name: form.name.trim(),
        base_url: form.base_url.trim(),
        ...(form.api_key.trim() ? { api_key: form.api_key.trim() } : {}),
        api_format: form.api_format,
        model: form.model.trim(),
        enable_web_search: form.enable_web_search,
        is_default: form.is_default,
        custom_prompt: form.custom_prompt.trim() || null,
      })
      message.success('AI 配置已更新')
    } else {
      await api.createAiProvider({
        name: form.name.trim(),
        base_url: form.base_url.trim(),
        api_key: form.api_key.trim(),
        api_format: form.api_format,
        model: form.model.trim(),
        enable_web_search: form.enable_web_search,
        is_default: form.is_default,
        custom_prompt: form.custom_prompt.trim() || null,
      })
      message.success('AI 配置已添加')
    }
    modalVisible.value = false
    await loadProviders()
  } catch (err: unknown) {
    message.error(extractErr(err, '保存失败'))
  } finally {
    saving.value = false
  }
}

async function handleSetDefault(item: AiProviderItem): Promise<void> {
  try {
    await api.setDefaultAiProvider(item.id)
    message.success(`已切换默认 AI 为「${item.name}」`)
    await loadProviders()
  } catch (err: unknown) {
    message.error(extractErr(err, '切换默认失败'))
  }
}

async function handleQuickTest(item: AiProviderItem): Promise<void> {
  testingId.value = item.id
  try {
    const res = await api.testAiProvider({ provider_id: item.id })
    message.success(`「${item.name}」连接正常（${res.resolved_format} · ${res.latency_ms}ms）`)
  } catch (err: unknown) {
    message.error(extractErr(err, `「${item.name}」测试失败`))
  } finally {
    testingId.value = null
  }
}

async function handleDelete(item: AiProviderItem): Promise<void> {
  try {
    await api.deleteAiProvider(item.id)
    message.success(`已删除「${item.name}」`)
    await loadProviders()
  } catch (err: unknown) {
    message.error(extractErr(err, '删除失败'))
  }
}

onMounted(() => {
  void loadProviders()
})
</script>

<template>
  <GlassCard title="AI 异动分析配置（支持多中转站）">
    <template #extra>
      <n-button size="small" type="primary" ghost @click="openAddModal">
        添加 AI 接口
      </n-button>
    </template>

    <div v-if="providers.length === 0 && !loading" class="ai-empty">
      尚未配置 AI 中转站。添加后即可在「资费监控」「价格异动」和「四图详情」中一键调用 AI 联网排查暴涨/暴跌原因。
    </div>

    <div v-else class="ai-provider-list">
      <div
        v-for="item in providers"
        :key="item.id"
        class="ai-provider-row"
        :class="{ 'is-default': item.is_default }"
      >
        <div class="ai-provider-info">
          <div class="ai-provider-title">
            <span class="ai-provider-name">{{ item.name }}</span>
            <n-tag v-if="item.is_default" size="small" type="success" :bordered="false">
              当前默认
            </n-tag>
            <n-tag size="small" :bordered="false">
              {{ formatLabel(item.api_format) }}
            </n-tag>
            <n-tag v-if="item.enable_web_search" size="small" type="info" :bordered="false">
              联网
            </n-tag>
          </div>
          <div class="ai-provider-sub">
            <span class="mono-text">{{ item.model }}</span>
            <span class="sep">·</span>
            <span class="url-text">{{ item.base_url }}</span>
          </div>
        </div>

        <n-space :size="6" align="center">
          <n-button
            v-if="!item.is_default"
            size="tiny"
            type="primary"
            secondary
            @click="handleSetDefault(item)"
          >
            设为默认
          </n-button>
          <n-button
            size="tiny"
            secondary
            :loading="testingId === item.id"
            @click="handleQuickTest(item)"
          >
            测试
          </n-button>
          <n-button size="tiny" secondary @click="openEditModal(item)">
            编辑
          </n-button>
          <n-popconfirm
            positive-text="确认删除"
            negative-text="取消"
            @positive-click="handleDelete(item)"
          >
            <template #trigger>
              <n-button size="tiny" type="error" secondary>
                删除
              </n-button>
            </template>
            确定删除 AI 配置「{{ item.name }}」？
          </n-popconfirm>
        </n-space>
      </div>
    </div>

    <n-modal
      v-model:show="modalVisible"
      preset="card"
      :title="editingId ? '编辑 AI 中转站配置' : '添加 AI 中转站配置'"
      style="width: min(560px, 94vw)"
    >
      <div class="ai-form">
        <div class="ai-field">
          <label>中转站备注 *</label>
          <n-input v-model:value="form.name" placeholder="例如：中转站A-GPT主力 / 官方API" />
        </div>

        <div class="ai-field">
          <label>Base URL *</label>
          <n-input
            v-model:value="form.base_url"
            placeholder="例如：https://api.example.com/v1"
          />
        </div>

        <div class="ai-field">
          <label>API Key {{ editingId ? '（留空表示不修改）' : '*' }}</label>
          <n-input
            v-model:value="form.api_key"
            type="password"
            show-password-on="click"
            :placeholder="editingId ? '已加密保存，如需更换请重新输入' : 'sk-...'"
          />
        </div>

        <div class="ai-field">
          <label>接口格式</label>
          <n-select v-model:value="form.api_format" :options="formatOptions" />
        </div>

        <div class="ai-field">
          <div class="ai-field-head">
            <label>模型名称 *</label>
            <n-button
              size="tiny"
              type="primary"
              text
              :loading="fetchingModels"
              @click="handleFetchModels"
            >
              拉取模型列表
            </n-button>
          </div>
          <n-input
            v-model:value="form.model"
            placeholder="手填或点击上方拉取，如 gpt-5 / gpt-4o-search-preview"
          />
          <n-select
            v-if="modelOptions.length > 0"
            v-model:value="form.model"
            filterable
            :options="modelOptions"
            placeholder="从拉取结果快速选择模型"
            style="margin-top: 6px"
          />
        </div>

        <div class="ai-switch-row">
          <div class="ai-switch-item">
            <n-switch v-model:value="form.enable_web_search" />
            <span>启用联网搜索工具（Responses / Gemini 生效）</span>
          </div>
          <div class="ai-switch-item">
            <n-switch v-model:value="form.is_default" />
            <span>设为默认</span>
          </div>
        </div>

        <n-collapse>
          <n-collapse-item title="高级：自定义系统提示词（留空则使用内置专业提示词）" name="prompt">
            <div style="margin-bottom: 6px; display: flex; justify-content: flex-end">
              <n-button size="tiny" text type="primary" @click="handleLoadDefaultPrompt">
                载入默认内置提示词
              </n-button>
            </div>
            <n-input
              v-model:value="form.custom_prompt"
              type="textarea"
              :rows="5"
              placeholder="留空即自动使用系统内置的 4 段异动分析提示词（支持近 24h 消息核查 + 6 大所 30m 量价分析）"
            />
          </n-collapse-item>
        </n-collapse>
      </div>

      <template #footer>
        <div class="ai-modal-footer">
          <n-button secondary :loading="modalTesting" @click="handleModalTest">
            测试连接
          </n-button>
          <n-space :size="8">
            <n-button @click="modalVisible = false">取消</n-button>
            <n-button type="primary" :loading="saving" @click="handleSave">
              保存
            </n-button>
          </n-space>
        </div>
      </template>
    </n-modal>
  </GlassCard>
</template>

<style scoped>
.ai-empty {
  padding: 14px 4px;
  font-size: 13px;
  color: var(--text-2);
}

.ai-provider-list {
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.ai-provider-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  padding: 10px 12px;
  border-radius: 10px;
  border: 1px solid var(--glass-border);
  background: rgba(148, 163, 184, 0.05);
  flex-wrap: wrap;
}

.ai-provider-row.is-default {
  border-color: rgba(37, 99, 235, 0.35);
  background: rgba(37, 99, 235, 0.06);
}

.ai-provider-info {
  display: flex;
  flex-direction: column;
  gap: 4px;
  min-width: 0;
}

.ai-provider-title {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  flex-wrap: wrap;
}

.ai-provider-name {
  font-weight: 600;
  font-size: 13.5px;
  color: var(--text-1);
}

.ai-provider-sub {
  font-size: 12px;
  color: var(--text-2);
  display: inline-flex;
  align-items: center;
  gap: 6px;
  flex-wrap: wrap;
}

.mono-text {
  font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
}

.url-text {
  opacity: 0.85;
  word-break: break-all;
}

.ai-form {
  display: flex;
  flex-direction: column;
  gap: 12px;
}

.ai-field {
  display: flex;
  flex-direction: column;
  gap: 5px;
}

.ai-field label {
  font-size: 12.5px;
  font-weight: 600;
  color: var(--text-2);
}

.ai-field-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
}

.ai-switch-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  flex-wrap: wrap;
  padding-top: 2px;
}

.ai-switch-item {
  display: inline-flex;
  align-items: center;
  gap: 8px;
  font-size: 12.5px;
  color: var(--text-2);
}

.ai-modal-footer {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
}
</style>
