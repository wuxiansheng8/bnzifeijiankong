import axios, { type AxiosError } from 'axios';

export interface RateItem {
  symbol: string;
  rate: number;
  mark: number;
  next_funding_time: number;
  interval_hours: number;
}

export interface PositionItem {
  symbol: string;
  position_side: string;
  position_amt: number;
  entry_price: number;
  mark_price: number;
  liquidation_price: number | null;
  unrealized_pnl: number;
  leverage: number;
  margin_type: string;
  isolated_wallet: number;
  notional: number;
}

export interface TradeItem {
  symbol: string;
  side: string;
  position_side: string;
  price: number;
  qty: number;
  quote_qty: number;
  realized_pnl: number;
  trade_time: number;
}

export interface AlertItem {
  symbol: string;
  rate: number;
  alert_type: 'breach_neg' | 'breach_pos' | 'recover';
  interval_hours: number;
  created_at: number;
  channels: Record<string, string>;
}

export interface LogItem {
  ts: number;
  level: 'INFO' | 'WARN' | 'ERROR';
  module: string;
  message: string;
  detail?: string | null;
}

export interface PermissionsResult {
  valid: boolean;
  enableReading: boolean;
  enableFutures: boolean;
  enableWithdrawals: boolean;
  enableSpotAndMarginTrading: boolean;
  ipRestrict: boolean;
  messages: string[];
}

export interface AccountItem {
  id: string;
  label: string;
  api_key_mask: string;
  permissions: PermissionsResult | string | null;
  enabled: boolean;
  last_sync_at: number | null;
  last_error: string | null;
}

export interface LogsQueryParams {
  level?: string;
  module?: string;
  q?: string;
  limit?: number;
  offset?: number;
  before_ts?: number;
}

export interface AccountCreatePayload {
  label: string;
  api_key: string;
  api_secret: string;
  enabled?: boolean;
  permissions?: PermissionsResult | null;
}

export interface AccountUpdatePayload {
  label?: string;
  api_key?: string;
  api_secret?: string;
  enabled?: boolean;
  permissions?: PermissionsResult | null;
}

export interface OkResponse {
  ok?: boolean;
  success?: boolean;
  message?: string;
  error?: string;
}

export interface MarketStatusPayload {
  funding_ws: string;
  stale: boolean;
}

export interface TriggeredItem extends RateItem {
  kind?: string;
  funding_time?: number;
  status?: string;
  fired_at?: number;
  ok_sent?: number;
}

export interface OverviewResponse {
  triggered: TriggeredItem[];
  byInterval: Record<string, RateItem[]>;
  status: MarketStatusPayload;
}

export interface AccountView {
  id: string;
  label: string;
  last_sync_at: number | null;
  last_error?: string | null;
  can_trade?: boolean;
  total_margin_balance: number;
  available_balance: number;
  total_unrealized_profit: number;
  positions: PositionItem[];
}

export interface ClosePositionPayload {
  account_id: string;
  symbol: string;
  position_side: string;
  order_type?: 'MARKET' | 'LIMIT';
  price?: string;
  cancel_open_orders?: boolean;
  expected_direction?: 'LONG' | 'SHORT';
}

export interface ClosePositionResponse {
  success: boolean;
  order_type?: 'MARKET' | 'LIMIT';
  status?: string;
  partial?: boolean;
  partial_error?: string | null;
  account_id: string;
  account_label: string;
  symbol: string;
  position_side: string;
  side: string;
  price?: number;
  orig_qty?: number;
  executed_qty: number;
  avg_price: number;
  order_ids: number[];
  cancelled_open_orders: boolean;
  cancel_warning?: string | null;
}

export interface OpenOrderItem {
  source: 'standard' | 'algo';
  order_id: string;
  account_id: string;
  account_label: string;
  can_trade: boolean;
  symbol: string;
  side: string;
  position_side: string;
  order_type: string;
  price: number;
  trigger_price: number;
  orig_qty: number;
  executed_qty: number;
  reduce_only: boolean;
  time: number;
}

export interface OpenOrderErrorItem {
  account_id: string;
  account_label?: string;
  source: string;
  message: string;
}

export interface OpenOrdersResponse {
  items: OpenOrderItem[];
  total: number;
  partial?: boolean;
  errors?: OpenOrderErrorItem[];
}

export interface CancelOpenOrderPayload {
  account_id: string;
  symbol: string;
  order_id: string;
  source: 'standard' | 'algo';
}

export interface PositionsResponse {
  updated_at: number;
  accounts: AccountView[];
}

export interface FundingHistoryPoint {
  ts: number;
  rate: number;
  mark?: number | null;
}

export interface TakerFlowPoint {
  ts: number;
  o?: number;
  h?: number;
  l?: number;
  c?: number;
  buy: number;
  sell: number;
  net: number;
}

export interface TakerFlowSummary {
  buy: number;
  sell: number;
  net: number;
}

export interface TakerFlowSection {
  available: boolean;
  reason?: string;
  error?: string;
  items: TakerFlowPoint[];
  summary: TakerFlowSummary;
}

export interface TakerFlowResponse {
  symbol: string;
  hours: number;
  interval: string;
  futures: TakerFlowSection;
  spot: TakerFlowSection;
}

export interface PriceAlertRule {
  id: string;
  mode: 'rolling' | 'daily';
  window_minutes: number;
  enabled: boolean;
  up_threshold: number | null;
  down_threshold: number | null;
  cooldown_minutes: number;
}

export interface PriceAlertConfig {
  enabled: boolean;
  rules?: PriceAlertRule[];
  window_minutes: number;
  up_threshold: number | null;
  down_threshold: number | null;
  cooldown_minutes: number;
}

export interface PriceTriggeredItem {
  symbol: string;
  direction: 'up' | 'down';
  rule_key?: string;
  window_minutes: number;
  window_label?: string;
  base_price: number;
  trigger_price: number;
  current_price: number;
  change_pct: number;
  live_change_pct: number;
  threshold: number;
  fired_at: number;
}

export interface PriceMarketItem {
  symbol: string;
  mark: number;
  rate: number;
  interval_hours: number;
  base_price: number | null;
  change_pct: number | null;
  daily_changes?: Array<number | null>;
}

export interface PriceDailyColumn {
  key: string;
  label: string;
  anchor_ts: number;
}

export interface PriceOverviewResponse {
  triggered: PriceTriggeredItem[];
  items: PriceMarketItem[];
  config: PriceAlertConfig;
  window_minutes: number;
  mode?: 'rolling' | 'daily';
  daily_columns?: PriceDailyColumn[];
  updated_at: number;
}

export type AiApiFormat = 'auto' | 'openai_chat' | 'openai_responses' | 'anthropic' | 'gemini';

export interface AiProviderItem {
  id: string;
  name: string;
  base_url: string;
  api_format: AiApiFormat;
  model: string;
  enable_web_search: boolean;
  is_default: boolean;
  custom_prompt?: string | null;
  created_at: number;
  updated_at: number;
}

export interface AiProviderPayload {
  name: string;
  base_url: string;
  api_key?: string;
  api_format: AiApiFormat;
  model: string;
  enable_web_search: boolean;
  is_default?: boolean;
  custom_prompt?: string | null;
}

export interface AiExchangeIntelRow {
  key: string;
  exchange: string;
  spot_status?: 'ok' | 'unlisted' | 'error';
  fut_status?: 'ok' | 'unlisted' | 'error';
  spot_error?: string | null;
  fut_error?: string | null;
  spot_vol_24h: number | null;
  fut_vol_24h: number | null;
  spot_vol_2h: number | null;
  fut_vol_2h: number | null;
  total_vol_24h: number;
  fut_spot_ratio: number | null;
  change_24h: number | null;
  spike_2h: number | null;
  is_spot_leader?: boolean;
  is_fut_leader?: boolean;
}

export interface AiSourceItem {
  title: string;
  url: string;
}

export interface AiMarketIntel {
  symbol: string;
  base_asset: string;
  collected_at: number;
  window_minutes: number;
  live: {
    mark: number | null;
    rate: number | null;
    interval_hours: number | null;
    window_change_pct: number | null;
    bn_fut_net_24h: number | null;
    bn_fut_net_2h: number | null;
    bn_spot_net_24h: number | null;
    bn_spot_net_2h: number | null;
  };
  exchanges: AiExchangeIntelRow[];
  unlisted: string[];
  failed_exchanges?: Array<{ exchange: string; reason: string }>;
}

export interface AiAnalyzeMeta {
  provider: {
    id: string;
    name: string;
    model: string;
    api_format: string;
    enable_web_search: boolean;
  };
  cached: boolean;
}

const http = axios.create({
  baseURL: '/api',
  timeout: 15000,
  withCredentials: true,
});

http.interceptors.response.use(
  (response) => response,
  (error: AxiosError) => {
    if (error.response?.status === 401) {
      localStorage.removeItem('logged_in');
      if (location.pathname !== '/login') {
        location.href = '/login';
      }
    }
    return Promise.reject(error);
  },
);

export const api = {
  async login(username: string, password: string): Promise<OkResponse & { username?: string }> {
    return http.post<OkResponse & { username?: string }>('/auth/login', { username, password }).then((r) => r.data);
  },

  async logout(): Promise<OkResponse> {
    return http.post<OkResponse>('/auth/logout').then((r) => r.data);
  },

  async changePassword(oldP: string, newP: string): Promise<OkResponse> {
    return http
      .post<OkResponse>('/auth/password', { old_password: oldP, new_password: newP })
      .then((r) => r.data);
  },

  async version(): Promise<{ version: string; [key: string]: unknown }> {
    return http.get<{ version: string; [key: string]: unknown }>('/version').then((r) => r.data);
  },

  async health(): Promise<{ status: string; [key: string]: unknown }> {
    return http.get<{ status: string; [key: string]: unknown }>('/health').then((r) => r.data);
  },

  async ready(): Promise<{ status: string; market_ws?: string; [key: string]: unknown }> {
    return http.get<{ status: string; market_ws?: string; [key: string]: unknown }>('/ready').then((r) => r.data);
  },

  async overview(): Promise<OverviewResponse> {
    return http.get<OverviewResponse>('/overview').then((r) => r.data);
  },

  async positions(refresh = false): Promise<PositionsResponse> {
    return http
      .get<PositionsResponse>('/positions', {
        params: refresh ? { refresh: true } : undefined,
      })
      .then((r) => r.data);
  },

  async trades(accountId?: string, limit?: number): Promise<{ items: TradeItem[]; [key: string]: unknown }> {
    return http
      .get<{ items: TradeItem[]; [key: string]: unknown }>('/trades', {
        params: { account_id: accountId, limit },
      })
      .then((r) => r.data);
  },

  async fundingHistory(
    symbol: string,
    hours = 48,
  ): Promise<{ symbol: string; items: FundingHistoryPoint[]; [key: string]: unknown }> {
    return http
      .get<{ symbol: string; items: FundingHistoryPoint[]; [key: string]: unknown }>('/funding/history', {
        params: { symbol, hours },
      })
      .then((r) => r.data);
  },

  async takerFlow(symbol: string, hours = 48): Promise<TakerFlowResponse> {
    return http
      .get<TakerFlowResponse>('/funding/taker-flow', {
        params: { symbol, hours },
      })
      .then((r) => r.data);
  },

  async settings(): Promise<Record<string, unknown>> {
    return http.get<Record<string, unknown>>('/settings').then((r) => r.data);
  },

  async updateSettings(payload: Record<string, unknown>): Promise<Record<string, unknown>> {
    return http.put<Record<string, unknown>>('/settings', payload).then((r) => r.data);
  },

  async testTelegram(): Promise<OkResponse> {
    return http.post<OkResponse>('/settings/test-telegram').then((r) => r.data);
  },

  async testFlashduty(): Promise<OkResponse> {
    return http.post<OkResponse>('/settings/test-flashduty').then((r) => r.data);
  },

  async accounts(): Promise<{ items: AccountItem[]; [key: string]: unknown }> {
    return http.get<{ items: AccountItem[]; [key: string]: unknown }>('/accounts').then((r) => r.data);
  },

  async createAccount(payload: AccountCreatePayload): Promise<AccountItem> {
    return http.post<AccountItem>('/accounts', payload).then((r) => r.data);
  },

  async updateAccount(id: string, payload: AccountUpdatePayload): Promise<AccountItem> {
    return http.put<AccountItem>(`/accounts/${encodeURIComponent(id)}`, payload).then((r) => r.data);
  },

  async deleteAccount(id: string): Promise<OkResponse> {
    return http.delete<OkResponse>(`/accounts/${encodeURIComponent(id)}`).then((r) => r.data);
  },

  async testAccount(api_key: string, api_secret: string): Promise<PermissionsResult> {
    return http.post<PermissionsResult>('/accounts/test', { api_key, api_secret }).then((r) => r.data);
  },

  async testSavedAccount(id: string): Promise<PermissionsResult> {
    return http.post<PermissionsResult>(`/accounts/${encodeURIComponent(id)}/test`).then((r) => r.data);
  },

  async alerts(limit?: number, offset?: number): Promise<{ items: AlertItem[]; total?: number }> {
    return http
      .get<{ items: AlertItem[]; total?: number }>('/alerts', {
        params: { limit, offset },
      })
      .then((r) => r.data);
  },

  async dismissTriggered(symbol: string, kind?: string, fundingTime?: number): Promise<{ success: boolean; dismissed: number }> {
    return http
      .delete<{ success: boolean; dismissed: number }>(`/alerts/triggered/${encodeURIComponent(symbol)}`, {
        params: {
          ...(kind ? { kind } : {}),
          ...(typeof fundingTime === 'number' ? { funding_time: fundingTime } : {}),
        },
      })
      .then((r) => r.data);
  },

  async clearTriggered(): Promise<{ success: boolean; dismissed: number }> {
    return http.delete<{ success: boolean; dismissed: number }>('/alerts/triggered').then((r) => r.data);
  },

  async priceAlertsOverview(
    windowMinutes?: number,
    mode: 'rolling' | 'daily' = 'rolling',
  ): Promise<PriceOverviewResponse> {
    const params: Record<string, string | number> = {};
    if (mode === 'daily') {
      params.mode = 'daily';
    } else if (typeof windowMinutes === 'number') {
      params.window = windowMinutes;
    }
    return http
      .get<PriceOverviewResponse>('/price-alerts/overview', {
        params: Object.keys(params).length > 0 ? params : undefined,
      })
      .then((r) => r.data);
  },

  async dismissPriceTriggered(
    symbol: string,
    direction?: string,
    ruleKey?: string,
  ): Promise<{ success: boolean; dismissed: number }> {
    const params: Record<string, string> = {};
    if (direction) params.direction = direction;
    if (ruleKey) params.rule_key = ruleKey;
    return http
      .delete<{ success: boolean; dismissed: number }>(`/price-alerts/triggered/${encodeURIComponent(symbol)}`, {
        params: Object.keys(params).length > 0 ? params : undefined,
      })
      .then((r) => r.data);
  },

  async clearPriceTriggered(): Promise<{ success: boolean; dismissed: number }> {
    return http.delete<{ success: boolean; dismissed: number }>('/price-alerts/triggered').then((r) => r.data);
  },

  async logs(params: LogsQueryParams): Promise<{ items: LogItem[]; total?: number }> {
    return http.get<{ items: LogItem[]; total?: number }>('/logs', { params }).then((r) => r.data);
  },

  async closePosition(payload: ClosePositionPayload): Promise<ClosePositionResponse> {
    return http.post<ClosePositionResponse>('/positions/close', payload).then((r) => r.data);
  },

  async openOrders(accountId?: string): Promise<OpenOrdersResponse> {
    return http
      .get<OpenOrdersResponse>('/open-orders', {
        params: accountId ? { account_id: accountId } : undefined,
      })
      .then((r) => r.data);
  },

  async cancelOpenOrder(payload: CancelOpenOrderPayload): Promise<{ success: boolean }> {
    return http.post<{ success: boolean }>('/open-orders/cancel', payload).then((r) => r.data);
  },

  async aiDefaultPrompt(): Promise<{ prompt: string }> {
    return http.get<{ prompt: string }>('/ai/default-prompt').then((r) => r.data);
  },

  async aiProviders(): Promise<{ items: AiProviderItem[] }> {
    return http.get<{ items: AiProviderItem[] }>('/ai/providers').then((r) => r.data);
  },

  async createAiProvider(payload: AiProviderPayload): Promise<{ id: string; success: boolean }> {
    return http.post<{ id: string; success: boolean }>('/ai/providers', payload).then((r) => r.data);
  },

  async updateAiProvider(id: string, payload: Partial<AiProviderPayload>): Promise<{ success: boolean }> {
    return http.put<{ success: boolean }>(`/ai/providers/${encodeURIComponent(id)}`, payload).then((r) => r.data);
  },

  async setDefaultAiProvider(id: string): Promise<{ success: boolean }> {
    return http.post<{ success: boolean }>(`/ai/providers/${encodeURIComponent(id)}/default`).then((r) => r.data);
  },

  async deleteAiProvider(id: string): Promise<{ success: boolean }> {
    return http.delete<{ success: boolean }>(`/ai/providers/${encodeURIComponent(id)}`).then((r) => r.data);
  },

  async fetchAiModels(payload: {
    provider_id?: string;
    base_url?: string;
    api_key?: string;
    api_format?: AiApiFormat;
  }): Promise<{ models: string[] }> {
    return http.post<{ models: string[] }>('/ai/providers/models', payload).then((r) => r.data);
  },

  async testAiProvider(payload: {
    provider_id?: string;
    base_url?: string;
    api_key?: string;
    api_format?: AiApiFormat;
    model?: string;
    enable_web_search?: boolean;
  }): Promise<{ success: boolean; resolved_format: string; latency_ms: number; reply: string }> {
    return http
      .post<{ success: boolean; resolved_format: string; latency_ms: number; reply: string }>(
        '/ai/providers/test',
        payload,
      )
      .then((r) => r.data);
  },
};

export async function streamAiAnalysis(
  params: {
    symbol: string;
    provider_id?: string;
    window_minutes?: number;
    force_refresh?: boolean;
  },
  callbacks: {
    onMeta?: (meta: AiAnalyzeMeta) => void;
    onIntel?: (intel: AiMarketIntel) => void;
    onDelta?: (text: string) => void;
    onSources?: (items: AiSourceItem[]) => void;
    onDone?: (info: { cached: boolean }) => void;
    onError?: (message: string) => void;
  },
  signal?: AbortSignal,
): Promise<void> {
  const resp = await fetch('/api/ai/analyze', {
    method: 'POST',
    credentials: 'include',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(params),
    signal,
  });

  if (!resp.ok) {
    let errMsg = `请求失败 (HTTP ${resp.status})`;
    try {
      const data = (await resp.json()) as { detail?: string; message?: string };
      if (data.detail) errMsg = data.detail;
      else if (data.message) errMsg = data.message;
    } catch {
      // ignore json parse failure
    }
    callbacks.onError?.(errMsg);
    return;
  }

  const reader = resp.body?.getReader();
  if (!reader) {
    callbacks.onError?.('浏览器不支持流式响应');
    return;
  }

  const decoder = new TextDecoder('utf-8');
  let buffer = '';

  const dispatchBlock = (block: string) => {
    const lines = block.split(/\r?\n/);
    let eventName = 'message';
    const dataLines: string[] = [];
    for (const line of lines) {
      if (line.startsWith('event:')) {
        eventName = line.slice(6).trim();
      } else if (line.startsWith('data:')) {
        dataLines.push(line.slice(5).trim());
      }
    }
    if (dataLines.length === 0) return;
    let payload: Record<string, unknown>;
    try {
      payload = JSON.parse(dataLines.join('\n')) as Record<string, unknown>;
    } catch {
      return;
    }
    if (eventName === 'meta') callbacks.onMeta?.(payload as unknown as AiAnalyzeMeta);
    else if (eventName === 'intel') callbacks.onIntel?.(payload as unknown as AiMarketIntel);
    else if (eventName === 'delta') callbacks.onDelta?.(String(payload.text ?? ''));
    else if (eventName === 'sources') {
      const items = Array.isArray(payload.items) ? (payload.items as AiSourceItem[]) : [];
      callbacks.onSources?.(items);
    } else if (eventName === 'done') callbacks.onDone?.({ cached: Boolean(payload.cached) });
    else if (eventName === 'error') callbacks.onError?.(String(payload.message ?? 'AI 分析失败'));
  };

  try {
    while (true) {
      const { value, done } = await reader.read();
      if (done) break;
      buffer += decoder.decode(value, { stream: true });
      const parts = buffer.split(/\r?\n\r?\n/);
      buffer = parts.pop() ?? '';
      for (const part of parts) {
        if (part.trim()) dispatchBlock(part);
      }
    }
    if (buffer.trim()) {
      dispatchBlock(buffer);
    }
  } finally {
    reader.releaseLock();
  }
}

export default http;
