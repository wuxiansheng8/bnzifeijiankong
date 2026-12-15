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

export interface PriceAlertConfig {
  enabled: boolean;
  window_minutes: number;
  up_threshold: number | null;
  down_threshold: number | null;
  cooldown_minutes: number;
}

export interface PriceTriggeredItem {
  symbol: string;
  direction: 'up' | 'down';
  window_minutes: number;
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
}

export interface PriceOverviewResponse {
  triggered: PriceTriggeredItem[];
  items: PriceMarketItem[];
  config: PriceAlertConfig;
  window_minutes: number;
  updated_at: number;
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

  async priceAlertsOverview(windowMinutes?: number): Promise<PriceOverviewResponse> {
    return http
      .get<PriceOverviewResponse>('/price-alerts/overview', {
        params: typeof windowMinutes === 'number' ? { window: windowMinutes } : undefined,
      })
      .then((r) => r.data);
  },

  async dismissPriceTriggered(symbol: string, direction?: string): Promise<{ success: boolean; dismissed: number }> {
    return http
      .delete<{ success: boolean; dismissed: number }>(`/price-alerts/triggered/${encodeURIComponent(symbol)}`, {
        params: direction ? { direction } : undefined,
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
};

export default http;
