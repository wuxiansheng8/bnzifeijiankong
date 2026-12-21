<script setup lang="ts">
import { ref, computed, watch, onUnmounted } from 'vue'
import { NModal, NButton, NSpin } from 'naive-ui'
import {
  streamAiAnalysis,
  type AiAnalyzeMeta,
  type AiMarketIntel,
  type AiSourceItem,
} from '@/api/http'

const props = defineProps<{
  show: boolean
  symbol: string
  windowMinutes?: number
}>()

const emit = defineEmits<{
  (e: 'update:show', value: boolean): void
}>()

const meta = ref<AiAnalyzeMeta | null>(null)
const intel = ref<AiMarketIntel | null>(null)
const reportText = ref<string>('')
const sources = ref<AiSourceItem[]>([])
const errorMsg = ref<string>('')
const collectingIntel = ref<boolean>(false)
const streaming = ref<boolean>(false)
const fromCache = ref<boolean>(false)

let abortCtrl: AbortController | null = null

function cancelActive(): void {
  if (abortCtrl) {
    abortCtrl.abort()
    abortCtrl = null
  }
  collectingIntel.value = false
  streaming.value = false
}

function formatUsdCompact(val: number | null | undefined, signed = false): string {
  if (typeof val !== 'number' || !Number.isFinite(val)) return '—'
  const abs = Math.abs(val)
  const sign = val < 0 ? '-' : signed && val > 0 ? '+' : ''
  if (abs >= 1_000_000_000) return `${sign}$${(abs / 1_000_000_000).toFixed(2)}B`
  if (abs >= 1_000_000) return `${sign}$${(abs / 1_000_000).toFixed(2)}M`
  if (abs >= 1_000) return `${sign}$${(abs / 1_000).toFixed(1)}K`
  return `${sign}$${abs.toFixed(0)}`
}

function formatPct(val: number | null | undefined): string {
  if (typeof val !== 'number' || !Number.isFinite(val)) return '—'
  const sign = val > 0 ? '+' : ''
  return `${sign}${val.toFixed(2)}%`
}

function escapeHtml(text: string): string {
  return text
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;')
}

/** Lightweight, XSS-safe Markdown renderer for structured AI reports. */
const renderedReportHtml = computed<string>(() => {
  const raw = reportText.value.trim()
  if (!raw) return ''
  const lines = raw.split(/\r?\n/)
  const out: string[] = []
  let inList = false

  const formatInline = (s: string): string => {
    let escaped = escapeHtml(s)
    // Markdown links: [label](https://...) -> safe external anchor
    escaped = escaped.replace(
      /\[([^\]]+)\]\((https?:\/\/[^\s)]+)\)/g,
      '<a class="ai-link" href="$2" target="_blank" rel="noopener noreferrer">$1</a>',
    )
    // Bare https://... URLs not already inside href="..."
    escaped = escaped.replace(
      /(^|[\s(（:：])(https?:\/\/[^\s<)）]+)/g,
      '$1<a class="ai-link" href="$2" target="_blank" rel="noopener noreferrer">$2</a>',
    )
    escaped = escaped.replace(/\*\*(.+?)\*\*/g, '<strong>$1</strong>')
    escaped = escaped.replace(/`([^`]+)`/g, '<code>$1</code>')
    return escaped
  }

  for (const line of lines) {
    const trimmed = line.trim()
    if (!trimmed) {
      if (inList) {
        out.push('</ul>')
        inList = false
      }
      continue
    }
    if (trimmed.startsWith('### ') || trimmed.startsWith('## ')) {
      if (inList) {
        out.push('</ul>')
        inList = false
      }
      const title = trimmed.replace(/^#{2,3}\s+/, '')
      out.push(`<h4 class="ai-sec-title">${formatInline(title)}</h4>`)
    } else if (/^[-*•]\s+/.test(trimmed)) {
      if (!inList) {
        out.push('<ul class="ai-list">')
        inList = true
      }
      out.push(`<li>${formatInline(trimmed.replace(/^[-*•]\s+/, ''))}</li>`)
    } else {
      if (inList) {
        out.push('</ul>')
        inList = false
      }
      out.push(`<p class="ai-para">${formatInline(trimmed)}</p>`)
    }
  }
  if (inList) out.push('</ul>')
  return out.join('')
})

async function runAnalysis(forceRefresh = false): Promise<void> {
  const sym = (props.symbol || '').trim().toUpperCase()
  if (!sym) return
  cancelActive()

  meta.value = null
  intel.value = null
  reportText.value = ''
  sources.value = []
  errorMsg.value = ''
  fromCache.value = false
  collectingIntel.value = true
  streaming.value = true

  const ctrl = new AbortController()
  abortCtrl = ctrl

  try {
    await streamAiAnalysis(
      {
        symbol: sym,
        window_minutes: props.windowMinutes ?? 60,
        force_refresh: forceRefresh,
      },
      {
        onMeta: (m) => {
          meta.value = m
          fromCache.value = m.cached
        },
        onIntel: (data) => {
          intel.value = data
          collectingIntel.value = false
        },
        onDelta: (chunk) => {
          collectingIntel.value = false
          reportText.value += chunk
        },
        onSources: (items) => {
          sources.value = items
        },
        onDone: (info) => {
          fromCache.value = info.cached
          collectingIntel.value = false
          streaming.value = false
        },
        onError: (msg) => {
          errorMsg.value = msg
          collectingIntel.value = false
          streaming.value = false
        },
      },
      ctrl.signal,
    )
  } catch (err: unknown) {
    if ((err as { name?: string })?.name !== 'AbortError') {
      errorMsg.value = err instanceof Error ? err.message : 'AI 分析请求异常'
    }
  } finally {
    if (abortCtrl === ctrl) {
      collectingIntel.value = false
      streaming.value = false
    }
  }
}

watch(
  () => [props.show, props.symbol] as const,
  ([visible, sym]) => {
    if (visible && sym) {
      void runAnalysis(false)
    } else if (!visible) {
      cancelActive()
    }
  },
)

onUnmounted(() => {
  cancelActive()
})
</script>

<template>
  <n-modal
    :show="show"
    preset="card"
    class="ai-analysis-modal"
    :bordered="false"
    @update:show="(val: boolean) => emit('update:show', val)"
    @after-leave="cancelActive"
  >
    <template #header>
      <div class="ai-header">
        <div class="ai-header-left">
          <span class="ai-badge-icon">AI</span>
          <span class="ai-title">AI 异动分析 · {{ symbol }}</span>
          <span
            v-if="intel?.live.window_change_pct !== null && intel?.live.window_change_pct !== undefined"
            class="ai-chg-pill tabular"
            :class="intel.live.window_change_pct >= 0 ? 'pill-up' : 'pill-down'"
          >
            {{ formatPct(intel.live.window_change_pct) }} ({{ intel.window_minutes }}m)
          </span>
          <span v-if="meta?.provider" class="ai-provider-tag">
            {{ meta.provider.name }} · {{ meta.provider.model }}
          </span>
        </div>
        <div class="ai-header-right">
          <n-button
            size="tiny"
            secondary
            type="primary"
            :loading="streaming"
            @click="runAnalysis(true)"
          >
            重新分析
          </n-button>
        </div>
      </div>
    </template>

    <div class="ai-body">
      <!-- 1. 六大所 24h / 近 2h 实时现货与合约成交对比 -->
      <section class="ai-section-card">
        <div class="ai-section-head">
          <span class="ai-section-title">各大所实时现货 / 合约成交对比（每 30 分钟 K 线汇总）</span>
          <span v-if="collectingIntel" class="ai-status-hint">正在并发拉取 7 大所实时数据...</span>
        </div>

        <n-spin :show="collectingIntel && !intel">
          <div v-if="intel && intel.exchanges.length > 0" class="intel-table-wrap">
            <table class="intel-table">
              <thead>
                <tr>
                  <th>交易所</th>
                  <th class="num">现货 24h / 近 2h</th>
                  <th class="num">合约 24h / 近 2h</th>
                  <th class="num">合约/现货比</th>
                  <th class="num">近 2h 放量</th>
                  <th class="num">24h 涨跌</th>
                </tr>
              </thead>
              <tbody>
                <tr v-for="row in intel.exchanges" :key="row.key">
                  <td class="ex-name-cell">
                    <span>{{ row.exchange }}</span>
                    <span v-if="row.is_fut_leader" class="leader-tag leader-fut">合约主战场</span>
                    <span v-if="row.is_spot_leader" class="leader-tag leader-spot">现货主导</span>
                  </td>
                  <td class="num tabular">
                    <template v-if="row.spot_vol_24h !== null">
                      {{ formatUsdCompact(row.spot_vol_24h) }}
                      <span class="sub-vol">/ {{ formatUsdCompact(row.spot_vol_2h) }}</span>
                    </template>
                    <span v-else-if="row.spot_status === 'error'" class="err-tag" :title="row.spot_error || '请求失败'">
                      取数失败
                    </span>
                    <span v-else class="muted-tag">无现货</span>
                  </td>
                  <td class="num tabular">
                    <template v-if="row.fut_vol_24h !== null">
                      {{ formatUsdCompact(row.fut_vol_24h) }}
                      <span class="sub-vol">/ {{ formatUsdCompact(row.fut_vol_2h) }}</span>
                    </template>
                    <span v-else-if="row.fut_status === 'error'" class="err-tag" :title="row.fut_error || '请求失败'">
                      取数失败
                    </span>
                    <span v-else class="muted-tag">无合约</span>
                  </td>
                  <td class="num tabular">
                    {{ row.fut_spot_ratio !== null ? `${row.fut_spot_ratio.toFixed(2)}x` : '—' }}
                  </td>
                  <td
                    class="num tabular"
                    :class="row.spike_2h !== null && row.spike_2h >= 2 ? 'spike-hot' : ''"
                  >
                    {{ row.spike_2h !== null ? `${row.spike_2h.toFixed(1)}x` : '—' }}
                  </td>
                  <td
                    class="num tabular"
                    :class="
                      row.change_24h !== null
                        ? row.change_24h >= 0
                          ? 'pos-val'
                          : 'neg-val'
                        : ''
                    "
                  >
                    {{ formatPct(row.change_24h) }}
                  </td>
                </tr>
              </tbody>
            </table>

            <div class="intel-footer">
              <span v-if="intel.unlisted.length > 0">
                确认未上线：{{ intel.unlisted.join('、') }}
              </span>
              <span v-if="intel.failed_exchanges && intel.failed_exchanges.length > 0" class="err-footer">
                暂时取数失败：{{ intel.failed_exchanges.map((f) => `${f.exchange}(${f.reason})`).join('、') }}
              </span>
              <span v-if="intel.live.rate !== null" class="tabular">
                币安费率：<b>{{ intel.live.rate.toFixed(4) }}%</b>（{{ intel.live.interval_hours ?? '?' }}h）
              </span>
              <span v-if="intel.live.bn_fut_net_2h !== null" class="tabular">
                币安近 2h 合约净流：
                <b :class="intel.live.bn_fut_net_2h >= 0 ? 'pos-val' : 'neg-val'">
                  {{ formatUsdCompact(intel.live.bn_fut_net_2h, true) }}
                </b>
              </span>
            </div>
          </div>
          <div v-else-if="!collectingIntel && !errorMsg" class="empty-intel">
            暂未获取到该交易对的多所行情数据
          </div>
        </n-spin>
      </section>

      <!-- 2. AI 联网研判报告 -->
      <section class="ai-section-card ai-report-card">
        <div class="ai-section-head">
          <div class="ai-report-title-wrap">
            <span class="ai-section-title">AI 联网研判报告</span>
            <span v-if="fromCache" class="cache-pill">3 分钟缓存</span>
            <span v-else-if="streaming && !collectingIntel" class="stream-pill">分析生成中...</span>
          </div>
        </div>

        <div v-if="errorMsg" class="ai-error-box">
          {{ errorMsg }}
        </div>
        <div v-else-if="!reportText && streaming" class="ai-thinking-box">
          {{ collectingIntel ? '正在汇总 7 大所每 30 分钟 K 线与主动买卖数据...' : 'AI 正在联网检索近 24 小时消息并结合量价数据进行分析...' }}
        </div>
        <!-- eslint-disable-next-line vue/no-v-html -->
        <div v-else class="ai-markdown-body" v-html="renderedReportHtml" />

        <div v-if="sources.length > 0" class="ai-sources-bar">
          <span class="ai-sources-label">联网参考来源：</span>
          <a
            v-for="(src, idx) in sources"
            :key="src.url"
            :href="src.url"
            target="_blank"
            rel="noopener noreferrer"
            class="ai-source-pill"
            :title="src.url"
          >
            [{{ idx + 1 }}] {{ src.title }}
          </a>
        </div>
      </section>
    </div>
  </n-modal>
</template>

<style scoped>
.ai-analysis-modal {
  width: min(980px, 94vw);
  max-height: 90vh;
}

.ai-header {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  width: 100%;
  padding-right: 12px;
  flex-wrap: wrap;
}

.ai-header-left {
  display: inline-flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}

.ai-badge-icon {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  padding: 2px 7px;
  border-radius: 6px;
  background: linear-gradient(135deg, #2563eb, #7c3aed);
  color: #ffffff;
  font-size: 11px;
  font-weight: 700;
  letter-spacing: 0.4px;
}

.ai-title {
  font-size: 15px;
  font-weight: 700;
  color: var(--text-1);
}

.ai-chg-pill {
  font-size: 12px;
  font-weight: 600;
  padding: 2px 8px;
  border-radius: 999px;
}

.pill-up {
  color: #16a34a;
  background: rgba(22, 163, 74, 0.12);
}

.pill-down {
  color: #ef4444;
  background: rgba(239, 68, 68, 0.12);
}

.ai-provider-tag {
  font-size: 12px;
  color: var(--text-2);
}

.ai-body {
  display: flex;
  flex-direction: column;
  gap: 12px;
  max-height: calc(84vh - 76px);
  overflow-y: auto;
  padding-right: 2px;
}

.ai-section-card {
  border: 1px solid var(--glass-border);
  border-radius: 12px;
  padding: 12px 14px;
  background: rgba(148, 163, 184, 0.05);
}

.ai-section-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  margin-bottom: 10px;
}

.ai-section-title {
  font-size: 13px;
  font-weight: 600;
  color: var(--text-1);
}

.ai-status-hint {
  font-size: 12px;
  color: var(--text-2);
}

.intel-table-wrap {
  width: 100%;
  overflow-x: auto;
}

.intel-table {
  width: 100%;
  border-collapse: collapse;
  font-size: 12.5px;
  white-space: nowrap;
}

.intel-table th,
.intel-table td {
  padding: 7px 8px;
  text-align: left;
  border-bottom: 1px solid rgba(148, 163, 184, 0.14);
}

.intel-table th {
  font-size: 11.5px;
  color: var(--text-2);
  font-weight: 600;
}

.intel-table th.num,
.intel-table td.num {
  text-align: right;
}

.ex-name-cell {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  font-weight: 600;
}

.leader-tag {
  font-size: 10px;
  font-weight: 600;
  padding: 1px 5px;
  border-radius: 4px;
}

.leader-fut {
  color: #2563eb;
  background: rgba(37, 99, 235, 0.12);
}

.leader-spot {
  color: #16a34a;
  background: rgba(22, 163, 74, 0.12);
}

.sub-vol {
  color: var(--text-2);
  font-size: 11.5px;
}

.muted-tag {
  color: var(--text-2);
  font-size: 11.5px;
  opacity: 0.75;
}

.err-tag {
  color: #d97706;
  font-size: 11.5px;
}

.err-footer {
  color: #d97706;
}

.spike-hot {
  color: #d97706;
  font-weight: 700;
}

.pos-val {
  color: #16a34a;
  font-weight: 600;
}

.neg-val {
  color: #ef4444;
  font-weight: 600;
}

.tabular {
  font-variant-numeric: tabular-nums;
}

.intel-footer {
  display: flex;
  flex-wrap: wrap;
  gap: 12px;
  margin-top: 8px;
  font-size: 11.5px;
  color: var(--text-2);
}

.empty-intel,
.ai-thinking-box {
  padding: 18px 8px;
  text-align: center;
  font-size: 13px;
  color: var(--text-2);
}

.ai-report-title-wrap {
  display: inline-flex;
  align-items: center;
  gap: 8px;
}

.cache-pill {
  font-size: 11px;
  padding: 1px 7px;
  border-radius: 999px;
  color: #2563eb;
  background: rgba(37, 99, 235, 0.12);
}

.stream-pill {
  font-size: 11px;
  padding: 1px 7px;
  border-radius: 999px;
  color: #16a34a;
  background: rgba(22, 163, 74, 0.12);
}

.ai-error-box {
  padding: 12px;
  border-radius: 8px;
  background: rgba(239, 68, 68, 0.08);
  border: 1px solid rgba(239, 68, 68, 0.28);
  color: #ef4444;
  font-size: 13px;
  line-height: 1.5;
}

.ai-markdown-body {
  font-size: 13.5px;
  line-height: 1.7;
  color: var(--text-1);
}

.ai-markdown-body :deep(.ai-sec-title) {
  margin: 12px 0 6px;
  font-size: 14px;
  font-weight: 700;
  color: var(--text-1);
}

.ai-markdown-body :deep(.ai-sec-title:first-child) {
  margin-top: 2px;
}

.ai-markdown-body :deep(.ai-para) {
  margin: 4px 0 8px;
}

.ai-markdown-body :deep(.ai-list) {
  margin: 4px 0 8px;
  padding-left: 18px;
}

.ai-markdown-body :deep(.ai-list li) {
  margin: 3px 0;
}

.ai-markdown-body :deep(code) {
  font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
  font-size: 12px;
  padding: 1px 4px;
  border-radius: 4px;
  background: rgba(148, 163, 184, 0.16);
}

.ai-markdown-body :deep(.ai-link) {
  color: #2563eb;
  text-decoration: underline;
  text-underline-offset: 2px;
  word-break: break-all;
}

.ai-sources-bar {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 6px;
  margin-top: 12px;
  padding-top: 10px;
  border-top: 1px dashed var(--glass-border);
}

.ai-sources-label {
  font-size: 11.5px;
  font-weight: 600;
  color: var(--text-2);
}

.ai-source-pill {
  display: inline-block;
  max-width: 260px;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  font-size: 11.5px;
  padding: 2px 8px;
  border-radius: 999px;
  color: #2563eb;
  background: rgba(37, 99, 235, 0.08);
  border: 1px solid rgba(37, 99, 235, 0.22);
  text-decoration: none;
}

.ai-source-pill:hover {
  background: rgba(37, 99, 235, 0.16);
}
</style>
