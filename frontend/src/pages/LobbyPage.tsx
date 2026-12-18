import { useEffect, useMemo, useRef, useState } from 'react'
import { ChevronRight, Info, Play, Search } from 'lucide-react'
import type { Instrument, ReportSummary, SessionSummary } from '../api'
import { formatDate, formatPct, localDateKey } from '../lib/format'
import { MetricCard, Panel, TrainingEntry } from '../components/ui'
import type { Page } from '../types/ui'

function LobbyPage({
  sessions,
  reports,
  summary,
  setPage,
  startTraining,
  trainingMode,
  setTrainingMode,
  trainingSymbol,
  setTrainingSymbol,
  instruments,
  onOpenSession,
  onResumeSession,
  resumeSession,
  onDismissResume,
}: {
  sessions: SessionSummary[]
  reports: ReportSummary[]
  summary: { training_count: number; completed_count: number; win_rate: number; average_return: number; historical_total_profit: number }
  setPage: (page: Page) => void
  startTraining: () => void
  trainingMode: 'specified' | 'random'
  setTrainingMode: (mode: 'specified' | 'random') => void
  trainingSymbol: string
  setTrainingSymbol: (symbol: string) => void
  instruments: Instrument[]
  onOpenSession: (sessionId: string) => void
  onResumeSession: (sessionId: string) => void
  resumeSession: SessionSummary | null
  onDismissResume: () => void
}) {
  const today = localDateKey(new Date().toISOString())
  const todaySessions = sessions.filter((item) => localDateKey(item.updated_at) === today)
  const reportMap = new Map(reports.map((item) => [item.session_id, item]))
  const trainingInstruments = instruments.filter((item) => item.market_type === 'crypto-perp' || item.symbol === 'XAUUSD')
  const [filterStatus, setFilterStatus] = useState<'all' | 'completed' | 'running' | 'paused'>('all')
  const [query, setQuery] = useState('')
  const [showAll, setShowAll] = useState(false)
  const tableRef = useRef<HTMLDivElement | null>(null)

  const filtered = useMemo(() => {
    const q = query.trim().toLowerCase()
    return sessions.filter((item) => {
      if (filterStatus !== 'all') {
        if (filterStatus === 'running' && item.status !== 'running') return false
        if (filterStatus === 'paused' && item.status !== 'paused') return false
        if (filterStatus === 'completed' && item.status !== 'completed') return false
      }
      if (!q) return true
      return item.symbol.toLowerCase().includes(q) || item.timeframe.includes(q) || item.mode.includes(q)
    })
  }, [sessions, filterStatus, query])

  const visibleRows = showAll ? filtered : filtered.slice(0, 8)

  useEffect(() => {
    if (showAll) tableRef.current?.scrollIntoView({ behavior: 'smooth', block: 'nearest' })
  }, [showAll])

  return (
    <div className="page page-lobby">
      {resumeSession && (
        <div className="resume-banner" role="status">
          <div>
            <strong>有一局未完成的训练</strong>
            <p>
              {resumeSession.symbol} · {resumeSession.timeframe} ·{' '}
              {resumeSession.status === 'paused' ? '已暂停' : '进行中'} · 更新于 {formatDate(resumeSession.updated_at)}
            </p>
          </div>
          <div className="resume-actions">
            <button className="primary-btn compact" type="button" onClick={() => onResumeSession(resumeSession.id)}>
              继续训练
            </button>
            <button className="ghost-btn compact" type="button" onClick={onDismissResume}>
              稍后
            </button>
          </div>
        </div>
      )}

      <div className="lobby-head">
        <div>
          <p className="eyebrow cyan">观澜 / 训练终端</p>
          <h1>训练大厅</h1>
        </div>
        <div className="page-top-actions" style={{ margin: 0 }}>
          <button className="outline-btn" type="button" onClick={() => setPage('calendar')}>
            训练日历
          </button>
          <button className="outline-btn" type="button" onClick={() => setPage('review')}>
            数据中心
          </button>
        </div>
      </div>

      <div className="lobby-top">
        <section className="metric-grid" style={{ gridTemplateColumns: 'repeat(3, minmax(0, 1fr))' }}>
          <MetricCard
            label="训练表现"
            caption="完成局数"
            value={String(summary.completed_count)}
            secondary="胜率"
            secondaryValue={summary.completed_count ? summary.win_rate.toFixed(1) + '%' : '—'}
            trend={summary.completed_count ? '平均收益 ' + formatPct(summary.average_return) : undefined}
            icon={<Play />}
            tone="blue"
          />
          <MetricCard
            label="账户数据"
            caption="训练记录"
            value={String(summary.training_count)}
            secondary="今日"
            secondaryValue={String(todaySessions.length)}
            icon={<Play />}
            tone="teal"
            spark
          />
          <MetricCard
            label="历史总收益"
            caption="所有训练局"
            value={`${summary.historical_total_profit >= 0 ? '+' : ''}${summary.historical_total_profit.toFixed(2)}`}
            secondary="结算范围"
            secondaryValue={`${summary.completed_count} 局`}
            icon={<Play />}
            tone="purple"
          />
        </section>

        <section className="training-launch" style={{ margin: 0 }}>
          <div className="training-launch-copy">
            <span className="eyebrow">TRAINING SETUP</span>
            <h2>开始训练</h2>
            <p>
              {trainingMode === 'random'
                ? '品种与历史起点均匀抽取，并避开没有完整训练空间的短数据。'
                : '固定品种随机历史起点，连续训练时优先切换到其他年份。'}
            </p>
          </div>
          <div className="training-launch-controls">
            <div className="segmented-control">
              <button type="button" className={trainingMode === 'specified' ? 'active' : ''} onClick={() => setTrainingMode('specified')}>
                指定品种
              </button>
              <button type="button" className={trainingMode === 'random' ? 'active' : ''} onClick={() => setTrainingMode('random')}>
                随机品种
              </button>
            </div>
            {trainingMode === 'specified' && (
              <select value={trainingSymbol} onChange={(event) => setTrainingSymbol(event.target.value)} aria-label="训练品种">
                {trainingInstruments.map((item) => (
                  <option key={item.symbol} value={item.symbol}>
                    {item.symbol} · {item.market_type === 'gold-cfd' ? '黄金 CFD' : '永续合约'}
                  </option>
                ))}
                {!trainingInstruments.length && <option value="BTCUSDT">BTCUSDT</option>}
              </select>
            )}
          </div>
          <TrainingEntry
            tone="blue"
            icon={<Play fill="currentColor" />}
            title="开始训练"
            subtitle={trainingMode === 'random' ? '随机选择品种开始' : `使用 ${trainingSymbol} · 随机历史起点`}
            onClick={startTraining}
          />
        </section>
      </div>

      <Panel
        title="最近训练记录"
        action={
          <button className="link-btn" type="button" onClick={() => setPage('review')}>
            查看全部 <ChevronRight size={15} />
          </button>
        }
        className="recent-panel"
      >
        <div className="table-filters">
          <div style={{ position: 'relative', flex: '0 1 220px' }}>
            <Search
              size={14}
              style={{ position: 'absolute', left: 10, top: '50%', transform: 'translateY(-50%)', color: 'var(--muted)' }}
            />
            <input
              style={{ width: '100%', paddingLeft: 30 }}
              value={query}
              onChange={(event) => setQuery(event.target.value)}
              placeholder="搜索品种 / 周期"
              aria-label="搜索训练"
            />
          </div>
          <select value={filterStatus} onChange={(event) => setFilterStatus(event.target.value as typeof filterStatus)} aria-label="状态筛选">
            <option value="all">全部状态</option>
            <option value="running">进行中</option>
            <option value="paused">已暂停</option>
            <option value="completed">已完成</option>
          </select>
        </div>
        <div ref={tableRef}>
          {visibleRows.length ? (
            <table className="session-table">
              <thead>
                <tr>
                  <th>品种</th>
                  <th>周期</th>
                  <th>模式</th>
                  <th>状态</th>
                  <th>收益率</th>
                  <th>更新时间</th>
                  <th></th>
                </tr>
              </thead>
              <tbody>
                {visibleRows.map((item) => {
                  const result = item.status === 'completed' ? '已完成' : item.status === 'paused' ? '已暂停' : item.status === 'abandoned' ? '已放弃' : '进行中'
                  const returnPct = reportMap.get(item.id)?.return_pct
                  const returnClass = returnPct === undefined ? 'muted' : returnPct >= 0 ? 'positive' : 'negative'
                  return (
                    <tr key={item.id}>
                      <td>
                        <button type="button" className="session-title-link" onClick={() => onOpenSession(item.id)}>
                          {item.symbol}
                        </button>
                      </td>
                      <td>{item.timeframe}</td>
                      <td>{item.mode === 'blind' ? '盲盒' : '自由'}</td>
                      <td>{result}</td>
                      <td className={`session-return ${returnClass}`}>{returnPct === undefined ? '—' : formatPct(returnPct)}</td>
                      <td>{formatDate(item.updated_at)}</td>
                      <td>
                        <button type="button" className="link-btn" onClick={() => onOpenSession(item.id)}>
                          打开
                        </button>
                      </td>
                    </tr>
                  )
                })}
              </tbody>
            </table>
          ) : (
            <div className="data-note">
              <Info size={16} />
              {sessions.length ? '没有匹配的训练记录' : '还没有训练记录，从上方开始第一局。'}
            </div>
          )}
        </div>
        {filtered.length > 8 && (
          <button className="ghost-btn compact" type="button" style={{ marginTop: 12 }} onClick={() => setShowAll((value) => !value)}>
            {showAll ? '收起列表' : `展开全部 ${filtered.length} 条`}
          </button>
        )}
      </Panel>
    </div>
  )
}

export default LobbyPage
