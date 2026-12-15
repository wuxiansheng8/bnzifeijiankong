import type { RateItem, AlertItem, LogItem } from './http'

export type WsState = 'connecting' | 'open' | 'closed'

export interface WsStatusPayload {
  funding_ws: string
  stale: boolean
}

export interface WsPositionsPayload {
  updated_at: number
  accounts: unknown[]
}

export interface WsOrdersChangedPayload {
  account_id?: string
  event?: string
  symbol?: string
  status?: string
}

export interface WsHandlers {
  onRates?: (items: RateItem[]) => void
  onAlert?: (a: AlertItem) => void
  onPositions?: (msg: WsPositionsPayload) => void
  onOrdersChanged?: (ev: WsOrdersChangedPayload) => void
  onLog?: (l: LogItem) => void
  onStatus?: (s: WsStatusPayload) => void
  onReconnect?: () => void
  onStateChange?: (state: WsState) => void
}

const BACKOFF_MS = [1000, 2000, 4000, 8000, 10000] as const
const HEARTBEAT_INTERVAL_MS = 25_000
const STALE_TIMEOUT_MS = 60_000

export class WsClient {
  private handlers: WsHandlers
  private ws: WebSocket | null = null
  private _state: WsState = 'closed'
  private manualClose = false
  private hasOpened = false
  private backoffIndex = 0
  private reconnectTimer: ReturnType<typeof setTimeout> | null = null
  private heartbeatTimer: ReturnType<typeof setInterval> | null = null
  private staleTimer: ReturnType<typeof setTimeout> | null = null

  constructor(handlers: WsHandlers) {
    this.handlers = handlers
  }

  get state(): WsState {
    return this._state
  }

  connect(): void {
    this.manualClose = false
    if (
      this.ws &&
      (this.ws.readyState === WebSocket.CONNECTING ||
        this.ws.readyState === WebSocket.OPEN)
    ) {
      return
    }
    this.clearReconnectTimer()
    this.setState('connecting')

    const protocol = location.protocol === 'https:' ? 'wss://' : 'ws://'
    const url = `${protocol}${location.host}/ws`
    const socket = new WebSocket(url)
    this.ws = socket

    socket.onopen = () => {
      if (this.ws !== socket) return
      const isReconnect = this.hasOpened
      this.hasOpened = true
      this.backoffIndex = 0
      this.setState('open')
      this.startHeartbeat()
      this.resetStaleTimer()
      if (isReconnect) {
        this.handlers.onReconnect?.()
      }
    }

    socket.onmessage = (event: MessageEvent) => {
      if (this.ws !== socket) return
      this.resetStaleTimer()
      if (typeof event.data !== 'string') return
      let msg: Record<string, unknown>
      try {
        msg = JSON.parse(event.data) as Record<string, unknown>
      } catch {
        return
      }
      this.dispatch(msg)
    }

    socket.onerror = () => {
      // onclose handles state transition and reconnect scheduling
    }

    socket.onclose = () => {
      if (this.ws !== socket) return
      this.ws = null
      this.clearHeartbeat()
      this.clearStaleTimer()
      this.setState('closed')
      if (!this.manualClose) {
        this.scheduleReconnect()
      }
    }
  }

  close(): void {
    this.manualClose = true
    this.clearReconnectTimer()
    this.clearHeartbeat()
    this.clearStaleTimer()
    if (this.ws) {
      const socket = this.ws
      this.ws = null
      socket.onopen = null
      socket.onmessage = null
      socket.onerror = null
      socket.onclose = null
      if (
        socket.readyState === WebSocket.CONNECTING ||
        socket.readyState === WebSocket.OPEN
      ) {
        socket.close()
      }
    }
    this.setState('closed')
  }

  private dispatch(msg: Record<string, unknown>): void {
    const type = msg.type
    switch (type) {
      case 'rates': {
        const items = Array.isArray(msg.items)
          ? msg.items
          : Array.isArray(msg.data)
            ? msg.data
            : null
        if (items) {
          this.handlers.onRates?.(items as RateItem[])
        }
        if (msg.status && typeof msg.status === 'object') {
          this.handlers.onStatus?.(msg.status as WsStatusPayload)
        }
        break
      }
      case 'alert': {
        const payload = (msg.alert ?? msg.data ?? msg) as AlertItem
        this.handlers.onAlert?.(payload)
        break
      }
      case 'positions': {
        const payload = (msg.positions ?? msg.data ?? msg) as WsPositionsPayload
        this.handlers.onPositions?.(payload)
        break
      }
      case 'orders_changed': {
        const payload = (msg.data ?? msg) as WsOrdersChangedPayload
        this.handlers.onOrdersChanged?.(payload)
        break
      }
      case 'log': {
        const payload = (msg.log ?? msg.data ?? msg) as LogItem
        this.handlers.onLog?.(payload)
        break
      }
      case 'status': {
        const payload = (msg.status && typeof msg.status === 'object'
          ? msg.status
          : msg) as WsStatusPayload
        this.handlers.onStatus?.(payload)
        break
      }
      case 'ping': {
        if (this.ws && this.ws.readyState === WebSocket.OPEN) {
          this.ws.send(JSON.stringify({ type: 'pong' }))
        }
        break
      }
      case 'pong': {
        break
      }
      default:
        break
    }
  }

  private setState(next: WsState): void {
    if (this._state === next) return
    this._state = next
    this.handlers.onStateChange?.(next)
  }

  private startHeartbeat(): void {
    this.clearHeartbeat()
    this.heartbeatTimer = setInterval(() => {
      if (this.ws && this.ws.readyState === WebSocket.OPEN) {
        this.ws.send(JSON.stringify({ type: 'ping' }))
      }
    }, HEARTBEAT_INTERVAL_MS)
  }

  private clearHeartbeat(): void {
    if (this.heartbeatTimer !== null) {
      clearInterval(this.heartbeatTimer)
      this.heartbeatTimer = null
    }
  }

  private resetStaleTimer(): void {
    this.clearStaleTimer()
    this.staleTimer = setTimeout(() => {
      if (this.ws && this.ws.readyState === WebSocket.OPEN) {
        this.ws.close()
      }
    }, STALE_TIMEOUT_MS)
  }

  private clearStaleTimer(): void {
    if (this.staleTimer !== null) {
      clearTimeout(this.staleTimer)
      this.staleTimer = null
    }
  }

  private scheduleReconnect(): void {
    this.clearReconnectTimer()
    const delay = BACKOFF_MS[Math.min(this.backoffIndex, BACKOFF_MS.length - 1)]
    if (this.backoffIndex < BACKOFF_MS.length - 1) {
      this.backoffIndex += 1
    }
    this.reconnectTimer = setTimeout(() => {
      this.reconnectTimer = null
      if (!this.manualClose) {
        this.connect()
      }
    }, delay)
  }

  private clearReconnectTimer(): void {
    if (this.reconnectTimer !== null) {
      clearTimeout(this.reconnectTimer)
      this.reconnectTimer = null
    }
  }
}
