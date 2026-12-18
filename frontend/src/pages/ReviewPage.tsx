import { useEffect, useMemo, useRef, useState } from 'react'
import { Check, Database, Info, LineChart, RefreshCw, Trash2 } from 'lucide-react'
import { api, type Report, type ReportSummary, type SessionSummary, type TradeSnapshot } from '../api'
import { CandlestickSeries, ColorType, CrosshairMode, LineStyle, createChart, createSeriesMarkers } from 'lightweight-charts'
import { formatDate, formatDuration, formatPct, formatPrice, localDateKey } from '../lib/format'
import { TIMEFRAMES } from '../config/nav'
import { KeyStats, SummaryValue } from '../components/ui'
import EquityChart from '../features/chart/EquityChart'
import type { ToastKind } from '../types/ui'

function ReviewPage({ sessions, reports, selectedSession, setSelectedSessionId, selectedReport, reviewTab, setReviewTab, notes, setNotes, onSaveNote, onNotify, startTraining, clearTrainingArchive, dateFilter, clearDateFilter}: { sessions: SessionSummary[]; reports: ReportSummary[]; selectedSession: SessionSummary | null; setSelectedSessionId: (id: string) => void; selectedReport: Report | null; reviewTab: string; setReviewTab: (tab: string) => void; notes: string; setNotes: (notes: string) => void; onSaveNote: (value: string) => void; onNotify: (message: string, kind?: ToastKind) => void; startTraining: () => void; clearTrainingArchive: () => void; dateFilter: string | null; clearDateFilter: () => void }) {
  const tabs = ['报告概览', '净值曲线', '交易明细', '交易快照', '交易笔记']
  const reportMap = useMemo(() => new Map(reports.map(item => [item.session_id, item])), [reports])
  const [symbolFilter, setSymbolFilter] = useState('all')
  const [statusFilter, setStatusFilter] = useState('all')
  const [sortNewest, setSortNewest] = useState(true)
  const [selectedTrade, setSelectedTrade] = useState<Report['orders'][number] | null>(null)
  const [tradeSnapshot, setTradeSnapshot] = useState<TradeSnapshot | null>(null)
  const [snapshotTimeframe, setSnapshotTimeframe] = useState('4h')
  const symbols = Array.from(new Set(sessions.map(item => item.symbol)))
  const filteredSessions = useMemo(() => {
    const next = sessions.filter(item => (symbolFilter === 'all' || item.symbol === symbolFilter) && (statusFilter === 'all' || item.status === statusFilter) && (!dateFilter || localDateKey(item.updated_at) === dateFilter))
    return sortNewest ? next : [...next].reverse()
  }, [sessions, symbolFilter, statusFilter, sortNewest, dateFilter])
  const openReport = selectedReport !== null && selectedSession?.status === 'completed'
  useEffect(() => { setSelectedTrade(null); setTradeSnapshot(null); setSnapshotTimeframe(selectedReport?.timeframe || '4h') }, [selectedSession?.id, selectedReport?.session_id, selectedReport?.timeframe])
  useEffect(() => {
    if (!selectedTrade || !selectedReport) { setTradeSnapshot(null); return }
    const entryCursor = selectedTrade.entry_snapshot_cursor ?? selectedTrade.snapshot_cursor ?? 1
    const exitCursor = selectedTrade.exit_snapshot_cursor ?? selectedTrade.snapshot_cursor ?? entryCursor
    let active = true
    setTradeSnapshot(null)
    void api.snapshot(selectedReport.session_id, entryCursor, exitCursor, snapshotTimeframe).then(value => { if (active) setTradeSnapshot(value) }).catch(error => { if (active) onNotify(error instanceof Error ? error.message : '读取交易快照失败', 'warning') })
    return () => { active = false }
  }, [selectedTrade?.id, selectedReport?.session_id, snapshotTimeframe])
  const selectTrade = (order: Report['orders'][number]) => {
    setSelectedTrade(order)
    setReviewTab('交易快照')
  }
  return <div className="page page-review page-data-center">
    <div className="data-center-head"><div><p className="eyebrow cyan">TRAINING DATA CENTER</p><h1>训练数据中心</h1><p>逐局查看训练结果、净值曲线、交易明细和训练笔记。</p></div><div className="data-center-actions"><button className="danger-btn compact" onClick={clearTrainingArchive}><Trash2 size={14} />删除全部记录</button></div></div>
    <div className="filter-row data-center-filters"><label>品种<select aria-label="按品种筛选" value={symbolFilter} onChange={event => setSymbolFilter(event.target.value)}><option value="all">全部品种</option>{symbols.map(symbol => <option key={symbol} value={symbol}>{symbol}</option>)}</select></label><label>状态<select aria-label="按状态筛选" value={statusFilter} onChange={event => setStatusFilter(event.target.value)}><option value="all">全部状态</option><option value="completed">已完成</option><option value="running">进行中</option><option value="paused">已暂停</option></select></label><label>排序<select aria-label="记录排序" value={sortNewest ? "newest" : "oldest"} onChange={event => setSortNewest(event.target.value === "newest")}><option value="newest">最近更新</option><option value="oldest">最早更新</option></select></label>{dateFilter && <button className="filter-date-chip" onClick={clearDateFilter}>日期：{dateFilter} ×</button>}<span className="filter-spacer" /><span className="filter-count">共 {filteredSessions.length} 条记录</span></div>
    <div className="review-layout">
      <aside className="record-sidebar"><div className="record-title"><p className="eyebrow">SESSION INDEX</p><h2>训练记录</h2><span>共 {filteredSessions.length} 条记录</span></div>{filteredSessions.length ? filteredSessions.map(item => { const summary = reportMap.get(item.id); const status = item.status === 'completed' ? '已完成' : item.status === 'paused' ? '已暂停' : '进行中'; return <button className={'record-item ' + (selectedSession?.id === item.id ? 'active' : '')} key={item.id} onClick={() => { setSelectedSessionId(item.id); setReviewTab('报告概览') }}><strong>{item.symbol}</strong><span><em>{formatDate(item.updated_at)} · {status}</em><b className={summary && summary.return_pct >= 0 ? 'positive' : summary ? 'negative' : ''}>{summary ? formatPct(summary.return_pct) : '未结算'}</b></span></button> }) : <div className="calendar-empty record-empty"><Database size={17} />还没有训练记录</div>}</aside>
      <section className="report-main">{selectedSession ? <><div className="report-header"><div><h1>{selectedSession.symbol}</h1><span>最近更新：{formatDate(selectedSession.updated_at)} · {selectedSession.status === 'completed' ? '已完成' : '进行中'}</span></div><div className="report-header-actions"><button className="primary-btn compact" onClick={startTraining}><RefreshCw size={15} />开始新训练</button></div></div><div className="report-tabs">{tabs.map(tab => <button key={tab} className={reviewTab === tab ? 'active' : ''} onClick={() => setReviewTab(tab)}>{tab}</button>)}</div>{!openReport ? <div className="review-card"><div className="data-note"><Info size={17} />本局尚未结束，关闭训练页面时会自动收口。</div></div> : reviewTab === '报告概览' ? <ReviewOverview report={selectedReport!} onNotify={onNotify} /> : reviewTab === '净值曲线' ? <div className="large-review-chart"><div className="section-title"><div><p className="eyebrow">EQUITY JOURNEY</p><h2>训练净值曲线</h2></div><span className={selectedReport!.return_pct >= 0 ? 'positive' : 'negative'}>{formatPct(selectedReport!.return_pct)}</span></div><EquityChart snapshots={selectedReport!.snapshots} /></div> : reviewTab === '交易明细' ? <TradeDetails report={selectedReport!} onSelectTrade={selectTrade} /> : reviewTab === '交易快照' ? <TradeSnapshotView snapshot={tradeSnapshot} trade={selectedTrade} report={selectedReport!} timeframe={snapshotTimeframe} onTimeframeChange={setSnapshotTimeframe} /> : <NotesPanel notes={notes} setNotes={setNotes} onSave={onSaveNote} />}</> : <div className="calendar-empty"><Database size={18} />选择左侧训练记录查看单局数据。</div>}</section>
    </div>
    <div className="review-disclaimer"><Info size={15} />数据中心展示每一局训练的详细结果，数据来自训练 API。</div>
  </div>
}

function ReviewOverview({ report, onNotify }: { report: Report; onNotify: (message: string, kind?: ToastKind) => void }) {
  const [chartMode, setChartMode] = useState<'line' | 'area'>('line')
  const totalResults = report.trade_count
  const breakevenCount = Math.max(0, totalResults - report.wins - report.losses)
  const winShare = totalResults ? report.wins / totalResults * 100 : 0
  const lossShare = totalResults ? report.losses / totalResults * 100 : 0
  const profitValues = report.orders.map(order => order.net_pnl).filter((value): value is number => typeof value === 'number' && value > 0)
  const lossValues = report.orders.map(order => order.net_pnl).filter((value): value is number => typeof value === 'number' && value < 0)
  const grossProfit = profitValues.reduce((sum, value) => sum + value, 0)
  const grossLoss = Math.abs(lossValues.reduce((sum, value) => sum + value, 0))
  const distributionStyle = totalResults ? { background: `conic-gradient(#1bd5b3 0 ${winShare}%, #f25c58 ${winShare}% ${winShare + lossShare}%, #64798a ${winShare + lossShare}% 100%)` } : { background: '#41596c' }
  const profitFactor = report.profit_factor === null ? '—' : report.profit_factor.toFixed(2)
  return <>
    <div className="kpi-row">
      <div className="kpi-card"><small>总收益率</small><strong className={report.return_pct >= 0 ? 'positive' : 'negative'}>{formatPct(report.return_pct)}</strong></div>
      <div className="kpi-card"><small>最终净值</small><strong>{report.final_equity.toFixed(2)}</strong></div>
      <div className="kpi-card"><small>胜率</small><strong>{report.win_rate.toFixed(1)}%</strong></div>
      <div className="kpi-card"><small>最大回撤</small><strong className="negative">-{(report.max_drawdown_pct ?? 0).toFixed(2)}%</strong></div>
      <div className="kpi-card"><small>盈亏比</small><strong>{profitFactor}</strong></div>
    </div>
    <div className="report-summary"><SummaryValue label="总收益率" value={formatPct(report.return_pct)} positive={report.return_pct >= 0} negative={report.return_pct < 0} /><SummaryValue label="最终净值" value={report.final_equity.toFixed(2)} suffix="USDT" positive={report.final_equity >= report.initial_equity} /><SummaryValue label="胜率" value={`${report.win_rate.toFixed(1)}%`} /><SummaryValue label="最大回撤" value={`-${(report.max_drawdown_pct ?? 0).toFixed(2)}%`} negative /><SummaryValue label="交易总数" value={String(report.trade_count)} /></div>
    <div className="overview-grid">
      <div className="review-card equity-review-card"><div className="card-heading"><div><p className="eyebrow">EQUITY CURVE</p><h2>净值曲线</h2><span>初始资金 {report.initial_equity.toFixed(2)} USDT</span></div><div className="segmented"><button className={chartMode === 'line' ? 'active' : ''} onClick={() => { setChartMode('line'); onNotify('已切换为线形图', 'info') }}>线形图</button><button className={chartMode === 'area' ? 'active' : ''} onClick={() => { setChartMode('area'); onNotify('已切换为面积图', 'info') }}>面积图</button></div></div><EquityChart snapshots={report.snapshots} area={chartMode === 'area'} /></div>
      <div className="overview-side"><div className="review-card distribution-card"><div className="card-heading"><div><p className="eyebrow">OUTCOME MIX</p><h2>收益分布</h2></div><span className="distribution-total">{totalResults ? `${totalResults} 笔已结算` : '暂无已结算交易'}</span></div><div className="distribution-content"><div className="donut donut-profit" style={distributionStyle}><span>{totalResults ? report.win_rate.toFixed(0) + '%' : '—'}<small>胜率</small></span></div><div className="distribution-breakdown"><div className="distribution-row"><span><i className="green-dot" />盈利</span><b>{report.wins} 笔</b><strong className="positive">+{grossProfit.toFixed(2)} USDT</strong></div><div className="distribution-row"><span><i className="red-dot" />亏损</span><b>{report.losses} 笔</b><strong className="negative">-{grossLoss.toFixed(2)} USDT</strong></div>{breakevenCount > 0 && <div className="distribution-row"><span><i className="gray-dot" />持平</span><b>{breakevenCount} 笔</b><strong>—</strong></div>}<div className="distribution-total-row"><span>净收益</span><strong className={report.return_pct >= 0 ? 'positive' : 'negative'}>{formatPct(report.return_pct)}</strong></div></div></div></div></div>
      <KeyStats report={report} profitFactor={profitFactor} />
    </div>
  </>
}
function TradeDetails({ report, onSelectTrade }: { report: Report; onSelectTrade: (order: Report['orders'][number]) => void }) { return <div className="review-card trade-details"><div className="card-heading"><div><p className="eyebrow">DECISION LOG</p><h2>交易明细</h2><span>点击任意成交行，查看当时开仓和平仓的 K 线快照</span></div></div><div className="table-wrap"><table><thead><tr><th>方向</th><th>成交价</th><th>数量</th><th>手续费</th><th>持仓时间</th><th>收益</th><th>执行备注</th></tr></thead><tbody>{report.orders.length ? report.orders.map(order => <tr key={order.id} className="trade-row-clickable" onClick={() => onSelectTrade(order)} title="点击查看开平仓 K 线快照"><td><span className={`trade-side ${order.side === 'long' ? 'long' : order.side === 'short' ? 'short' : ''}`}>{order.side === 'long' ? '做多' : order.side === 'short' ? '做空' : '平仓'}</span></td><td>{formatPrice(order.price, report.symbol)}</td><td>{order.quantity}</td><td>{order.fee.toFixed(4)}</td><td>{formatDuration(order.holding_duration_seconds)}</td><td className={order.net_pnl === null || order.net_pnl === undefined ? '' : order.net_pnl >= 0 ? 'positive' : 'negative'}>{order.net_pnl === null || order.net_pnl === undefined ? '—' : `${order.net_pnl >= 0 ? '+' : ''}${order.net_pnl.toFixed(2)}`}</td><td>{order.note || '—'}</td></tr>) : <tr><td colSpan={7}>本局没有成交记录</td></tr>}</tbody></table></div></div> }
function TradeSnapshotView({ snapshot, trade, report, timeframe, onTimeframeChange }: { snapshot: TradeSnapshot | null; trade: Report['orders'][number] | null; report: Report; timeframe: string; onTimeframeChange: (timeframe: string) => void }) {
  if (!trade) return <div className="review-card trade-snapshot-empty"><div className="data-note"><LineChart size={18} />请先在交易明细中点击一笔交易，查看开仓和平仓所在的 K 线区间。</div></div>
  const entryCursor = trade.entry_snapshot_cursor ?? trade.snapshot_cursor ?? 1
  const exitCursor = trade.exit_snapshot_cursor ?? trade.snapshot_cursor ?? entryCursor
  const entryOrder = report.orders.find(order => order.side !== 'close' && order.snapshot_cursor === entryCursor)
  const exitOrder = report.orders.find(order => order.side === 'close' && order.snapshot_cursor === exitCursor)
  return <div className="review-card trade-snapshot-card"><div className="card-heading"><div><p className="eyebrow">TRADE SNAPSHOT</p><h2>开平仓 K 线快照</h2><span>按实际开仓和平仓时间标记交易位置，可切换观察周期</span></div><div className="snapshot-prices"><span>开仓 <b>{formatPrice(entryOrder?.price ?? (trade.side === 'close' ? 0 : trade.price), report.symbol)}</b></span><span>平仓 <b>{formatPrice(exitOrder?.price ?? (trade.side === 'close' ? trade.price : 0), report.symbol)}</b></span></div></div><div className="snapshot-toolbar"><span>观察周期</span><div className="segmented">{TIMEFRAMES.map(item => <button key={item} className={timeframe === item ? 'active' : ''} onClick={() => onTimeframeChange(item)}>{item}</button>)}</div></div>{snapshot ? <SnapshotCandleChart snapshot={snapshot} symbol={report.symbol} entryPrice={entryOrder?.price ?? (trade.side === 'close' ? null : trade.price)} exitPrice={exitOrder?.price ?? (trade.side === 'close' ? trade.price : null)} /> : <div className="snapshot-loading"><RefreshCw className="spin" size={18} />正在读取开平仓 K 线…</div>}</div>
}
function SnapshotCandleChart({ snapshot, symbol, entryPrice, exitPrice }: { snapshot: TradeSnapshot; symbol: string; entryPrice: number | null; exitPrice: number | null }) {
  const ref = useRef<HTMLDivElement>(null)
  useEffect(() => {
    if (!ref.current || !snapshot.candles.length) return
    const chart = createChart(ref.current, { height: 460, autoSize: true, layout: { background: { type: ColorType.Solid, color: 'transparent' }, textColor: '#8195aa', fontFamily: 'IBM Plex Sans, Noto Sans SC, sans-serif' }, grid: { vertLines: { color: 'rgba(54, 76, 96, .18)' }, horzLines: { color: 'rgba(54, 76, 96, .22)' } }, crosshair: { mode: CrosshairMode.Normal }, rightPriceScale: { borderVisible: false }, timeScale: { borderVisible: false, timeVisible: true, secondsVisible: false } })
    const series = chart.addSeries(CandlestickSeries, { upColor: '#18b7a1', downColor: '#e66b66', borderVisible: false, wickUpColor: '#18b7a1', wickDownColor: '#e66b66' })
    series.setData(snapshot.candles.map(candle => ({ time: candle.time as any, open: candle.open, high: candle.high, low: candle.low, close: candle.close })))
    const markers = [{ time: snapshot.entry_candle_time as any, position: 'belowBar' as const, color: '#22d3b4', shape: 'arrowUp' as const, text: '开仓' }, { time: snapshot.exit_candle_time as any, position: 'aboveBar' as const, color: '#ef6b6a', shape: 'arrowDown' as const, text: '平仓' }].filter(marker => marker.time !== null)
    createSeriesMarkers(series, markers)
    if (entryPrice !== null) series.createPriceLine({ price: entryPrice, color: '#22d3b4', lineWidth: 1, lineStyle: LineStyle.Dashed, axisLabelVisible: true, title: '开仓' })
    if (exitPrice !== null && exitPrice !== entryPrice) series.createPriceLine({ price: exitPrice, color: '#ef6b6a', lineWidth: 1, lineStyle: LineStyle.Dashed, axisLabelVisible: true, title: '平仓' })
    chart.timeScale().fitContent()
    return () => chart.remove()
  }, [snapshot, entryPrice, exitPrice])
  return <><div className="snapshot-chart-meta"><span>{symbol} · {snapshot.timeframe}</span><span>开仓位置已标记</span><span>平仓位置已标记</span></div><div className="snapshot-candle-host" ref={ref}>{!snapshot.candles.length && <span className="chart-empty">本笔交易没有可用 K 线</span>}</div></>
}
function NotesPanel({ notes, setNotes, onSave }: { notes: string; setNotes: (value: string) => void; onSave: (value: string) => void }) { return <div className="review-card notes-panel"><div className="card-heading"><div><p className="eyebrow">REVIEW JOURNAL</p><h2>交易笔记</h2><span>把一次训练沉淀成下一次的判断依据。</span></div><button className="primary-btn compact" onClick={() => onSave(notes)}><Check size={15} />保存笔记</button></div><textarea maxLength={500} aria-label="交易笔记" value={notes} onChange={event => setNotes(event.target.value)} /><div className="notes-footer"><span>建议记录：入场依据、风险控制、情绪变化、下一局实验</span><span>{notes.length} / 500</span></div></div> }

export default ReviewPage
