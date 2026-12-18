export const localTimeZone = Intl.DateTimeFormat().resolvedOptions().timeZone || 'UTC'

export const parseApiDate = (value: string) => new Date(/(?:Z|[+-]\d{2}:?\d{2})$/.test(value) ? value : `${value}Z`)

export const formatPrice = (value: number, symbol = 'BTCUSDT') => symbol === 'XAUUSD' ? value.toFixed(2) : value.toLocaleString('en-US', { maximumFractionDigits: 2 })

export const formatPct = (value: number) => `${value >= 0 ? '+' : ''}${value.toFixed(2)}%`

export const formatDate = (value?: string | null) => value ? parseApiDate(value).toLocaleString('zh-CN', { timeZone: localTimeZone, hour12: false, month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit' }) : '—'

export const formatLocalDate = (value?: string | null) => value ? parseApiDate(value).toLocaleDateString('zh-CN', { timeZone: localTimeZone }) : '—'

export const localDateKey = (value: string) => {
  const parts = new Intl.DateTimeFormat('zh-CN', { timeZone: localTimeZone, year: 'numeric', month: '2-digit', day: '2-digit' }).formatToParts(parseApiDate(value))
  const part = (type: string) => parts.find(item => item.type === type)?.value || ''
  return `${part('year')}-${part('month')}-${part('day')}`
}

export const formatDuration = (seconds?: number | null) => {
  if (seconds === null || seconds === undefined) return '暂无成交时间'
  const minutes = Math.max(0, Math.round(seconds / 60))
  if (minutes < 1) return '不到 1 分钟'
  const hours = Math.floor(minutes / 60)
  const rest = minutes % 60
  return [hours ? `${hours}小时` : '', rest ? `${rest}分钟` : ''].filter(Boolean).join('')
}

export const sourceLabel = (source: string) => source === 'binance-futures' ? 'BINANCE 历史' : source === 'dukascopy-xauusd-bid' ? 'DUKASCOPY 报价' : '本地历史'

export const drawingTypeLabel = (type: string) => ({ 'horizontal-line': '水平线', 'trend-line': '趋势线', 'parallel-channel': '平行通道', rectangle: '矩形', 'long-position': '多头盈亏比', 'short-position': '空头盈亏比' } as Record<string, string>)[type] || '绘图'
