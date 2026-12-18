export type Candle = { time: number; open: number; high: number; low: number; close: number; volume: number }
export type Instrument = { symbol: string; market_type: string; display_name: string; price_precision: number; quantity_precision: number; min_quantity: string; contract_size: string; leverage_min: number; leverage_max: number; taker_fee_rate: string; spread_mode?: string; spread_value?: string; slippage_mode?: string; slippage_value?: string; maintenance_margin_rate?: string }
export type Position = { side: 'long' | 'short' | null; quantity: number; avg_price: number; leverage: number; stop_loss: number | null; take_profit: number | null; unrealized_pnl: number }
export type SessionSummary = { id: string; symbol: string; timeframe: string; mode: string; status: string; cursor: number; max_steps?: number | null; started_at?: string | null; updated_at: string }
export type Checkpoint = { note: string; indicators: Record<string, unknown>[]; drawings: Record<string, unknown>[]; tool: string }
export type Session = { id: string; symbol: string; actual_symbol?: string | null; instrument: Instrument; timeframe: string; data_source: string; mode: string; status: string; cursor: number; steps_used?: number; max_steps?: number | null; training_start?: number | null; initial_equity: number; cash: number; realized_pnl: number; equity: number; last_price: number; candles: Candle[]; position: Position | null; orders: { id: number; side: string; quantity: number; price: number; fee: number; net_pnl?: number | null; gross_pnl?: number | null; reason?: string | null; note?: string | null }[]; checkpoint?: Partial<Checkpoint> }
export type Report = { session_id: string; symbol: string; timeframe: string; training_start?: string | null; training_end?: string | null; holding_duration_seconds?: number | null; open_position?: boolean; initial_equity: number; final_equity: number; return_pct: number; max_drawdown_pct: number | null; trade_count: number; win_rate: number; profit_factor: number | null; wins: number; losses: number; snapshots: { cursor: number; equity: number; drawdown: number }[]; orders: { id: number; side: string; quantity: number; price: number; fee: number; gross_pnl?: number | null; net_pnl?: number | null; holding_duration_seconds?: number | null; snapshot_cursor?: number | null; entry_snapshot_cursor?: number | null; exit_snapshot_cursor?: number | null; note?: string | null }[] }
export type TradeSnapshot = { session_id: string; symbol: string; timeframe: string; entry_cursor: number; exit_cursor: number; entry_candle_time: number | null; exit_candle_time: number | null; candles: Candle[] }
export type ReportSummary = Omit<Report, 'snapshots' | 'orders'> & { status: string; mode: string; updated_at: string }
export type MarketRange = { symbol: string; timeframe: string; start: string; end: string; count: number; quality: string; source: string }
export type MarketJob = { job_id: string; kind: string; symbol: string; timeframe: string; status: 'queued' | 'running' | 'cancelling' | 'cancelled' | 'completed' | 'failed'; progress: number; message?: string | null; sync_start?: string | null; sync_end?: string | null; cursor?: string | null; processed_count: number; total_estimate: number; chunks_completed: number; chunks_total: number; proxy_url?: string | null; result?: Record<string, unknown> | null }
export type MarketGap = { symbol: string; timeframe: string; interval_minutes: number; status: 'ok' | 'warning' | 'empty'; message: string; start: string | null; end: string | null; candle_count: number; expected_count: number; missing_count: number; gap_count: number; gaps: { start: string; end: string; missing_count: number }[] }
export type BinanceSymbol = { symbol: string; base_asset: string; quote_asset: string; contract_type: string; status: string; display_name: string }
export type SystemHealth = { status: string; database: { path: string; exists: boolean; bytes: number; ok: boolean }; market: { file_count: number; total_bytes: number; files: { path: string; bytes: number; modified_at: string }[] }; disk: { free_bytes: number; total_bytes: number }; latest_backup?: { filename: string; bytes: number; modified_at: string } | null }
export type BackupItem = { filename: string; bytes: number; modified_at: string }
export type BackupCreated = { filename: string; created_at: string; database_bytes: number; market_file_count: number; market_bytes: number }
export type Settings = { timezone: string; theme: 'dark' | 'light'; default_equity: string; proxy_port: number }
export type TradeNote = { id: number; plan: string; tags: string[]; confidence: number; mood: string; followed_plan?: boolean | null; exit_reason?: string | null; created_at: string }

const base = (import.meta.env.VITE_API_URL || '/api').replace(/\/$/, '')

function apiKeyHeaders(): Record<string, string> {
  const key = (import.meta.env.VITE_API_KEY || localStorage.getItem('kline_api_key') || '').trim()
  return key ? { 'X-API-Key': key } : {}
}

async function request<T>(path: string, options?: RequestInit): Promise<T> {
  const response = await fetch(`${base}${path}`, {
    ...options,
    signal: options?.signal ?? AbortSignal.timeout(30000),
    headers: { 'Content-Type': 'application/json', ...apiKeyHeaders(), ...(options?.headers || {}) },
  })
  if (!response.ok) {
    const body = await response.json().catch(() => ({})) as { detail?: string }
    throw new Error(body.detail || `请求失败 ${response.status}`)
  }
  try {
    return await response.json() as Promise<T>
  } catch {
    throw new Error(`响应不是有效 JSON（${path}）`)
  }
}

export const api = {
  instruments: () => request<Instrument[]>('/instruments'),
  sessions: (limit = 200) => request<SessionSummary[]>(`/training-sessions?limit=${limit}`),
  getSession: (id: string) => request<Session>(`/training-sessions/${id}`),
  deleteAllSessions: () => request<{ sessions: number; orders: number; positions: number; snapshots: number; notes: number }>('/training-sessions?confirm=true', { method: 'DELETE' }),
  createSession: (body: { symbol: string; random_symbol?: boolean; timeframe: string; mode: 'free'; initial_equity: string; leverage: number; hide_symbol: boolean; hide_date: boolean }) => request<Session>('/training-sessions', { method: 'POST', body: JSON.stringify(body) }),
  advance: (id: string, expectedCursor?: number) => request<Session>(`/training-sessions/${id}/advance`, {
    method: 'POST',
    body: JSON.stringify(expectedCursor === undefined ? {} : { expected_cursor: expectedCursor }),
  }),
  pause: (id: string) => request<Session>(`/training-sessions/${id}/pause`, { method: 'POST' }),
  timeframe: (id: string, timeframe: string) => request<Session>(`/training-sessions/${id}/timeframe`, { method: 'POST', body: JSON.stringify({ timeframe }) }),
  order: (id: string, body: { side: 'long' | 'short'; quantity: string; leverage: number; stop_loss: string; take_profit: string; risk_percent: string; plan: string; idempotency_key: string; expected_cursor?: number; client_bar_time?: number }) => request<Session>(`/training-sessions/${id}/orders`, { method: 'POST', body: JSON.stringify(body) }),
  closePosition: (id: string, expectedCursor: number, idempotencyKey: string) => request<Session>(`/training-sessions/${id}/positions/close`, { method: 'POST', body: JSON.stringify({ expected_cursor: expectedCursor, idempotency_key: idempotencyKey }) }),
  note: (id: string, plan: string) => request<{ ok: boolean }>(`/training-sessions/${id}/notes`, { method: 'POST', body: JSON.stringify({ plan, tags: ['训练记录'], confidence: 3, mood: '平静' }) }),
  notes: (id: string) => request<TradeNote[]>(`/training-sessions/${id}/notes`),
  checkpoint: (id: string, body: Checkpoint) => request<{ ok: boolean; updated_at: string }>(`/training-sessions/${id}/checkpoint`, { method: 'PUT', body: JSON.stringify(body) }),
  complete: (id: string) => request<{ session: Session; report: Report }>(`/training-sessions/${id}/complete`, { method: 'POST' }),
  completeKeepalive: (id: string) => fetch(`${base}/training-sessions/${id}/complete`, {
    method: 'POST',
    keepalive: true,
    headers: { 'Content-Type': 'application/json', ...apiKeyHeaders() },
  }),
  // Keepalive abandon is intentionally NOT used on unload: refresh must leave
  // the session resumable. Explicit leave-workbench still calls api.complete.
  abandonOnExit: (_id: string) => {
    // no-op by design — session remains running/paused for reopen
  },
  report: (id: string) => request<Report>(`/reports/${id}`),
  snapshot: (id: string, entryCursor: number, exitCursor: number, timeframe?: string) => request<TradeSnapshot>(`/reports/${id}/snapshot?entry_cursor=${entryCursor}&exit_cursor=${exitCursor}${timeframe ? `&timeframe=${encodeURIComponent(timeframe)}` : ''}`),
  reports: (limit = 200) => request<ReportSummary[]>(`/reports?limit=${limit}`),
  summary: () => request<{ training_count: number; completed_count: number; win_rate: number; average_return: number; historical_total_profit: number }>('/statistics/summary'),
  settings: () => request<Settings>('/settings'),
  updateSettings: (body: Settings) => request<Settings>('/settings', { method: 'PUT', body: JSON.stringify(body) }),
  ranges: () => request<MarketRange[]>('/market-data/ranges'),
  health: () => request<SystemHealth>('/system/health'),
  backups: () => request<BackupItem[]>('/backups'),
  createBackup: () => request<BackupCreated>('/backups', { method: 'POST' }),
  downloadBackup: async (filename: string) => {
    const response = await fetch(`${base}/backups/${encodeURIComponent(filename)}/download`, {
      headers: apiKeyHeaders(),
      signal: AbortSignal.timeout(30000),
    })
    if (!response.ok) {
      const body = await response.json().catch(() => ({})) as { detail?: string }
      throw new Error(body.detail || `下载失败 ${response.status}`)
    }
    const url = URL.createObjectURL(await response.blob())
    try {
      const anchor = document.createElement('a')
      anchor.href = url
      anchor.download = filename
      anchor.click()
    } finally {
      window.setTimeout(() => URL.revokeObjectURL(url), 0)
    }
  },
  restoreBackup: (filename: string) => request<{ restored: boolean }>('/backups/restore', { method: 'POST', body: JSON.stringify({ filename, confirm: true }) }),
  importGold: async (file: File) => {
    const form = new FormData()
    form.append('file', file)
    const response = await fetch(`${base}/market-data/gold/import`, {
      method: 'POST',
      body: form,
      headers: apiKeyHeaders(),
      signal: AbortSignal.timeout(120000),
    })
    if (!response.ok) {
      const body = await response.json().catch(() => ({})) as { detail?: string }
      throw new Error(body.detail || `导入失败 ${response.status}`)
    }
    try {
      return await response.json() as Promise<{ symbol: string; imported: number }>
    } catch {
      throw new Error('黄金导入响应不是有效 JSON')
    }
  },
  sync: (body: { symbol: string; timeframe: string; start_time?: string; end_time?: string; days?: number }) => request<MarketJob>('/market-data/crypto/sync', { method: 'POST', body: JSON.stringify(body) }),
  binanceSymbols: () => request<BinanceSymbol[]>('/market-data/binance/symbols'),
  marketJob: (id: string) => request<MarketJob>(`/market-data/jobs/${id}`),
  activeMarketJob: (symbol?: string) => request<MarketJob | null>(`/market-data/jobs/active${symbol ? `?symbol=${encodeURIComponent(symbol)}` : ''}`),
  cancelMarketJob: (id: string) => request<MarketJob>(`/market-data/jobs/${id}/cancel`, { method: 'POST' }),
  marketGaps: (symbol?: string, timeframe = '1m') => request<{ timeframe: string; status: 'ok' | 'warning'; reports: MarketGap[] }>(`/market-data/gaps?timeframe=${encodeURIComponent(timeframe)}${symbol ? `&symbol=${encodeURIComponent(symbol)}` : ''}`),
  repairGap: (body: { symbol: string; timeframe: string; start_time: string; end_time: string }) => request<MarketJob>('/market-data/gaps/repair', { method: 'POST', body: JSON.stringify(body) }),
  validate: (symbol?: string) => request<{ status: 'ok' | 'warning'; checked: number; total_issues: number }>('/market-data/validate?timeframe=1m' + (symbol ? `&symbol=${encodeURIComponent(symbol)}` : '')),
}
