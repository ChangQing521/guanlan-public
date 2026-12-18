import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { Command, Info } from 'lucide-react'
import {
  api, type BackupItem, type BinanceSymbol, type Instrument, type MarketGap, type MarketJob,
  type MarketRange, type Report, type ReportSummary, type Session, type SessionSummary, type SystemHealth,
} from './api'
import { localTimeZone } from './lib/format'
import { mergeSessionUpdate } from './lib/session'
import Sidebar from './components/Sidebar'
import { ToastStack } from './components/ui'
import LobbyPage from './pages/LobbyPage'
import WorkbenchPage from './pages/WorkbenchPage'
import CalendarPage from './pages/CalendarPage'
import ReviewPage from './pages/ReviewPage'
import MarketPage from './pages/MarketPage'
import SettingsPage from './pages/SettingsPage'
import type { OrderDraft, Page, Settings, Toast, ToastKind } from './types/ui'

function App() {
  const [page, setPage] = useState<Page>('lobby')
  const [toasts, setToasts] = useState<Toast[]>([])
  const [instruments, setInstruments] = useState<Instrument[]>([])
  const [sessions, setSessions] = useState<SessionSummary[]>([])
  const [reports, setReports] = useState<ReportSummary[]>([])
  const [summary, setSummary] = useState({ training_count: 0, completed_count: 0, win_rate: 0, average_return: 0, historical_total_profit: 0 })
  const [ranges, setRanges] = useState<MarketRange[]>([])
  const [health, setHealth] = useState<SystemHealth | null>(null)
  const [backups, setBackups] = useState<BackupItem[]>([])
  const [settings, setSettings] = useState<Settings>({ timezone: localTimeZone, theme: 'dark', default_equity: '1000', proxy_port: 7897 })
  const [trainingMode, setTrainingMode] = useState<'specified' | 'random'>('specified')
  const [trainingSymbol, setTrainingSymbol] = useState('BTCUSDT')
  const [binanceSymbols, setBinanceSymbols] = useState<BinanceSymbol[]>([])
  const [session, setSession] = useState<Session | null>(null)
  const [selectedSessionId, setSelectedSessionId] = useState<string | null>(null)
  const [selectedReport, setSelectedReport] = useState<Report | null>(null)
  const [reviewDateFilter, setReviewDateFilter] = useState<string | null>(null)
  const [reviewTab, setReviewTab] = useState('报告概览')
  const [orderSide, setOrderSide] = useState<'long' | 'short'>('long')
  const [isPaused, setIsPaused] = useState(false)
  const [candleCursor, setCandleCursor] = useState(0)
  const [orderStatus, setOrderStatus] = useState<'idle' | 'success'>('idle')
  const [orderSubmitting, setOrderSubmitting] = useState(false)
  const [completing, setCompleting] = useState(false)
  const [marketSync, setMarketSync] = useState<'idle' | 'syncing' | 'success'>('idle')
  const [marketJobId, setMarketJobId] = useState<string | null>(null)
  const [marketJob, setMarketJob] = useState<MarketJob | null>(null)
  const [gapReports, setGapReports] = useState<MarketGap[]>([])
  const [gapChecking, setGapChecking] = useState(false)
  const [notes, setNotes] = useState('')
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState('')
  const [sidebarCollapsed, setSidebarCollapsed] = useState(() => localStorage.getItem('kline_sidebar_collapsed') === '1')
  const [focusMode, setFocusMode] = useState(false)
  const [cmdOpen, setCmdOpen] = useState(false)
  const [cmdQuery, setCmdQuery] = useState('')
  const [cmdSelectedIndex, setCmdSelectedIndex] = useState(0)
  const [resumeDismissed, setResumeDismissed] = useState(false)
  const previousPageRef = useRef<Page>('lobby')
  const finalizedNavigationRef = useRef<string | null>(null)
  const advancePendingRef = useRef(false)
  const orderPendingRef = useRef(false)
  const closePendingRef = useRef(false)
  const completePendingRef = useRef(false)
  const orderIdempotencyRef = useRef<{ intent: string; key: string } | null>(null)
  const closeIdempotencyRef = useRef<{ intent: string; key: string } | null>(null)
  const checkpointTimerRef = useRef<number | null>(null)
  const sessionRef = useRef<Session | null>(null)
  const candleCursorRef = useRef(0)
  const selectedSessionIdRef = useRef<string | null>(null)
  const cmdPreviousFocusRef = useRef<HTMLElement | null>(null)
  sessionRef.current = session
  candleCursorRef.current = candleCursor
  selectedSessionIdRef.current = selectedSessionId
  const pageRef = useRef<Page>(page)
  pageRef.current = page

  const notify = useCallback((message: string, kind: ToastKind = 'info') => {
    const id = Date.now() + Math.random()
    setToasts(current => [...current, { id, message, kind }])
    window.setTimeout(() => setToasts(current => current.filter(toast => toast.id !== id)), 3400)
  }, [])

  const resetWorkbench = () => {
    setSession(null)
    setIsPaused(false)
    setCandleCursor(0)
    setOrderStatus('idle')
    setOrderSide('long')
  }

  const refreshArchive = useCallback(async () => {
    try {
      const [nextSessions, nextReports, nextSummary] = await Promise.all([api.sessions(), api.reports(), api.summary()])
      setSessions(nextSessions); setReports(nextReports); setSummary(nextSummary)
      const selectedId = selectedSessionIdRef.current
      if (selectedId && !nextSessions.some(item => item.id === selectedId)) setSelectedSessionId(nextSessions[0]?.id || null)
    } catch (refreshError) {
      notify(refreshError instanceof Error ? refreshError.message : '刷新训练记录失败', 'warning')
    }
  }, [notify])

  useEffect(() => {
    let active = true
    const load = async () => {
      try {
        const [nextInstruments, nextSessions, nextReports, nextSummary, nextRanges, nextHealth, nextSettings, activeMarketJob] = await Promise.all([api.instruments(), api.sessions(), api.reports(), api.summary(), api.ranges(), api.health(), api.settings(), api.activeMarketJob()])
        if (!active) return
        const localSettings: Settings = { ...nextSettings, timezone: localTimeZone, theme: 'dark', proxy_port: Number(nextSettings.proxy_port || 7897) }
        setInstruments(nextInstruments); setSessions(nextSessions); setReports(nextReports); setSummary(nextSummary); setRanges(nextRanges); setHealth(nextHealth); setSettings({ ...localSettings, proxy_port: Number(localSettings.proxy_port || 7897) }); setSelectedSessionId(nextSessions[0]?.id || null)
        void api.backups().then(setBackups).catch(() => undefined)
        setTrainingSymbol(nextInstruments.find(item => item.market_type === 'crypto-perp')?.symbol || 'BTCUSDT')
        void api.binanceSymbols().then(setBinanceSymbols).catch(() => undefined)
        if (activeMarketJob) { setMarketJob(activeMarketJob); setMarketJobId(activeMarketJob.job_id); setMarketSync('syncing') }
        // timezone is kept local-only; do not PUT settings just to sync timezone on load
      } catch (loadError) { if (active) setError(loadError instanceof Error ? loadError.message : '无法连接到训练 API') }
      finally { if (active) setLoading(false) }
    }
    void load()
    return () => { active = false }
  }, [])

  useEffect(() => { document.documentElement.dataset.theme = 'dark' }, [])

  useEffect(() => {
    localStorage.setItem('kline_sidebar_collapsed', sidebarCollapsed ? '1' : '0')
  }, [sidebarCollapsed])

  // Global shortcuts: Ctrl/Cmd+K palette, Ctrl+Shift+F focus mode, Esc close palette
  useEffect(() => {
    const onKeyDown = (event: KeyboardEvent) => {
      const mod = event.metaKey || event.ctrlKey
      if (mod && event.key.toLowerCase() === 'k') {
        event.preventDefault()
        setCmdOpen((value) => {
          if (!value) cmdPreviousFocusRef.current = document.activeElement as HTMLElement | null
          return !value
        })
        setCmdQuery('')
        setCmdSelectedIndex(0)
        return
      }
      if (mod && event.shiftKey && event.key.toLowerCase() === 'f') {
        event.preventDefault()
        setFocusMode((value) => !value)
        return
      }
      if (event.key === 'Escape') {
        setCmdOpen(false)
      }
    }
    window.addEventListener('keydown', onKeyDown)
    return () => window.removeEventListener('keydown', onKeyDown)
  }, [])

  useEffect(() => {
    if (cmdOpen) return
    cmdPreviousFocusRef.current?.focus()
    cmdPreviousFocusRef.current = null
  }, [cmdOpen])

  const resumeSession = useMemo(() => {
    if (resumeDismissed) return null
    return sessions.find((item) => item.status === 'running' || item.status === 'paused') || null
  }, [sessions, resumeDismissed])

  const selectedSession = sessions.find(item => item.id === selectedSessionId) || null
  const reportMap = useMemo(() => new Map(reports.map(item => [item.session_id, item])), [reports])

  useEffect(() => {
    if (page !== 'review' || !selectedSession || selectedSession.status !== 'completed') { setSelectedReport(null); return }
    if (selectedReport?.session_id !== selectedSession.id) setSelectedReport(null)
    let active = true
    void api.report(selectedSession.id).then(value => { if (active) setSelectedReport(value) }).catch(loadError => { if (active) notify(loadError instanceof Error ? loadError.message : '读取复盘报告失败', 'warning') })
    return () => { active = false }
  }, [page, selectedSession?.id, selectedSession?.status])

  useEffect(() => {
    if (selectedSession?.status !== 'completed') setSelectedReport(null)
  }, [selectedSession?.id, selectedSession?.status])

  useEffect(() => {
    if (page !== 'review' || !selectedSession) return
    let active = true
    void api.notes(selectedSession.id).then(items => { if (active) setNotes(items.at(-1)?.plan || '') }).catch(() => { if (active) setNotes('') })
    return () => { active = false }
  }, [page, selectedSession?.id])

  useEffect(() => {
    if (!marketJobId) return
    let stopped = false
    let failures = 0
    let delay = 1000
    let timer = 0
    const poll = async () => {
      if (stopped) return
      try {
        const job = await api.marketJob(marketJobId)
        if (stopped) return
        failures = 0
        delay = 1000
        setMarketJob(job)
      } catch (loadError) {
        if (stopped) return
        failures += 1
        delay = Math.min(8000, delay * 2)
        if (failures >= 5) {
          stopped = true
          notify(loadError instanceof Error ? loadError.message : '读取同步进度失败', 'warning')
          return
        }
      }
      if (!stopped) timer = window.setTimeout(() => { void poll() }, delay)
    }
    timer = window.setTimeout(() => { void poll() }, delay)
    return () => { stopped = true; window.clearTimeout(timer) }
  }, [marketJobId, notify])

  useEffect(() => {
    if (!marketJob) return
    if (marketJob.status === 'completed') { setMarketSync('success'); setMarketJobId(null); notify(marketJob.message || '行情数据同步完成', 'success'); void Promise.all([api.ranges().then(setRanges), api.health().then(setHealth), api.instruments().then(setInstruments)]) }
    if (marketJob.status === 'failed') { setMarketSync('idle'); setMarketJobId(null); notify(marketJob.message || '行情同步失败', 'warning') }
    if (marketJob.status === 'cancelled') { setMarketSync('idle'); setMarketJobId(null); notify(marketJob.message || '行情同步已停止', 'info'); void Promise.all([api.ranges().then(setRanges), api.health().then(setHealth), api.instruments().then(setInstruments)]) }
  }, [marketJob])

  const startTraining = async (randomSymbol = trainingMode === 'random', symbol = trainingSymbol) => {
    try {
      const next = await api.createSession({ symbol, random_symbol: randomSymbol, timeframe: '4h', mode: 'free', initial_equity: settings.default_equity, leverage: 10, hide_symbol: false, hide_date: false })
      setSession(next); setSelectedSessionId(next.id); setCandleCursor(next.candles.length); setIsPaused(false); setOrderStatus('idle'); setPage('workbench'); notify('训练已创建，行情来自后端数据仓库', 'success'); void refreshArchive()
    } catch (startError) { notify(startError instanceof Error ? startError.message : '创建训练失败', 'warning') }
  }

  const applySessionUpdate = useCallback((next: Session) => {
    setSession(current => {
      const merged = current ? mergeSessionUpdate(current, next) : next
      setCandleCursor(cursor => {
        const prevLen = current?.candles.length ?? 0
        const wasAtLatest = !current || cursor >= prevLen
        return wasAtLatest ? merged.candles.length : Math.min(cursor, merged.candles.length)
      })
      return merged
    })
    setIsPaused(next.status === 'paused')
  }, [])

  const advanceCandle = useCallback(async () => {
    const currentSession = sessionRef.current
    if (!currentSession) return
    const cursor = candleCursorRef.current
    if (cursor < currentSession.candles.length) { setCandleCursor(value => Math.min(currentSession.candles.length, value + 1)); return }
    if (advancePendingRef.current) return
    advancePendingRef.current = true
    try {
      const next = await api.advance(currentSession.id, currentSession.cursor)
      applySessionUpdate(next)
      if (next.status === 'completed') { notify('行情已无更多数据，本局已自动结束', 'success'); void refreshArchive() }
    }
    catch (advanceError) { notify(advanceError instanceof Error ? advanceError.message : '推进 K 线失败', 'warning') }
    finally { advancePendingRef.current = false }
  }, [applySessionUpdate, notify, refreshArchive])

  const togglePause = async () => {
    if (!session) return
    try { const next = await api.pause(session.id); applySessionUpdate(next); notify(next.status === 'paused' ? '训练已暂停' : '训练已继续', 'info'); void refreshArchive() }
    catch (pauseError) { notify(pauseError instanceof Error ? pauseError.message : '更新训练状态失败', 'warning') }
  }

  const switchTimeframe = async (timeframe: string) => {
    if (!session || timeframe === session.timeframe) return
    try { const next = await api.timeframe(session.id, timeframe); setSession(next); setCandleCursor(next.candles.length); notify(`已切换到 ${timeframe} 周期`, 'success') }
    catch (switchError) { notify(switchError instanceof Error ? switchError.message : '切换周期失败', 'warning') }
  }

  const submitOrder = async (draft: OrderDraft) => {
    if (!session) return
    if (orderPendingRef.current) return
    if (!draft.note.trim()) { notify('请先填写交易计划，再确认下单', 'warning'); return }
    const plan = draft.note.trim()
    const intent = [session.id, draft.side, draft.quantity, draft.leverage, draft.stopLoss, draft.takeProfit, draft.riskPercent, plan].join('|')
    if (!orderIdempotencyRef.current || orderIdempotencyRef.current.intent !== intent) {
      orderIdempotencyRef.current = { intent, key: crypto.randomUUID() }
    }
    const idempotencyKey = orderIdempotencyRef.current.key
    orderPendingRef.current = true
    setOrderSubmitting(true)
    try {
      const next = await api.order(session.id, {
        side: draft.side,
        quantity: draft.quantity,
        leverage: draft.leverage,
        stop_loss: draft.stopLoss,
        take_profit: draft.takeProfit,
        risk_percent: draft.riskPercent,
        plan,
        idempotency_key: idempotencyKey,
        expected_cursor: session.cursor,
      })
      orderIdempotencyRef.current = { intent, key: crypto.randomUUID() }
      applySessionUpdate(next); setOrderStatus('success'); window.setTimeout(() => setOrderStatus('idle'), 1200); notify(draft.side === 'long' ? '做多订单已提交' : '做空订单已提交', 'success')
      // plan already stored via OrderCreate; skip redundant note call
      void refreshArchive()
    } catch (orderError) { notify(orderError instanceof Error ? orderError.message : '下单失败', 'warning') }
    finally { orderPendingRef.current = false; setOrderSubmitting(false) }
  }

  const closePosition = async () => {
    if (!session?.position?.quantity || closePendingRef.current) return
    const intent = [session.id, session.cursor, session.position.side, session.position.quantity].join('|')
    if (!closeIdempotencyRef.current || closeIdempotencyRef.current.intent !== intent) {
      closeIdempotencyRef.current = { intent, key: crypto.randomUUID() }
    }
    closePendingRef.current = true
    try {
      applySessionUpdate(await api.closePosition(session.id, session.cursor, closeIdempotencyRef.current.key))
      closeIdempotencyRef.current = null
      setOrderStatus('idle')
      notify('当前仓位已平仓', 'success')
    }
    catch (closeError) { notify(closeError instanceof Error ? closeError.message : '平仓失败', 'warning') }
    finally { closePendingRef.current = false }
  }

  const completeTraining = async () => {
    if (!session) return
    if (completePendingRef.current) return
    completePendingRef.current = true
    setCompleting(true)
    const sessionId = session.id
    finalizedNavigationRef.current = sessionId
    try {
      const result = await api.complete(sessionId)
      resetWorkbench()
      setSelectedReport(result.report)
      setSelectedSessionId(sessionId)
      setReviewTab('报告概览')
      await refreshArchive()
      setPage('review')
      notify('训练已完成，复盘报告已生成', 'success')
    }
    catch (completeError) {
      finalizedNavigationRef.current = null
      // Explicit leave already intended to finish the session — best-effort retry.
      if (pageRef.current !== 'workbench') {
        void api.completeKeepalive(sessionId).catch(() => {})
      }
      const message = completeError instanceof Error ? completeError.message : '结束训练失败'
      notify(message, 'warning')
    }
    finally {
      completePendingRef.current = false
      setCompleting(false)
    }
  }

  const clearTrainingArchive = async () => {
    if (!sessions.length) { notify('当前没有训练记录', 'info'); return }
    if (!window.confirm('确定删除全部训练记录吗？行情数据不会受到影响。')) return
    try {
      const result = await api.deleteAllSessions()
      setSession(null); setSelectedSessionId(null); setSelectedReport(null); setNotes(''); setPage('review')
      await refreshArchive()
      notify(`已删除 ${result.sessions} 条训练记录`, 'success')
    } catch (deleteError) { notify(deleteError instanceof Error ? deleteError.message : '删除训练记录失败', 'warning') }
  }

  const saveNote = async (value: string) => {
    if (!selectedSession) return
    try { await api.note(selectedSession.id, value); setNotes(value); notify('交易笔记已保存到后端', 'success') }
    catch (noteError) { notify(noteError instanceof Error ? noteError.message : '保存笔记失败', 'warning') }
  }

  const createLocalBackup = async () => {
    try {
      const created = await api.createBackup()
      const nextBackups = await api.backups()
      setBackups(nextBackups)
      void api.health().then(setHealth).catch(() => undefined)
      notify(`本地备份已生成：${created.filename}`, 'success')
    } catch (backupError) { notify(backupError instanceof Error ? backupError.message : '创建备份失败', 'warning') }
  }

  const restoreLocalBackup = async (filename: string) => {
    if (!window.confirm(`恢复 ${filename} 会替换当前本地数据库，确定继续吗？`)) return
    try {
      await api.restoreBackup(filename)
      const [nextInstruments, nextRanges, nextHealth, nextBackups] = await Promise.all([api.instruments(), api.ranges(), api.health(), api.backups()])
      setInstruments(nextInstruments); setRanges(nextRanges); setHealth(nextHealth); setBackups(nextBackups)
      await refreshArchive()
      notify('本地备份已恢复，当前页面数据已刷新', 'success')
    } catch (restoreError) { notify(restoreError instanceof Error ? restoreError.message : '恢复备份失败', 'warning') }
  }

  const downloadLocalBackup = async (filename: string) => {
    try { await api.downloadBackup(filename) }
    catch (downloadError) { notify(downloadError instanceof Error ? downloadError.message : '下载备份失败', 'warning') }
  }

  const importGold = async (file: File) => {
    try {
      const result = await api.importGold(file)
      const [nextRanges, nextHealth, nextInstruments] = await Promise.all([api.ranges(), api.health(), api.instruments()])
      setRanges(nextRanges); setHealth(nextHealth); setInstruments(nextInstruments)
      notify(`黄金 CSV 导入完成：${result.imported.toLocaleString()} 根 K 线`, 'success')
    } catch (importError) { notify(importError instanceof Error ? importError.message : '黄金 CSV 导入失败', 'warning') }
  }

  const syncMarket = async (request: { symbol: string; timeframe: string; start_time?: string; end_time?: string; days?: number }) => {
    try { setMarketSync('syncing'); const job = await api.sync(request); setMarketJob(job); setMarketJobId(job.job_id); notify(`${request.symbol} ${request.timeframe} 行情同步任务已排队`, 'info') }
    catch (syncError) { setMarketSync('idle'); notify(syncError instanceof Error ? syncError.message : '行情同步失败', 'warning') }
  }

  const cancelMarketSync = async () => {
    if (!marketJob || !['queued', 'running'].includes(marketJob.status)) return
    try { setMarketJob(await api.cancelMarketJob(marketJob.job_id)); notify('已请求停止行情同步', 'info') }
    catch (cancelError) { notify(cancelError instanceof Error ? cancelError.message : '停止行情同步失败', 'warning') }
  }

  const checkMarketGaps = async () => {
    try { setGapChecking(true); const result = await api.marketGaps(); setGapReports(result.reports); const missing = result.reports.reduce((sum, item) => sum + item.missing_count, 0); notify(missing ? `缺口检查完成：共发现 ${missing.toLocaleString()} 根缺口` : '缺口检查完成：未发现时间缺口', missing ? 'warning' : 'success') }
    catch (gapError) { notify(gapError instanceof Error ? gapError.message : '行情缺口检查失败', 'warning') }
    finally { setGapChecking(false) }
  }

  const repairMarketGap = async (report: MarketGap, gap: MarketGap['gaps'][number]) => {
    try {
      setMarketSync('syncing')
      const job = await api.repairGap({ symbol: report.symbol, timeframe: report.timeframe, start_time: gap.start, end_time: gap.end })
      setMarketJob(job); setMarketJobId(job.job_id); notify(`${report.symbol} 缺口补齐任务已排队`, 'info')
    } catch (repairError) { notify(repairError instanceof Error ? repairError.message : '缺口补齐失败', 'warning') }
  }

  const validateMarket = async (symbol?: string) => {
    try { const result = await api.validate(symbol); notify(result.status === 'ok' ? `数据检查通过：已检查 ${result.checked.toLocaleString()} 根 K 线` : `数据检查发现 ${result.total_issues} 个问题`, result.status === 'ok' ? 'success' : 'warning') }
    catch (validationError) { notify(validationError instanceof Error ? validationError.message : '数据检查失败', 'warning') }
  }

  const updateSettings = async (next: Settings) => {
    try { const saved = await api.updateSettings({ ...next, theme: 'dark' }); setSettings({ ...saved, theme: 'dark' }); notify('设置已保存到后端', 'success') }
    catch (settingsError) { notify(settingsError instanceof Error ? settingsError.message : '设置保存失败', 'warning') }
  }

  const saveCheckpoint = async (id: string, payload: { note: string; indicators: Record<string, unknown>[]; drawings: Record<string, unknown>[]; tool: string }) => {
    // Debounce drawing/marker churn — last write wins within the window.
    if (checkpointTimerRef.current) window.clearTimeout(checkpointTimerRef.current)
    checkpointTimerRef.current = window.setTimeout(() => {
      void api.checkpoint(id, payload).then(() => {
        setSession(current => current && current.id === id ? { ...current, checkpoint: payload } : current)
      }).catch((checkpointError) => {
        notify(checkpointError instanceof Error ? checkpointError.message : '保存图表状态失败', 'warning')
      })
    }, 500)
  }

  const openTrainingDay = (items: SessionSummary[], dateKey: string) => {
    const item = items[0]
    if (!item) return
    setSelectedSessionId(item.id)
    setReviewDateFilter(dateKey)
    setReviewTab('报告概览')
    setPage('review')
  }

  const openTrainingRecord = (sessionId: string) => {
    setSelectedSessionId(sessionId)
    setReviewDateFilter(null)
    setReviewTab('报告概览')
    setPage('review')
  }

  const openTrainingSession = useCallback(async (sessionId: string) => {
    try {
      const next = await api.getSession(sessionId)
      setSession(next)
      setSelectedSessionId(next.id)
      setCandleCursor(next.candles.length)
      setIsPaused(next.status === 'paused')
      setOrderStatus('idle')
      setPage('workbench')
      notify('已打开训练工作台', 'success')
    } catch (openError) {
      notify(openError instanceof Error ? openError.message : '打开训练失败', 'warning')
    }
  }, [notify])

  // Refresh/crash must NOT complete the training. Keep the session running so
  // the user can reopen it from the lobby; only explicit leave/complete ends it.
  useEffect(() => {
    if (!session || !['running', 'paused'].includes(session.status)) return
    const persistOnExit = () => {
      try {
        api.abandonOnExit(session.id)
      } catch {
        // best-effort; session stays resumable either way
      }
    }
    window.addEventListener('pagehide', persistOnExit)
    return () => {
      window.removeEventListener('pagehide', persistOnExit)
    }
  }, [session?.id, session?.status])

  useEffect(() => {
    const previousPage = previousPageRef.current
    previousPageRef.current = page
    if (previousPage !== 'workbench' || page === 'workbench' || !session || !['running', 'paused'].includes(session.status)) return
    if (finalizedNavigationRef.current === session.id || completePendingRef.current) return
    finalizedNavigationRef.current = session.id
    const sessionId = session.id
    void api.complete(sessionId).then(result => {
      resetWorkbench()
      setSelectedReport(result.report)
      setSelectedSessionId(sessionId)
      void refreshArchive()
      notify('已离开训练工作台，本局已自动结束', 'success')
    }).catch(completeError => {
      finalizedNavigationRef.current = null
      notify(completeError instanceof Error ? completeError.message : '离开工作台时结束训练失败', 'warning')
    })
  }, [page])

  const healthOk = !error && health?.status !== 'warning'
  const healthLabel = error ? 'API 断开' : health?.status === 'warning' ? '数据告警' : '本地服务正常'

  const commandItems = useMemo(() => {
    const pages: { id: string; label: string; hint: string; run: () => void }[] = [
      { id: 'p-lobby', label: '前往训练大厅', hint: '页面', run: () => setPage('lobby') },
      { id: 'p-workbench', label: '前往训练工作台', hint: '页面', run: () => setPage('workbench') },
      { id: 'p-calendar', label: '前往训练日历', hint: '页面', run: () => setPage('calendar') },
      { id: 'p-review', label: '前往训练数据中心', hint: '页面', run: () => setPage('review') },
      { id: 'p-market', label: '前往行情数据管理', hint: '页面', run: () => setPage('market') },
      { id: 'p-settings', label: '前往设置中心', hint: '页面', run: () => setPage('settings') },
      { id: 'a-start', label: '开始新训练', hint: '动作', run: () => { setPage('lobby'); void startTraining() } },
      { id: 'a-focus', label: '切换专注模式', hint: '视图', run: () => setFocusMode(v => !v) },
      { id: 'a-side', label: '折叠/展开侧栏', hint: '视图', run: () => setSidebarCollapsed(v => !v) },
    ]
    if (resumeSession) {
      pages.unshift({ id: 'a-resume', label: `继续训练 ${resumeSession.symbol}`, hint: '训练', run: () => void openTrainingSession(resumeSession.id) })
    }
    const q = cmdQuery.trim().toLowerCase()
    return q ? pages.filter(item => item.label.toLowerCase().includes(q) || item.hint.includes(q)) : pages
  }, [cmdQuery, resumeSession, startTraining])

  return (
    <div className={`prototype-app ${sidebarCollapsed ? 'sidebar-collapsed' : ''} ${focusMode ? 'focus-mode' : ''}`}>
      <Sidebar
        page={page}
        setPage={setPage}
        collapsed={sidebarCollapsed}
        onToggle={() => setSidebarCollapsed(v => !v)}
        healthOk={healthOk}
        healthLabel={healthLabel}
        activeTraining={Boolean(session && ['running', 'paused'].includes(session.status))}
      />
      <main className="app-main">
        {loading && <div className="api-banner">正在连接训练 API…</div>}
        {error && <div className="api-banner error">API 连接失败：{error}</div>}
        {page === 'lobby' && (
          <LobbyPage
            sessions={sessions}
            reports={reports}
            summary={summary}
            setPage={setPage}
            startTraining={() => void startTraining()}
            trainingMode={trainingMode}
            setTrainingMode={setTrainingMode}
            trainingSymbol={trainingSymbol}
            setTrainingSymbol={setTrainingSymbol}
            instruments={instruments}
            onOpenSession={openTrainingRecord}
            onResumeSession={(id) => void openTrainingSession(id)}
            resumeSession={resumeSession}
            onDismissResume={() => setResumeDismissed(true)}
          />
        )}
        {page === 'workbench' && (session ? (
          <WorkbenchPage
            session={session}
            theme={settings.theme}
            orderSide={orderSide}
            setOrderSide={setOrderSide}
            isPaused={isPaused}
            togglePause={togglePause}
            candleCursor={candleCursor}
            setCandleCursor={setCandleCursor}
            orderStatus={orderStatus}
            orderSubmitting={orderSubmitting}
            completing={completing}
            submitOrder={submitOrder}
            advanceCandle={advanceCandle}
            switchTimeframe={switchTimeframe}
            closePosition={closePosition}
            completeTraining={completeTraining}
            saveCheckpoint={saveCheckpoint}
            onNotify={notify}
          />
        ) : (
          <div className="page"><div className="data-note"><Info size={17} />还没有打开训练，请从训练大厅开始。</div></div>
        ))}
        {page === 'calendar' && <CalendarPage sessions={sessions} reports={reports} onOpenDay={openTrainingDay} />}
        {page === 'review' && (
          <ReviewPage
            sessions={sessions}
            reports={reports}
            selectedSession={selectedSession}
            setSelectedSessionId={setSelectedSessionId}
            selectedReport={selectedReport}
            reviewTab={reviewTab}
            setReviewTab={setReviewTab}
            notes={notes}
            setNotes={setNotes}
            onSaveNote={saveNote}
            onNotify={notify}
            startTraining={() => void startTraining(false, trainingSymbol)}
            clearTrainingArchive={clearTrainingArchive}
            dateFilter={reviewDateFilter}
            clearDateFilter={() => setReviewDateFilter(null)}
          />
        )}
        {page === 'market' && (
          <MarketPage
            instruments={instruments}
            ranges={ranges}
            health={health}
            backups={backups}
            marketSync={marketSync}
            marketJob={marketJob}
            gapReports={gapReports}
            gapChecking={gapChecking}
            binanceSymbols={binanceSymbols}
            syncMarket={request => void syncMarket(request)}
            cancelSync={() => void cancelMarketSync()}
            checkGaps={() => void checkMarketGaps()}
            repairGap={(report, gap) => void repairMarketGap(report, gap)}
            validateMarket={symbol => void validateMarket(symbol)}
            createBackup={() => void createLocalBackup()}
            restoreBackup={filename => void restoreLocalBackup(filename)}
            downloadBackup={filename => void downloadLocalBackup(filename)}
            importGold={file => void importGold(file)}
          />
        )}
        {page === 'settings' && <SettingsPage settings={settings} updateSettings={updateSettings} clearTrainingArchive={() => void clearTrainingArchive()} />}
      </main>
      <footer className="status-bar">
        <span>
          <kbd>Ctrl</kbd>+<kbd>K</kbd> 命令面板
          <span style={{ margin: '0 10px', opacity: 0.4 }}>|</span>
          <kbd>Ctrl</kbd>+<kbd>Shift</kbd>+<kbd>F</kbd> 专注模式
          <span style={{ margin: '0 10px', opacity: 0.4 }}>|</span>
          <kbd>Space</kbd> 播放/暂停（工作台）
        </span>
        <span>{healthLabel}</span>
      </footer>
      {cmdOpen && (
        <div className="cmdk-backdrop" onClick={() => setCmdOpen(false)}>
          <div
            className="cmdk"
            onClick={e => e.stopPropagation()}
            onKeyDown={event => {
              if (event.key !== 'Tab') return
              const focusable = Array.from(event.currentTarget.querySelectorAll<HTMLElement>('input, button:not(:disabled)'))
              const first = focusable[0]
              const last = focusable.at(-1)
              if (event.shiftKey && document.activeElement === first) { event.preventDefault(); last?.focus() }
              else if (!event.shiftKey && document.activeElement === last) { event.preventDefault(); first?.focus() }
            }}
            role="dialog"
            aria-modal="true"
            aria-label="命令面板"
          >
            <input
              autoFocus
              aria-label="搜索命令"
              aria-controls="command-results"
              aria-activedescendant={commandItems[cmdSelectedIndex] ? `command-${commandItems[cmdSelectedIndex].id}` : undefined}
              value={cmdQuery}
              onChange={e => { setCmdQuery(e.target.value); setCmdSelectedIndex(0) }}
              placeholder="输入命令或页面名称…"
              onKeyDown={e => {
                if (e.key === 'ArrowDown' && commandItems.length) { e.preventDefault(); setCmdSelectedIndex(index => (index + 1) % commandItems.length) }
                if (e.key === 'ArrowUp' && commandItems.length) { e.preventDefault(); setCmdSelectedIndex(index => (index - 1 + commandItems.length) % commandItems.length) }
                if (e.key === 'Enter' && commandItems[cmdSelectedIndex]) {
                  commandItems[cmdSelectedIndex].run()
                  setCmdOpen(false)
                }
              }}
            />
            <div className="cmdk-list" id="command-results" role="listbox">
              {commandItems.length ? commandItems.map((item, index) => (
                <button id={`command-${item.id}`} key={item.id} type="button" role="option" aria-selected={index === cmdSelectedIndex} className={`cmdk-item ${index === cmdSelectedIndex ? 'active' : ''}`} onMouseEnter={() => setCmdSelectedIndex(index)} onClick={() => { item.run(); setCmdOpen(false) }}>
                  <span>{item.label}</span>
                  <small>{item.hint}</small>
                </button>
              )) : <div className="cmdk-empty">没有匹配的命令</div>}
            </div>
          </div>
        </div>
      )}
      <ToastStack toasts={toasts} />
    </div>
  )
}

export default App
