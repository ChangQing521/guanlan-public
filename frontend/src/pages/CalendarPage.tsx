import { useEffect, useMemo, useState } from 'react'
import { BarChart3, CalendarDays, ChevronLeft, ChevronRight, Info, Target, TrendingUp } from 'lucide-react'
import type { ReportSummary, SessionSummary } from '../api'
import { formatPct, localDateKey, parseApiDate } from '../lib/format'
import { SummaryTile } from '../components/ui'

function CalendarPage({ sessions, reports, onOpenDay }: { sessions: SessionSummary[]; reports: ReportSummary[]; onOpenDay: (items: SessionSummary[], dateKey: string) => void }) {
  const reportMap = useMemo(() => new Map(reports.map(item => [item.session_id, item])), [reports])
  const [calendarMonth, setCalendarMonth] = useState(() => {
    const latest = sessions[0]?.updated_at ? parseApiDate(sessions[0].updated_at) : new Date()
    return new Date(latest.getFullYear(), latest.getMonth(), 1)
  })
  const pad = (value: number) => String(value).padStart(2, '0')
  const dateKey = (value: string) => {
    return localDateKey(value)
  }
  const dayKey = (value: Date) => value.getFullYear() + '-' + pad(value.getMonth() + 1) + '-' + pad(value.getDate())
  const monthPrefix = calendarMonth.getFullYear() + '-' + pad(calendarMonth.getMonth() + 1)
  const sessionsByDay = useMemo(() => {
    const map = new Map<string, SessionSummary[]>()
    sessions.forEach(item => {
      const key = dateKey(item.updated_at)
      map.set(key, [...(map.get(key) || []), item])
    })
    return map
  }, [sessions])
  const cells = useMemo(() => {
    const first = new Date(calendarMonth.getFullYear(), calendarMonth.getMonth(), 1)
    const offset = (first.getDay() + 6) % 7
    const count = new Date(calendarMonth.getFullYear(), calendarMonth.getMonth() + 1, 0).getDate()
    const total = Math.ceil((offset + count) / 7) * 7
    return Array.from({ length: total }, (_, index) => new Date(calendarMonth.getFullYear(), calendarMonth.getMonth(), index - offset + 1))
  }, [calendarMonth])
  const monthSessions = sessions.filter(item => dateKey(item.updated_at).startsWith(monthPrefix))
  const monthReports = reports.filter(item => dateKey(item.updated_at).startsWith(monthPrefix))
  const trainingDays = new Set(monthSessions.map(item => dateKey(item.updated_at))).size
  const completedCount = monthSessions.filter(item => item.status === 'completed').length
  const totalWins = monthReports.reduce((sum, item) => sum + item.wins, 0)
  const totalLosses = monthReports.reduce((sum, item) => sum + item.losses, 0)
  const totalTrades = monthReports.reduce((sum, item) => sum + item.trade_count, 0)
  const winRate = totalTrades ? totalWins / totalTrades * 100 : 0
  const averageReturn = monthReports.length ? monthReports.reduce((sum, item) => sum + item.return_pct, 0) / monthReports.length : 0
  const monthLabel = calendarMonth.toLocaleDateString('zh-CN', { year: 'numeric', month: 'long' })
  const todayKey = dayKey(new Date())
  const shiftMonth = (delta: number) => setCalendarMonth(current => new Date(current.getFullYear(), current.getMonth() + delta, 1))

  return <div className="page page-review page-calendar">
    <div className="calendar-page-head"><div><p className="eyebrow cyan">TRAINING ARCHIVE / CALENDAR</p><h1>训练日历</h1><p>按日期查看训练活动和本月概览，不在日历里混入单局报告。</p></div></div>
    <div className="calendar-toolbar"><div className="month-switch"><button aria-label="上个月" onClick={() => shiftMonth(-1)}><ChevronLeft size={17} /></button><strong>{monthLabel}</strong><button aria-label="下个月" onClick={() => shiftMonth(1)}><ChevronRight size={17} /></button></div><div className="calendar-legend"><span><i className="calendar-dot done" />已完成</span><span><i className="calendar-dot active" />进行中</span></div></div>
    <div className="calendar-layout">
      <section className="calendar-card"><div className="calendar-weekdays">{['周一', '周二', '周三', '周四', '周五', '周六', '周日'].map(day => <span key={day}>{day}</span>)}</div><div className="calendar-grid">{cells.map(day => {
        const key = dayKey(day)
        const daySessions = sessionsByDay.get(key) || []
        const dayReports = daySessions.map(item => reportMap.get(item.id)).filter((item): item is ReportSummary => Boolean(item))
        const dayReturn = dayReports.length ? dayReports.reduce((sum, item) => sum + item.return_pct, 0) / dayReports.length : null
        const classes = 'calendar-day ' + (day.getMonth() !== calendarMonth.getMonth() ? 'outside ' : '') + (key === todayKey ? 'today' : '')
        return <button key={key} className={classes} disabled={!daySessions.length} onClick={() => onOpenDay(daySessions, key)}><strong>{day.getDate()}</strong>{daySessions.length ? <><span className="calendar-dots">{daySessions.slice(0, 4).map(item => <i key={item.id} className={'calendar-dot ' + (item.status === 'completed' ? 'done' : 'active')} />)}</span><span className="calendar-day-meta"><small>{daySessions.length}局</small>{dayReturn === null ? <small className="calendar-pending">进行中</small> : <small className={dayReturn >= 0 ? 'positive' : 'negative'}>{formatPct(dayReturn)}</small>}</span></> : null}</button>
      })}</div></section>
      <aside className="calendar-summary"><div className="calendar-summary-head"><p className="eyebrow">MONTHLY PULSE</p><h2>本月概览</h2></div><SummaryTile icon={<CalendarDays />} label="训练天数" value={trainingDays + ' 天'} hint="本月有训练记录的日期" /><SummaryTile icon={<BarChart3 />} label="完成局数" value={completedCount + ' 局'} hint="已生成复盘报告的训练" /><SummaryTile icon={<Target />} label="胜率" value={winRate.toFixed(1) + '%'} hint="按已平仓交易计算" /><SummaryTile icon={<TrendingUp />} label="平均收益" value={formatPct(averageReturn)} hint="本月已完成训练平均值" positive={averageReturn >= 0} /></aside>
    </div>
    {!sessions.length && <div className="calendar-empty"><CalendarDays size={18} />还没有训练记录，点击首页“开始训练”创建第一局。</div>}
    <div className="review-disclaimer"><Info size={15} />日历统计按训练更新时间归档，单局数据请前往训练数据中心查看。</div>
  </div>
}

export default CalendarPage
