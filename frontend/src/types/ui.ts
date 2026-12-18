export type Page = 'lobby' | 'workbench' | 'calendar' | 'review' | 'market' | 'settings'
export type ToastKind = 'info' | 'success' | 'warning'
export type Toast = { id: number; message: string; kind: ToastKind }
export type OrderDraft = { side: 'long' | 'short'; quantity: string; leverage: number; stopLoss: string; takeProfit: string; riskPercent: string; note: string }
export type ChartPositionPlan = { drawingId?: string; entry: number; stop: number; target: number; side: 'long' | 'short' }
export type Settings = { timezone: string; theme: 'dark'; default_equity: string; proxy_port: number }
export type Theme = 'dark'
export type IndicatorConfig = { id: string; kind: 'SMA' | 'EMA'; period: number; color: string }
