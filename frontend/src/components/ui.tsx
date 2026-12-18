import type { ReactNode } from 'react'
import { ChevronRight, CircleAlert, CircleCheck, Info } from 'lucide-react'
import { formatDuration } from '../lib/format'
import type { Report } from '../api'
import type { Toast } from '../types/ui'

export function MiniStat({ icon, label, value, suffix, tone }: { icon: ReactNode; label: string; value: string; suffix: string; tone: string }) { return <div className={`mini-stat ${tone}`}><span className="mini-stat-icon">{icon}</span><span><small>{label}</small><strong>{value}<em>{suffix}</em></strong></span></div> }
export function SummaryTile({ icon, label, value, hint, positive }: { icon: ReactNode; label: string; value: string; hint: string; positive?: boolean }) { return <div className="calendar-summary-tile"><span className="calendar-summary-icon">{icon}</span><span><small>{label}</small><strong className={positive ? 'positive' : ''}>{value}</strong><em>{hint}</em></span></div> }
export function TrainingEntry({ tone, icon, title, subtitle, onClick }: { tone: string; icon: ReactNode; title: string; subtitle: string; onClick: () => void }) { return <button className={`training-entry ${tone}`} onClick={onClick}><span className="entry-icon">{icon}</span><span><strong>{title}</strong><small>{subtitle}</small></span><ChevronRight className="entry-arrow" size={19} /></button> }
export function MetricCard({ label, caption, value, secondary, secondaryValue, trend, icon, tone, progress, spark }: { label: string; caption: string; value: string; secondary: string; secondaryValue: string; trend?: string; icon: ReactNode; tone: string; progress?: number; spark?: boolean }) { return <div className="metric-card"><div className="metric-card-head"><h2>{label}</h2><span className={`metric-icon ${tone}`}>{icon}</span></div><div className="metric-pair"><div><span>{caption}</span><strong>{value}</strong>{spark && <Sparkline />}</div><div><span>{secondary}</span><strong className={trend?.startsWith('+') || secondaryValue.startsWith('+') ? 'positive' : ''}>{secondaryValue}</strong>{trend && <small className="positive">{trend}</small>}</div></div>{progress !== undefined && <><div className="progress-track"><i style={{ width: `${progress}%` }} /></div><div className="week-dots">一　二　三　四　五　六　日</div></>}</div> }
export function Sparkline() { return <div className="sparkline"><i /><i /><i /><i /><i /><i /><i /><i /><i /></div> }
export function Panel({ title, action, children, className = '' }: { title: string; action?: ReactNode; children: ReactNode; className?: string }) { return <section className={`panel ${className}`}><div className="panel-heading"><h2>{title}</h2>{action}</div>{children}</section> }
export function ContextStat({ label, value }: { label: string; value: string }) { return <div className="context-stat"><span>{label}</span><strong>{value}</strong></div> }
export function ToolButton({ icon, label, active = false, onClick }: { icon: ReactNode; label: string; active?: boolean; onClick: () => void }) { return <button type="button" className={active ? 'active' : ''} title={label} aria-label={label} aria-pressed={active} onClick={onClick}>{icon}</button> }
export function TradeStep({ number, title, aside, children }: { number: string; title: string; aside?: string; children: ReactNode }) { return <div className="trade-step"><div className="trade-step-title"><span>{number}</span><strong>{title}</strong>{aside && <small>{aside}</small>}</div>{children}</div> }
export function SummaryValue({ label, value, suffix, positive, negative }: { label: string; value: string; suffix?: string; positive?: boolean; negative?: boolean }) { return <div><span>{label} <Info size={13} /></span><strong className={positive ? 'positive' : negative ? 'negative' : ''}>{value} <small>{suffix}</small></strong></div> }
export function KeyStats({ report, profitFactor }: { report: Report; profitFactor: string }) {
  const pnlValues = report.orders.map(order => order.net_pnl).filter((value): value is number => typeof value === 'number')
  const profits = pnlValues.filter(value => value > 0)
  const losses = pnlValues.filter(value => value < 0)
  const durations = report.orders.map(order => order.holding_duration_seconds).filter((value): value is number => typeof value === 'number')
  const netProfit = report.final_equity - report.initial_equity
  const averageProfit = profits.length ? profits.reduce((sum, value) => sum + value, 0) / profits.length : null
  const averageLoss = losses.length ? losses.reduce((sum, value) => sum + value, 0) / losses.length : null
  const averageHolding = durations.length ? durations.reduce((sum, value) => sum + value, 0) / durations.length : null
  const expectedPayoff = report.trade_count ? netProfit / report.trade_count : null
  const statRows = [
    ['初始资金', `${report.initial_equity.toFixed(2)} USDT`, '最终净值', `${report.final_equity.toFixed(2)} USDT`],
    ['净收益', `${netProfit >= 0 ? '+' : ''}${netProfit.toFixed(2)} USDT`, '预期收益', expectedPayoff === null ? '—' : `${expectedPayoff >= 0 ? '+' : ''}${expectedPayoff.toFixed(2)} USDT`],
    ['平均盈利', averageProfit === null ? '—' : `+${averageProfit.toFixed(2)} USDT`, '平均亏损', averageLoss === null ? '—' : `${averageLoss.toFixed(2)} USDT`],
    ['最大单笔盈利', profits.length ? `+${Math.max(...profits).toFixed(2)} USDT` : '—', '最大单笔亏损', losses.length ? `${Math.min(...losses).toFixed(2)} USDT` : '—'],
    ['盈利因子', profitFactor, '最大回撤', `-${(report.max_drawdown_pct ?? 0).toFixed(2)}%`],
    ['盈利交易', `${report.wins} 笔`, '亏损交易', `${report.losses} 笔`],
    ['平均持仓时间', formatDuration(averageHolding), '交易总数', `${report.trade_count} 笔`],
  ]
  return <div className="review-card key-stats"><div className="card-heading"><div><p className="eyebrow">MT5 STYLE SUMMARY</p><h2>关键统计</h2></div><span>按本局已结算交易汇总</span></div><div className="key-stats-grid">{statRows.map(([label, value, secondLabel, secondValue]) => <div className="key-stat-row" key={label}><span>{label}</span><b>{value}</b><span>{secondLabel}</span><b>{secondValue}</b></div>)}</div></div>
}
export function DataSummary({ label, value, suffix, icon, positive }: { label: string; value: string; suffix?: string; icon: ReactNode; positive?: boolean }) { return <div className="data-summary"><div><span>{label}</span><strong className={positive ? 'positive' : ''}>{value}<small>{suffix}</small></strong></div><span className="data-summary-icon">{icon}</span></div> }
export function HealthLine({ label, value, status }: { label: string; value: string; status: string }) { return <div className="health-line"><span>{label}</span><b className="blue-value">{value}</b><i>{status}</i></div> }
export function ToastStack({ toasts }: { toasts: Toast[] }) { return <div className="toast-stack" role="status" aria-live="polite" aria-atomic="false">{toasts.map(toast => <div className={`toast toast-${toast.kind}`} key={toast.id}>{toast.kind === 'success' ? <CircleCheck size={16} /> : toast.kind === 'warning' ? <CircleAlert size={16} /> : <Info size={16} />}<span>{toast.message}</span></div>)}</div> }
