<template>
  <div class="settings-page">
    <div class="settings-stack">
      <!-- ① 币安 API 多账户 -->
      <GlassCard title="币安 API 多账户">
        <template #extra>
          <n-button type="primary" size="small" @click="openCreateModal">
            + 添加账户
          </n-button>
        </template>

        <n-data-table
          :columns="accountColumns"
          :data="accounts"
          :loading="accountsLoading"
          :bordered="false"
          :row-key="(row: AccountItem) => row.id"
          size="small"
          class="accounts-table"
        />
      </GlassCard>

      <!-- ② 告警阈值（按周期独立配置） -->
      <GlassCard title="资费告警阈值（按周期配置）">
        <div class="threshold-matrix">
          <div class="threshold-matrix-head">
            <span>周期</span>
            <span>告警开关</span>
            <span>负费率阈值（≤）</span>
            <span>正费率阈值（≥）</span>
          </div>

          <div
            v-for="row in intervalRows"
            :key="row.key"
            class="threshold-matrix-row"
            :class="{ disabled: !settingsForm.interval_thresholds[row.key].enabled }"
          >
            <span class="interval-label">{{ row.label }}</span>
            <div class="switch-cell">
              <n-switch v-model:value="settingsForm.interval_thresholds[row.key].enabled" />
              <span class="switch-state">
                {{ settingsForm.interval_thresholds[row.key].enabled ? '开' : '关' }}
              </span>
            </div>
            <div>
              <n-input-number
                v-model:value="settingsForm.interval_thresholds[row.key].neg"
                :step="0.05"
                :precision="2"
                clearable
                :disabled="!settingsForm.interval_thresholds[row.key].enabled"
                class="threshold-input"
                placeholder="留空关闭"
              >
                <template #suffix>%</template>
              </n-input-number>
            </div>
            <div>
              <n-input-number
                v-model:value="settingsForm.interval_thresholds[row.key].pos"
                :step="0.05"
                :precision="2"
                clearable
                :disabled="!settingsForm.interval_thresholds[row.key].enabled"
                class="threshold-input"
                placeholder="留空关闭"
              >
                <template #suffix>%</template>
              </n-input-number>
            </div>
          </div>
        </div>
        <div class="muted-note">
          每个结算周期可独立开关与设置正/负费率阈值（留空表示关闭该方向）；按各交易对自身结算周期冷却，每个周期只报 1 次
        </div>
      </GlassCard>

      <!-- ②-B 价格异动告警 -->
      <GlassCard title="价格异动告警">
        <template #extra>
          <div class="price-card-extra">
            <span class="switch-cell">
              <span class="switch-state">启用价格异动监控</span>
              <n-switch v-model:value="settingsForm.price_alert_config.enabled" size="small" />
            </span>
            <n-button
              size="small"
              type="primary"
              secondary
              :disabled="!settingsForm.price_alert_config.enabled || settingsForm.price_alert_config.rules.length >= MAX_PRICE_RULES"
              @click="addPriceAlertRule"
            >
              + 添加规则 ({{ settingsForm.price_alert_config.rules.length }} / {{ MAX_PRICE_RULES }})
            </n-button>
          </div>
        </template>

        <div class="price-rules-matrix" :class="{ 'master-disabled': !settingsForm.price_alert_config.enabled }">
          <div class="price-rules-head">
            <span>监控类型 / 窗口</span>
            <span>开关</span>
            <span>涨幅阈值（≥）</span>
            <span>跌幅阈值（≤）</span>
            <span>重复提醒</span>
            <span class="align-right">操作</span>
          </div>

          <div
            v-for="(rule, idx) in settingsForm.price_alert_config.rules"
            :key="rule.id"
            class="price-rules-row"
            :class="{ disabled: !settingsForm.price_alert_config.enabled || !rule.enabled }"
          >
            <div class="rule-window-cell">
              <n-select
                v-model:value="rule.mode"
                :options="priceRuleModeOptions"
                size="small"
                class="rule-mode-select"
                :disabled="!settingsForm.price_alert_config.enabled || !rule.enabled"
                @update:value="(val: 'rolling' | 'daily') => handleRuleModeChange(rule, val)"
              />
              <n-input-number
                v-if="rule.mode === 'rolling'"
                v-model:value="rule.window_minutes"
                :min="1"
                :max="1440"
                :step="5"
                size="small"
                :disabled="!settingsForm.price_alert_config.enabled || !rule.enabled"
                class="rule-win-input"
              >
                <template #suffix>分钟</template>
              </n-input-number>
              <span v-else class="daily-anchor-pill" title="对比最近一次北京时间 08:00 价格">
                每日 08:00
              </span>
            </div>

            <div class="switch-cell">
              <n-switch
                v-model:value="rule.enabled"
                size="small"
                :disabled="!settingsForm.price_alert_config.enabled"
              />
              <span class="switch-state">{{ rule.enabled ? '开' : '关' }}</span>
            </div>

            <n-input-number
              v-model:value="rule.up_threshold"
              :step="1"
              :precision="2"
              size="small"
              clearable
              :disabled="!settingsForm.price_alert_config.enabled || !rule.enabled"
              class="rule-num-input"
              placeholder="留空关闭"
            >
              <template #suffix>%</template>
            </n-input-number>

            <n-input-number
              v-model:value="rule.down_threshold"
              :step="1"
              :precision="2"
              size="small"
              clearable
              :disabled="!settingsForm.price_alert_config.enabled || !rule.enabled"
              class="rule-num-input"
              placeholder="留空关闭"
            >
              <template #suffix>%</template>
            </n-input-number>

            <n-input-number
              v-model:value="rule.cooldown_minutes"
              :min="1"
              :max="1440"
              :step="5"
              size="small"
              :disabled="!settingsForm.price_alert_config.enabled || !rule.enabled"
              class="rule-num-input"
            >
              <template #suffix>分钟</template>
            </n-input-number>

            <div class="rule-action-cell">
              <button
                type="button"
                class="rule-del-btn"
                :disabled="!settingsForm.price_alert_config.enabled || settingsForm.price_alert_config.rules.length <= 1"
                :title="settingsForm.price_alert_config.rules.length <= 1 ? '至少保留 1 条规则' : '删除该规则'"
                @click="removePriceAlertRule(idx)"
              >
                ×
              </button>
            </div>
          </div>
        </div>

        <div class="muted-note">
          可自由添加最多 {{ MAX_PRICE_RULES }} 条规则，支持自定义滚动分钟数或「今日(08:00)」日线对比；涨幅/跌幅留空关闭单边。≤ 60 分钟走内存秒级监控，&gt; 60 分钟与日线复用数据库索引切片，不额外占内存。
        </div>
      </GlassCard>

      <!-- ③ Telegram -->
      <GlassCard title="Telegram">
        <template #extra>
          <n-button
            size="small"
            secondary
            :loading="testingTelegram"
            @click="handleTestTelegram"
          >
            检测
          </n-button>
        </template>

        <n-form label-placement="left" label-width="130" class="settings-form">
          <n-form-item label="启用通知">
            <n-switch v-model:value="settingsForm.tg_enabled" />
          </n-form-item>

          <n-form-item label="Bot Token">
            <n-input
              v-model:value="settingsForm.tg_bot_token"
              type="password"
              show-password-on="click"
              placeholder="已保存则留空表示不修改"
              autocomplete="new-password"
            />
          </n-form-item>

          <n-form-item label="Chat ID">
            <n-input
              v-model:value="settingsForm.tg_chat_id"
              placeholder="例如 -1001234567890"
            />
          </n-form-item>
        </n-form>
      </GlassCard>

      <!-- ④ FlashDuty 电话告警 -->
      <GlassCard title="FlashDuty 电话告警">
        <template #extra>
          <n-button
            size="small"
            secondary
            :loading="testingFlashduty"
            @click="handleTestFlashduty"
          >
            检测
          </n-button>
        </template>

        <n-form label-placement="left" label-width="130" class="settings-form">
          <n-form-item label="启用电话告警">
            <n-switch v-model:value="settingsForm.flashduty_enabled" />
          </n-form-item>

          <n-form-item label="Integration Key">
            <n-input
              :value="settingsForm.flashduty_integration_key"
              type="password"
              show-password-on="click"
              placeholder="已保存则留空表示不修改，支持粘贴完整 URL 自动提取"
              autocomplete="new-password"
              @update:value="handleFlashdutyKeyInput"
            />
          </n-form-item>
        </n-form>
        <div class="muted-note">
          本系统只推送告警事件，电话由 FlashDuty 平台分派策略触发；触发后 20 秒自动补发 Ok 关灯
        </div>
      </GlassCard>

      <!-- ⑤ 免打扰 -->
      <GlassCard title="免打扰">
        <n-form label-placement="left" label-width="130" class="settings-form">
          <n-form-item label="启用免打扰">
            <n-switch v-model:value="settingsForm.dnd_enabled" />
          </n-form-item>

          <n-form-item label="开始时间">
            <n-time-picker
              v-model:formatted-value="settingsForm.dnd_start"
              format="HH:mm"
              value-format="HH:mm"
              clearable
            />
          </n-form-item>

          <n-form-item label="结束时间">
            <n-time-picker
              v-model:formatted-value="settingsForm.dnd_end"
              format="HH:mm"
              value-format="HH:mm"
              clearable
            />
          </n-form-item>
        </n-form>

        <n-alert type="info" :show-icon="true" class="dnd-alert">
          免打扰期间仅静音 FlashDuty 电话，Telegram 照常发送；该行为固定，不提供开关
        </n-alert>
      </GlassCard>

      <!-- 6. AI 异动分析配置（独立保存，无需点底部全局保存） -->
      <AiProvidersCard />
    </div>

    <!-- 底部固定保存栏 -->
    <div class="save-bar glass">
      <span class="save-bar-tip">修改后请点击右侧按钮保存全局配置</span>
      <n-button
        type="primary"
        :loading="savingSettings"
        :disabled="loadingSettings"
        @click="handleSaveSettings"
      >
        保存设置
      </n-button>
    </div>

    <!-- 添加 / 编辑币安账户弹窗 -->
    <n-modal
      v-model:show="accountModalVisible"
      preset="card"
      :title="editingAccount ? '编辑币安账户' : '添加币安账户'"
      class="account-modal"
      :mask-closable="false"
    >
      <n-form label-placement="left" label-width="100">
        <n-form-item label="备注" required>
          <n-input
            v-model:value="accountForm.label"
            placeholder="例如：主账户 / 资金费率套利"
          />
        </n-form-item>

        <n-form-item label="API Key" :required="!editingAccount">
          <n-input
            v-model:value="accountForm.api_key"
            :placeholder="editingAccount ? '留空表示不修改' : '请输入币安 API Key'"
          />
        </n-form-item>

        <n-form-item label="API Secret" :required="!editingAccount">
          <n-input
            v-model:value="accountForm.api_secret"
            type="password"
            show-password-on="click"
            autocomplete="new-password"
            :placeholder="editingAccount ? '留空表示不修改' : '请输入币安 API Secret'"
          />
        </n-form-item>
      </n-form>

      <div v-if="permissionAlerts.length > 0" class="permission-alerts">
        <n-alert
          v-for="(item, idx) in permissionAlerts"
          :key="idx"
          :type="item.type"
          :show-icon="true"
        >
          {{ item.text }}
        </n-alert>
      </div>

      <template #footer>
        <div class="modal-footer">
          <n-button
            secondary
            :loading="testingAccount"
            @click="handleTestAccount"
          >
            检测
          </n-button>
          <n-space :size="10">
            <n-button @click="accountModalVisible = false">取消</n-button>
            <n-button
              type="primary"
              :loading="savingAccount"
              :disabled="isAccountSaveDisabled"
              @click="handleSaveAccount"
            >
              保存
            </n-button>
          </n-space>
        </div>
      </template>
    </n-modal>
  </div>
</template>

<script setup lang="ts">
import { computed, h, onMounted, reactive, ref } from 'vue';
import {
  NAlert,
  NButton,
  NDataTable,
  NForm,
  NFormItem,
  NInput,
  NInputNumber,
  NModal,
  NSelect,
  NSpace,
  NSwitch,
  NTag,
  NTimePicker,
  NTooltip,
  useDialog,
  useMessage,
  type DataTableColumns,
} from 'naive-ui';
import GlassCard from '@/components/GlassCard.vue';
import AiProvidersCard from '@/components/AiProvidersCard.vue';
import {
  api,
  type AccountItem,
  type AccountUpdatePayload,
  type PermissionsResult,
} from '@/api/http';

type IntervalKey = '8' | '4' | '1';

interface IntervalThresholdConfig {
  enabled: boolean;
  neg: number | null;
  pos: number | null;
}

interface PriceAlertRuleForm {
  id: string;
  mode: 'rolling' | 'daily';
  window_minutes: number | null;
  enabled: boolean;
  up_threshold: number | null;
  down_threshold: number | null;
  cooldown_minutes: number | null;
}

interface PriceAlertFormConfig {
  enabled: boolean;
  rules: PriceAlertRuleForm[];
}

const MAX_PRICE_RULES = 5;
const priceRuleModeOptions = [
  { label: '滚动窗口', value: 'rolling' as const },
  { label: '今日(08:00)', value: 'daily' as const },
];

interface SettingsFormState {
  interval_thresholds: Record<IntervalKey, IntervalThresholdConfig>;
  price_alert_config: PriceAlertFormConfig;
  tg_enabled: boolean;
  tg_bot_token: string;
  tg_chat_id: string;
  flashduty_enabled: boolean;
  flashduty_integration_key: string;
  dnd_enabled: boolean;
  dnd_start: string | null;
  dnd_end: string | null;
}

const intervalRows: { key: IntervalKey; label: string }[] = [
  { key: '8', label: '8 小时' },
  { key: '4', label: '4 小时' },
  { key: '1', label: '1 小时' },
];

interface AccountFormState {
  label: string;
  api_key: string;
  api_secret: string;
} 

interface PermissionAlertItem {
  type: 'error' | 'warning' | 'success';
  text: string;
}

const message = useMessage();
const dialog = useDialog();

const loadingSettings = ref(false);
const savingSettings = ref(false);
const testingTelegram = ref(false);
const testingFlashduty = ref(false);

const accounts = ref<AccountItem[]>([]);
const accountsLoading = ref(false);
const togglingAccountId = ref<string | null>(null);

const accountModalVisible = ref(false);
const editingAccount = ref<AccountItem | null>(null);
const testingAccount = ref(false);
const savingAccount = ref(false);
const testResult = ref<PermissionsResult | null>(null);

const settingsForm = reactive<SettingsFormState>({
  interval_thresholds: {
    '8': { enabled: true, neg: -2, pos: null },
    '4': { enabled: true, neg: -1, pos: null },
    '1': { enabled: false, neg: -0.25, pos: null },
  },
  price_alert_config: {
    enabled: false,
    rules: [
      {
        id: 'r1',
        mode: 'rolling',
        window_minutes: 60,
        enabled: true,
        up_threshold: 30,
        down_threshold: -30,
        cooldown_minutes: 30,
      },
    ],
  },
  tg_enabled: false,
  tg_bot_token: '',
  tg_chat_id: '',
  flashduty_enabled: false,
  flashduty_integration_key: '',
  dnd_enabled: false,
  dnd_start: '23:00',
  dnd_end: '08:00',
});

const accountForm = reactive<AccountFormState>({
  label: '',
  api_key: '',
  api_secret: '',
});

function getErrorMessage(err: unknown, fallback: string): string {
  if (typeof err === 'object' && err !== null) {
    const maybeErr = err as {
      response?: { data?: { detail?: unknown; message?: unknown } };
      message?: unknown;
    };
    const detail = maybeErr.response?.data?.detail;
    if (typeof detail === 'string' && detail.trim()) {
      return detail;
    }
    const respMsg = maybeErr.response?.data?.message;
    if (typeof respMsg === 'string' && respMsg.trim()) {
      return respMsg;
    }
    if (typeof maybeErr.message === 'string' && maybeErr.message.trim()) {
      return maybeErr.message;
    }
  }
  return fallback;
}

function asBoolean(val: unknown, fallback = false): boolean {
  return typeof val === 'boolean' ? val : fallback;
}

function asNumber(val: unknown, fallback: number): number {
  return typeof val === 'number' && Number.isFinite(val) ? val : fallback;
}

function asNullableNumber(val: unknown): number | null {
  return typeof val === 'number' && Number.isFinite(val) ? val : null;
}

function asString(val: unknown, fallback = ''): string {
  return typeof val === 'string' ? val : fallback;
}

function asNullableString(val: unknown): string | null {
  return typeof val === 'string' && val.trim() !== '' ? val : null;
}

function formatTimestamp(ts: number | null): string {
  if (!ts) return '—';
  const ms = ts > 1e12 ? ts : ts * 1000;
  const d = new Date(ms);
  if (Number.isNaN(d.getTime())) return '—';
  const pad = (n: number): string => String(n).padStart(2, '0');
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())} ${pad(d.getHours())}:${pad(d.getMinutes())}:${pad(d.getSeconds())}`;
}

function parsePermissions(
  raw: PermissionsResult | string | null | undefined,
): Partial<PermissionsResult> | null {
  if (!raw) return null;
  if (typeof raw === 'object') {
    return raw as Partial<PermissionsResult>;
  }
  try {
    const parsed: unknown = JSON.parse(raw);
    if (typeof parsed === 'object' && parsed !== null) {
      return parsed as Partial<PermissionsResult>;
    }
    return null;
  } catch {
    return null;
  }
}

function getPermissionBadge(raw: PermissionsResult | string | null | undefined): {
  type: 'default' | 'success' | 'warning' | 'error';
  label: string;
  tooltip: string;
} {
  const parsed = parsePermissions(raw);
  if (!parsed) {
    return {
      type: 'default',
      label: '未检测',
      tooltip: '尚未执行权限检测',
    };
  }

  const parts: string[] = [];
  if (parsed.enableReading !== undefined) {
    parts.push(`查询:${parsed.enableReading ? '开' : '关'}`);
  }
  if (parsed.enableFutures !== undefined) {
    parts.push(`合约:${parsed.enableFutures ? '开' : '关'}`);
  }
  if (parsed.enableWithdrawals !== undefined) {
    parts.push(`提现:${parsed.enableWithdrawals ? '开' : '关'}`);
  }
  if (parsed.enableSpotAndMarginTrading !== undefined) {
    parts.push(`现货:${parsed.enableSpotAndMarginTrading ? '开' : '关'}`);
  }
  if (parsed.ipRestrict !== undefined) {
    parts.push(`IP白名单:${parsed.ipRestrict ? '是' : '否'}`);
  }
  const tooltip = parts.join(' | ') || '已检测';

  if (parsed.enableWithdrawals === true || parsed.enableReading === false) {
    return { type: 'error', label: '已检测 · 异常', tooltip };
  }
  if (
    parsed.enableSpotAndMarginTrading === true ||
    (parsed.enableFutures === true && parsed.ipRestrict === false)
  ) {
    return { type: 'warning', label: '已检测 · 警告', tooltip };
  }
  if (parsed.enableFutures === true) {
    return { type: 'success', label: '已检测 · 可平仓', tooltip };
  }
  return { type: 'success', label: '已检测 · 只读', tooltip };
}

const permissionAlerts = computed<PermissionAlertItem[]>(() => {
  const res = testResult.value;
  if (!res) return [];

  const alerts: PermissionAlertItem[] = [];

  // 若检测直接失败（例如 Key 错误、IP 被拒、网络异常），优先展示后端真实错误信息
  if (!res.valid && Array.isArray(res.messages) && res.messages.length > 0) {
    for (const msg of res.messages) {
      alerts.push({ type: 'error', text: msg });
    }
    return alerts;
  }

  if (res.enableReading === false) {
    alerts.push({ type: 'error', text: '缺少查询权限，无法工作' });
  }
  if (res.enableWithdrawals === true) {
    alerts.push({ type: 'error', text: '检测到提现权限开启，禁止保存！' });
  }
  if (res.enableFutures === true && res.ipRestrict === false) {
    alerts.push({
      type: 'warning',
      text: '已开启合约交易权限，强烈建议在币安绑定本服务器 IP 白名单',
    });
  }
  if (res.enableSpotAndMarginTrading === true) {
    alerts.push({ type: 'warning', text: '建议关闭现货/杠杆交易权限（本系统不需要现货权限）' });
  }

  if (res.valid) {
    const canClose = res.enableFutures === true;
    const isClean =
      res.enableReading === true &&
      res.enableWithdrawals === false &&
      res.enableSpotAndMarginTrading === false &&
      (!canClose || res.ipRestrict !== false);
    alerts.push({
      type: 'success',
      text: isClean
        ? canClose
          ? '检测通过（已开启合约权限，支持一键市价平仓）'
          : '检测通过（纯只读安全配置；如需一键平仓请在币安开启「允许合约」并绑定 IP 白名单）'
        : '基础权限可用（请留意上方安全提醒）',
    });
  }

  return alerts;
});

const isAccountSaveDisabled = computed<boolean>(() => {
  return savingAccount.value || testResult.value?.enableWithdrawals === true;
});

const accountColumns: DataTableColumns<AccountItem> = [
  {
    title: '备注',
    key: 'label',
    minWidth: 120,
    ellipsis: { tooltip: true },
  },
  {
    title: 'Key',
    key: 'api_key_mask',
    minWidth: 140,
    render(row) {
      return h('span', { class: 'mono-text' }, row.api_key_mask);
    },
  },
  {
    title: '权限',
    key: 'permissions',
    minWidth: 130,
    render(row) {
      const badge = getPermissionBadge(row.permissions);
      return h(
        NTooltip,
        { trigger: 'hover' },
        {
          trigger: () =>
            h(
              NTag,
              { type: badge.type, size: 'small', bordered: false },
              { default: () => badge.label },
            ),
          default: () => badge.tooltip,
        },
      );
    },
  },
  {
    title: '最近同步',
    key: 'last_sync_at',
    minWidth: 170,
    render(row) {
      const timeText = formatTimestamp(row.last_sync_at);
      if (row.last_error) {
        return h('div', { class: 'sync-cell' }, [
          h('span', timeText),
          h(
            NTooltip,
            { trigger: 'hover' },
            {
              trigger: () =>
                h(
                  NTag,
                  { type: 'error', size: 'tiny', bordered: false },
                  { default: () => '同步异常' },
                ),
              default: () => row.last_error ?? '',
            },
          ),
        ]);
      }
      return h('span', timeText);
    },
  },
  {
    title: '启用',
    key: 'enabled',
    width: 80,
    render(row) {
      return h(NSwitch, {
        value: row.enabled,
        size: 'small',
        loading: togglingAccountId.value === row.id,
        onUpdateValue: (val: boolean) => {
          void handleToggleAccount(row, val);
        },
      });
    },
  },
  {
    title: '操作',
    key: 'actions',
    width: 130,
    render(row) {
      return h(
        NSpace,
        { size: 4 },
        {
          default: () => [
            h(
              NButton,
              {
                size: 'small',
                quaternary: true,
                onClick: () => openEditModal(row),
              },
              { default: () => '编辑' },
            ),
            h(
              NButton,
              {
                size: 'small',
                quaternary: true,
                type: 'error',
                onClick: () => handleDeleteAccount(row),
              },
              { default: () => '删除' },
            ),
          ],
        },
      );
    },
  },
];

function addPriceAlertRule(): void {
  const rules = settingsForm.price_alert_config.rules;
  if (rules.length >= MAX_PRICE_RULES) return;
  const presets: Array<{ mode: 'rolling' | 'daily'; win: number; up: number; down: number; cd: number }> = [
    { mode: 'rolling', win: 15, up: 15, down: -15, cd: 15 },
    { mode: 'rolling', win: 60, up: 30, down: -30, cd: 30 },
    { mode: 'rolling', win: 240, up: 40, down: -35, cd: 60 },
    { mode: 'daily', win: 0, up: 50, down: -40, cd: 120 },
    { mode: 'rolling', win: 1440, up: 60, down: -45, cd: 120 },
  ];
  const usedKeys = new Set(
    rules.map((r) => (r.mode === 'daily' ? 'daily' : `m${Math.round(r.window_minutes || 60)}`)),
  );
  const pick =
    presets.find((p) => !usedKeys.has(p.mode === 'daily' ? 'daily' : `m${p.win}`)) ?? presets[0];
  const nextId = `r${Date.now().toString(36).slice(-4)}${rules.length + 1}`;
  rules.push({
    id: nextId,
    mode: pick.mode,
    window_minutes: pick.win,
    enabled: true,
    up_threshold: pick.up,
    down_threshold: pick.down,
    cooldown_minutes: pick.cd,
  });
}

function removePriceAlertRule(idx: number): void {
  if (settingsForm.price_alert_config.rules.length <= 1) return;
  settingsForm.price_alert_config.rules.splice(idx, 1);
}

function handleRuleModeChange(rule: PriceAlertRuleForm, val: 'rolling' | 'daily'): void {
  if (val === 'daily') {
    rule.window_minutes = 0;
  } else if (!rule.window_minutes || rule.window_minutes <= 0) {
    rule.window_minutes = 60;
  }
}

async function fetchAccounts(): Promise<void> {
  accountsLoading.value = true;
  try {
    const res = await api.accounts();
    accounts.value = Array.isArray(res.items) ? res.items : [];
  } catch (err: unknown) {
    message.error(getErrorMessage(err, '获取币安账户列表失败'));
  } finally {
    accountsLoading.value = false;
  }
}

async function fetchSettings(): Promise<void> {
  loadingSettings.value = true;
  try {
    const data = await api.settings();
    const rawIt =
      data.interval_thresholds && typeof data.interval_thresholds === 'object'
        ? (data.interval_thresholds as Record<string, Record<string, unknown>>)
        : null;
    const defaults: Record<IntervalKey, IntervalThresholdConfig> = {
      '8': { enabled: true, neg: asNumber(data.neg_threshold, -2), pos: asNullableNumber(data.pos_threshold) },
      '4': { enabled: true, neg: -1, pos: null },
      '1': { enabled: false, neg: -0.25, pos: null },
    };
    for (const k of ['8', '4', '1'] as IntervalKey[]) {
      const item = rawIt?.[k];
      if (item && typeof item === 'object') {
        settingsForm.interval_thresholds[k] = {
          enabled: asBoolean(item.enabled, defaults[k].enabled),
          neg: asNullableNumber(item.neg),
          pos: asNullableNumber(item.pos),
        };
      } else {
        settingsForm.interval_thresholds[k] = { ...defaults[k] };
      }
    }
    const rawPriceCfg =
      data.price_alert_config && typeof data.price_alert_config === 'object'
        ? (data.price_alert_config as Record<string, unknown>)
        : null;
    if (rawPriceCfg) {
      const rawRules = Array.isArray(rawPriceCfg.rules) ? rawPriceCfg.rules : null;
      const parsedRules: PriceAlertRuleForm[] = [];
      if (rawRules && rawRules.length > 0) {
        rawRules.slice(0, MAX_PRICE_RULES).forEach((item, idx) => {
          if (item && typeof item === 'object') {
            const r = item as Record<string, unknown>;
            const mode = r.mode === 'daily' ? 'daily' : 'rolling';
            parsedRules.push({
              id: asString(r.id, `r${idx + 1}`) || `r${idx + 1}`,
              mode,
              window_minutes: mode === 'daily' ? 0 : asNumber(r.window_minutes, 60),
              enabled: asBoolean(r.enabled, true),
              up_threshold: asNullableNumber(r.up_threshold),
              down_threshold: asNullableNumber(r.down_threshold),
              cooldown_minutes: asNumber(r.cooldown_minutes, 30),
            });
          }
        });
      }
      if (parsedRules.length === 0) {
        parsedRules.push({
          id: 'r1',
          mode: 'rolling',
          window_minutes: asNumber(rawPriceCfg.window_minutes, 30),
          enabled: true,
          up_threshold: asNullableNumber(rawPriceCfg.up_threshold),
          down_threshold: asNullableNumber(rawPriceCfg.down_threshold),
          cooldown_minutes: asNumber(rawPriceCfg.cooldown_minutes, 5),
        });
      }
      settingsForm.price_alert_config = {
        enabled: asBoolean(rawPriceCfg.enabled, false),
        rules: parsedRules,
      };
    }
    settingsForm.tg_enabled = asBoolean(data.tg_enabled, false);
    settingsForm.tg_bot_token = '';
    settingsForm.tg_chat_id = asString(data.tg_chat_id, '');
    settingsForm.flashduty_enabled = asBoolean(data.flashduty_enabled, false);
    settingsForm.flashduty_integration_key = '';
    settingsForm.dnd_enabled = asBoolean(data.dnd_enabled, false);
    settingsForm.dnd_start = asNullableString(data.dnd_start) ?? '23:00';
    settingsForm.dnd_end = asNullableString(data.dnd_end) ?? '08:00';
  } catch (err: unknown) {
    message.error(getErrorMessage(err, '加载设置失败'));
  } finally {
    loadingSettings.value = false;
  }
}

function openCreateModal(): void {
  editingAccount.value = null;
  accountForm.label = '';
  accountForm.api_key = '';
  accountForm.api_secret = '';
  testResult.value = null;
  accountModalVisible.value = true;
}

function openEditModal(row: AccountItem): void {
  editingAccount.value = row;
  accountForm.label = row.label;
  accountForm.api_key = '';
  accountForm.api_secret = '';
  testResult.value = null;
  accountModalVisible.value = true;
}

async function handleTestAccount(): Promise<void> {
  const key = accountForm.api_key.trim();
  const secret = accountForm.api_secret.trim();

  // 编辑已有账户且未填新 Key/Secret 时，直接用服务端已保存的加密凭据重测并回写权限状态
  if (editingAccount.value && !key && !secret) {
    testingAccount.value = true;
    try {
      const res = await api.testSavedAccount(editingAccount.value.id);
      testResult.value = res;
      await fetchAccounts();
      if (res.valid) {
        message.success('权限检测通过');
      } else {
        message.warning('权限检测未通过，请查看下方提示');
      }
    } catch (err: unknown) {
      message.error(getErrorMessage(err, '检测账户权限失败'));
    } finally {
      testingAccount.value = false;
    }
    return;
  }

  if (!key || !secret) {
    message.warning('请填写 API Key 和 API Secret 后再检测');
    return;
  }
  testingAccount.value = true;
  try {
    const res = await api.testAccount(key, secret);
    testResult.value = res;
    if (res.valid) {
      message.success('权限检测通过');
    } else {
      message.warning('权限检测未通过，请查看下方提示');
    }
  } catch (err: unknown) {
    message.error(getErrorMessage(err, '检测账户权限失败'));
  } finally {
    testingAccount.value = false;
  }
}

async function handleSaveAccount(): Promise<void> {
  const label = accountForm.label.trim();
  const key = accountForm.api_key.trim();
  const secret = accountForm.api_secret.trim();

  if (!label) {
    message.warning('请填写账户备注');
    return;
  }
  if (!editingAccount.value && (!key || !secret)) {
    message.warning('请填写 API Key 和 API Secret');
    return;
  }
  if (testResult.value?.enableWithdrawals === true) {
    message.error('检测到提现权限开启，禁止保存！');
    return;
  }

  savingAccount.value = true;
  try {
    if (editingAccount.value) {
      const payload: AccountUpdatePayload = { label };
      if (key) payload.api_key = key;
      if (secret) payload.api_secret = secret;
      if (testResult.value) payload.permissions = testResult.value;
      await api.updateAccount(editingAccount.value.id, payload);
      message.success('账户已更新');
    } else {
      await api.createAccount({
        label,
        api_key: key,
        api_secret: secret,
        permissions: testResult.value ?? undefined,
      });
      message.success('账户已添加');
    }
    accountModalVisible.value = false;
    await fetchAccounts();
  } catch (err: unknown) {
    message.error(getErrorMessage(err, '保存账户失败'));
  } finally {
    savingAccount.value = false;
  }
}

async function handleToggleAccount(row: AccountItem, enabled: boolean): Promise<void> {
  togglingAccountId.value = row.id;
  try {
    await api.updateAccount(row.id, { enabled });
    const idx = accounts.value.findIndex((item) => item.id === row.id);
    if (idx !== -1) {
      accounts.value[idx] = { ...accounts.value[idx], enabled };
    }
    message.success(enabled ? '账户已启用' : '账户已停用');
  } catch (err: unknown) {
    message.error(getErrorMessage(err, '更新账户状态失败'));
  } finally {
    togglingAccountId.value = null;
  }
}

function handleDeleteAccount(row: AccountItem): void {
  dialog.warning({
    title: '确认删除账户',
    content: `确定要删除币安账户「${row.label}」（${row.api_key_mask}）吗？此操作不可撤销。`,
    positiveText: '删除',
    negativeText: '取消',
    onPositiveClick: async () => {
      try {
        await api.deleteAccount(row.id);
        message.success('账户已删除');
        await fetchAccounts();
      } catch (err: unknown) {
        message.error(getErrorMessage(err, '删除账户失败'));
      }
    },
  });
}

function handleFlashdutyKeyInput(val: string): void {
  const match = val.match(/integration_key=([^&]+)/);
  if (match && match[1]) {
    settingsForm.flashduty_integration_key = match[1].trim();
    message.info('已从 URL 中自动提取 Integration Key');
  } else {
    settingsForm.flashduty_integration_key = val;
  }
}

async function handleTestTelegram(): Promise<void> {
  testingTelegram.value = true;
  try {
    const res = await api.testTelegram();
    if (res.success ?? res.ok) {
      message.success(res.message || 'Telegram 测试消息发送成功');
    } else {
      message.error(res.error || res.message || 'Telegram 测试失败');
    }
  } catch (err: unknown) {
    message.error(getErrorMessage(err, 'Telegram 测试失败'));
  } finally {
    testingTelegram.value = false;
  }
}

async function handleTestFlashduty(): Promise<void> {
  testingFlashduty.value = true;
  try {
    const res = await api.testFlashduty();
    if (res.success ?? res.ok) {
      message.success(res.message || 'FlashDuty 测试告警推送成功');
    } else {
      message.error(res.error || res.message || 'FlashDuty 测试失败');
    }
  } catch (err: unknown) {
    message.error(getErrorMessage(err, 'FlashDuty 测试失败'));
  } finally {
    testingFlashduty.value = false;
  }
}

function formatPriceRuleLabel(mode: 'rolling' | 'daily', win: number): string {
  if (mode === 'daily' || win <= 0) return '今日(08:00)';
  return win >= 60 && win % 60 === 0 ? `${win / 60}小时` : `${win}分钟`;
}

async function handleSaveSettings(): Promise<void> {
  // Validate & normalize price alert rules before submitting
  const rawRules = settingsForm.price_alert_config.rules;
  const seenRuleKeys = new Set<string>();
  const normalizedRules = rawRules.map((r) => {
    const mode: 'rolling' | 'daily' = r.mode === 'daily' ? 'daily' : 'rolling';
    const win =
      mode === 'daily' ? 0 : Math.max(1, Math.min(1440, Math.round(r.window_minutes || 60)));
    const cd = Math.max(1, Math.min(1440, Math.round(r.cooldown_minutes || 5)));
    const up =
      typeof r.up_threshold === 'number' && Number.isFinite(r.up_threshold) && r.up_threshold !== 0
        ? Math.abs(r.up_threshold)
        : null;
    const down =
      typeof r.down_threshold === 'number' && Number.isFinite(r.down_threshold) && r.down_threshold !== 0
        ? -Math.abs(r.down_threshold)
        : null;
    return {
      id: r.id,
      mode,
      window_minutes: win,
      enabled: r.enabled,
      up_threshold: up,
      down_threshold: down,
      cooldown_minutes: cd,
    };
  });

  for (const r of normalizedRules) {
    const rKey = r.mode === 'daily' ? 'daily' : `m${r.window_minutes}`;
    if (seenRuleKeys.has(rKey)) {
      message.warning(
        `价格异动规则存在重复的观察窗口（${formatPriceRuleLabel(r.mode, r.window_minutes)}），请合并或修改`,
      );
      return;
    }
    seenRuleKeys.add(rKey);
    if (
      settingsForm.price_alert_config.enabled &&
      r.enabled &&
      r.up_threshold === null &&
      r.down_threshold === null
    ) {
      message.warning(
        `已开启的规则「${formatPriceRuleLabel(r.mode, r.window_minutes)}」请至少填写涨幅或跌幅阈值之一，或将该规则开关关闭`,
      );
      return;
    }
  }

  savingSettings.value = true;
  try {
    const payload: Record<string, unknown> = {
      interval_thresholds: {
        '8': { ...settingsForm.interval_thresholds['8'] },
        '4': { ...settingsForm.interval_thresholds['4'] },
        '1': { ...settingsForm.interval_thresholds['1'] },
      },
      price_alert_config: {
        enabled: settingsForm.price_alert_config.enabled,
        rules: normalizedRules,
      },
      tg_enabled: settingsForm.tg_enabled,
      tg_chat_id: settingsForm.tg_chat_id.trim(),
      flashduty_enabled: settingsForm.flashduty_enabled,
      dnd_enabled: settingsForm.dnd_enabled,
      dnd_start: settingsForm.dnd_start,
      dnd_end: settingsForm.dnd_end,
    };

    const tgToken = settingsForm.tg_bot_token.trim();
    if (tgToken !== '') {
      payload.tg_bot_token = tgToken;
    }

    const flashdutyKey = settingsForm.flashduty_integration_key.trim();
    if (flashdutyKey !== '') {
      payload.flashduty_key = flashdutyKey;
    }

    await api.updateSettings(payload);
    // Sync normalized values (e.g. negative sign on down_threshold, clamped window/cooldown) back to UI
    settingsForm.price_alert_config.rules = normalizedRules.map((r) => ({ ...r }));
    settingsForm.tg_bot_token = '';
    settingsForm.flashduty_integration_key = '';
    message.success('设置已保存');
  } catch (err: unknown) {
    message.error(getErrorMessage(err, '保存设置失败'));
  } finally {
    savingSettings.value = false;
  }
}

onMounted(() => {
  void fetchAccounts();
  void fetchSettings();
});
</script>

<style scoped>
.settings-page {
  display: flex;
  flex-direction: column;
  gap: 18px;
  padding-bottom: 84px;
}

.settings-stack {
  display: flex;
  flex-direction: column;
  gap: 18px;
}

.settings-form {
  max-width: 640px;
}

.threshold-input {
  width: 220px;
}

.threshold-matrix {
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.threshold-matrix-head,
.threshold-matrix-row {
  display: grid;
  grid-template-columns: 90px 100px minmax(140px, 210px) minmax(140px, 210px);
  align-items: center;
  gap: 14px;
  padding: 6px 8px;
}

.threshold-matrix-head {
  font-size: 12px;
  color: var(--text-2);
  border-bottom: 1px solid var(--glass-border);
  padding-bottom: 8px;
}

.threshold-matrix-row {
  border-radius: 10px;
  transition: opacity 0.16s ease, background-color 0.16s ease;
}

.threshold-matrix-row:hover {
  background: rgba(148, 163, 184, 0.08);
}

.threshold-matrix-row.disabled .interval-label,
.threshold-matrix-row.disabled .switch-state {
  opacity: 0.6;
}

.interval-label {
  font-size: 14px;
  font-weight: 600;
  color: var(--text-1);
}

.switch-cell {
  display: inline-flex;
  align-items: center;
  gap: 8px;
}

.switch-state {
  font-size: 12px;
  color: var(--text-2);
}

.threshold-input {
  width: 100%;
}

.price-num-input {
  width: 220px;
}

.price-card-extra {
  display: inline-flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 12px;
}

.price-rules-matrix {
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.price-rules-matrix.master-disabled {
  opacity: 0.6;
}

.price-rules-head,
.price-rules-row {
  display: grid;
  grid-template-columns: minmax(200px, 1.45fr) 78px minmax(110px, 1fr) minmax(110px, 1fr) minmax(110px, 1fr) 44px;
  align-items: center;
  gap: 12px;
  padding: 6px 8px;
}

.price-rules-head {
  font-size: 12px;
  color: var(--text-2);
  border-bottom: 1px solid var(--glass-border);
  padding-bottom: 8px;
}

.price-rules-row {
  border-radius: 10px;
  transition: opacity 0.16s ease, background-color 0.16s ease;
}

.price-rules-row:hover {
  background: rgba(148, 163, 184, 0.08);
}

.price-rules-row.disabled {
  opacity: 0.62;
}

.rule-window-cell {
  display: flex;
  align-items: center;
  gap: 8px;
}

.rule-mode-select {
  width: 112px;
  flex-shrink: 0;
}

.rule-win-input {
  flex: 1;
  min-width: 96px;
}

.daily-anchor-pill {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  height: 28px;
  padding: 0 10px;
  border-radius: 8px;
  font-size: 12px;
  font-weight: 500;
  color: #3b82f6;
  background: rgba(59, 130, 246, 0.1);
  border: 1px solid rgba(59, 130, 246, 0.25);
  white-space: nowrap;
}

.rule-num-input {
  width: 100%;
}

.rule-action-cell,
.align-right {
  display: flex;
  justify-content: flex-end;
}

.rule-del-btn {
  width: 26px;
  height: 26px;
  border-radius: 7px;
  border: 1px solid transparent;
  background: transparent;
  color: var(--text-2);
  font-size: 16px;
  line-height: 1;
  cursor: pointer;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  transition: color 0.15s ease, background-color 0.15s ease, border-color 0.15s ease;
}

.rule-del-btn:hover:not(:disabled) {
  color: #ef4444;
  background: rgba(239, 68, 68, 0.1);
  border-color: rgba(239, 68, 68, 0.35);
}

.rule-del-btn:disabled {
  opacity: 0.3;
  cursor: not-allowed;
}

@media (max-width: 860px) {
  .price-rules-head {
    display: none;
  }

  .price-rules-row {
    grid-template-columns: 1fr 1fr;
    gap: 10px;
    padding: 10px;
    border: 1px solid var(--glass-border);
  }

  .rule-window-cell {
    grid-column: 1 / -1;
  }
}

@media (max-width: 720px) {
  .threshold-matrix-head {
    display: none;
  }

  .threshold-matrix-row {
    grid-template-columns: 1fr 1fr;
    gap: 10px;
    padding: 10px;
    border: 1px solid var(--glass-border);
  }
}

.field-with-hint {
  display: flex;
  align-items: center;
  row-gap: 6px;
  column-gap: 12px;
  flex-wrap: wrap;
}

.muted-hint {
  font-size: 12px;
  color: var(--text-2);
  line-height: 1.5;
}

.muted-note {
  margin-top: 6px;
  font-size: 12px;
  color: var(--text-2);
  line-height: 1.5;
}

.dnd-alert {
  margin-top: 8px;
}

.accounts-table :deep(.n-data-table-wrapper) {
  background: transparent;
}

.mono-text {
  font-family: ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, monospace;
  font-size: 12px;
}

.sync-cell {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}

.save-bar {
  position: sticky;
  bottom: 16px;
  z-index: 20;
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 16px;
  padding: 12px 20px;
}

.save-bar-tip {
  font-size: 13px;
  color: var(--text-2);
}

.account-modal {
  width: min(520px, 92vw);
}

.permission-alerts {
  display: flex;
  flex-direction: column;
  gap: 8px;
  margin-top: 12px;
}

.modal-footer {
  display: flex;
  align-items: center;
  justify-content: space-between;
  width: 100%;
}
</style>
