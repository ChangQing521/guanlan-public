import { useEffect, useMemo, useRef, useState } from 'react'
import type { PointerEvent as ReactPointerEvent } from 'react'
import {
  Check, ChevronDown, ChevronLeft, ChevronRight, CircleX, Crosshair, Info, Lock, Magnet, Pause, Play,
  Ruler, SkipForward, Square, Target, TrendingDown, TrendingUp, Trash2, Unlock,
} from 'lucide-react'
import type { Session } from '../api'
import type { DrawingTool } from '../drawing-tools'
import { TIMEFRAMES, TRADE_PANEL_MAX_WIDTH, TRADE_PANEL_MIN_WIDTH, clampTradePanelWidth, getDefaultTradePanelWidth } from '../config/nav'
import { drawingTypeLabel, formatPct, formatPrice } from '../lib/format'
import { ContextStat, DataSummary, ToolButton, TradeStep } from '../components/ui'
import type { ChartPositionPlan, OrderDraft, Settings, ToastKind } from '../types/ui'
import Chart from '../features/chart/Chart'

function isDrawingToolLocal(value: string | undefined): value is DrawingTool {
  return value === 'crosshair' || value === 'horizontal-line' || value === 'trend-line' || value === 'parallel-channel' || value === 'rectangle' || value === 'long-position' || value === 'short-position'
}

function WorkbenchPage({ session, theme, orderSide, setOrderSide, isPaused, togglePause, candleCursor, setCandleCursor, orderStatus, orderSubmitting, completing, submitOrder, advanceCandle, switchTimeframe, closePosition, completeTraining, saveCheckpoint, onNotify }: { session: Session; theme: Settings['theme']; orderSide: 'long' | 'short'; setOrderSide: (side: 'long' | 'short') => void; isPaused: boolean; togglePause: () => void; candleCursor: number; setCandleCursor: (cursor: number) => void; orderStatus: 'idle' | 'success'; orderSubmitting: boolean; completing: boolean; submitOrder: (draft: OrderDraft) => void; advanceCandle: () => void; switchTimeframe: (timeframe: string) => void; closePosition: () => void; completeTraining: () => void; saveCheckpoint: (id: string, payload: { note: string; indicators: Record<string, unknown>[]; drawings: Record<string, unknown>[]; tool: string }) => void; onNotify: (message: string, kind?: ToastKind) => void }) {
  const current = session.candles[Math.max(0, Math.min(candleCursor, session.candles.length) - 1)] || session.candles[session.candles.length - 1]
  const symbol = session.actual_symbol || session.symbol
  const initialTool = isDrawingToolLocal(session.checkpoint?.tool) ? session.checkpoint.tool : 'crosshair'
  const [drawingTool, setDrawingTool] = useState<DrawingTool>(initialTool)
  const [drawings, setDrawings] = useState<Record<string, unknown>[]>(session.checkpoint?.drawings || [])
  const drawingsRef = useRef(drawings)
  drawingsRef.current = drawings
  const [clearNonce, setClearNonce] = useState(0)
  const [magnetMode, setMagnetMode] = useState(false)
  const [speed, setSpeed] = useState<'1s' | '3s' | '5s' | '10s'>('3s')
  const [chartPlan, setChartPlan] = useState<ChartPositionPlan | null>(null)
  const [tradePanelWidth, setTradePanelWidth] = useState(getDefaultTradePanelWidth)
  const tradePanelResizeRef = useRef<{ startX: number; startWidth: number } | null>(null)

  // Space = toggle autoplay when not typing
  useEffect(() => {
    const onKeyDown = (event: KeyboardEvent) => {
      const target = event.target as HTMLElement | null
      if (target && (target.isContentEditable || ['INPUT', 'TEXTAREA', 'SELECT', 'BUTTON', 'A'].includes(target.tagName))) return
      if (event.code === 'Space') {
        event.preventDefault()
        void togglePause()
      }
    }
    window.addEventListener('keydown', onKeyDown)
    return () => window.removeEventListener('keydown', onKeyDown)
  }, [togglePause])

  useEffect(() => {
    const handlePointerMove = (event: PointerEvent) => {
      const resize = tradePanelResizeRef.current
      if (!resize) return
      setTradePanelWidth(clampTradePanelWidth(resize.startWidth - (event.clientX - resize.startX)))
    }
    const stopResize = () => {
      tradePanelResizeRef.current = null
      document.body.style.cursor = ''
      document.body.style.userSelect = ''
    }
    window.addEventListener('pointermove', handlePointerMove)
    window.addEventListener('pointerup', stopResize)
    return () => {
      window.removeEventListener('pointermove', handlePointerMove)
      window.removeEventListener('pointerup', stopResize)
    }
  }, [])

  const startTradePanelResize = (event: ReactPointerEvent<HTMLDivElement>) => {
    event.preventDefault()
    tradePanelResizeRef.current = { startX: event.clientX, startWidth: tradePanelWidth }
    document.body.style.cursor = 'col-resize'
    document.body.style.userSelect = 'none'
  }
  const nudgeTradePanelWidth = (delta: number) => setTradePanelWidth(current => clampTradePanelWidth(current + delta))
  const resetTradePanelWidth = () => setTradePanelWidth(getDefaultTradePanelWidth())

  useEffect(() => {
    if (isPaused || session.status !== 'running') return
    const atLatest = candleCursor >= session.candles.length
    if (!atLatest) return
    const delay = speed === '1s' ? 1000 : speed === '5s' ? 5000 : speed === '10s' ? 10000 : 3000
    const timer = window.setInterval(() => { void advanceCandle() }, delay)
    return () => window.clearInterval(timer)
  }, [advanceCandle, isPaused, session.id, session.status, session.candles.length, speed, candleCursor])

  useEffect(() => {
    setDrawingTool(isDrawingToolLocal(session.checkpoint?.tool) ? session.checkpoint.tool : 'crosshair')
    setDrawings(session.checkpoint?.drawings || [])
    setChartPlan(null)
  }, [session.id])

  useEffect(() => {
    if (orderStatus === 'success') setChartPlan(null)
  }, [orderStatus])

  const saveDrawingState = (nextTool: DrawingTool, nextDrawings: Record<string, unknown>[]) => {
    setDrawingTool(nextTool)
    setDrawings(nextDrawings)
    saveCheckpoint(session.id, { note: '', indicators: [], drawings: nextDrawings, tool: nextTool })
  }

  const selectTool = (tool: DrawingTool) => {
    setDrawingTool(tool)
    saveCheckpoint(session.id, { note: '', indicators: [], drawings, tool })
    onNotify(tool === 'crosshair' ? '十字线工具已激活' : '已启用' + drawingTypeLabel(tool) + '，在图表上点击或拖拽完成绘制', 'info')
  }

  const clearDrawings = () => {
    saveDrawingState(drawingTool, [])
    setChartPlan(null)
    setClearNonce(value => value + 1)
    onNotify('本局绘图已清除', 'info')
  }

  const finishDrawing = () => {
    setDrawingTool('crosshair')
    saveCheckpoint(session.id, { note: '', indicators: [], drawings: drawingsRef.current, tool: 'crosshair' })
  }

  const onPositionPlan = (plan: ChartPositionPlan | null, announce = true) => {
    setChartPlan(plan)
    if (!plan) return
    setOrderSide(plan.side)
    if (announce) onNotify((plan.side === 'long' ? '多头' : '空头') + '计划已同步到下单面板：入场 ' + formatPrice(plan.entry, symbol) + '，止损 ' + formatPrice(plan.stop, symbol) + '，止盈 ' + formatPrice(plan.target, symbol), 'success')
  }

  const visibleCandles = useMemo(
    () => session.candles.slice(0, Math.max(1, Math.min(candleCursor, session.candles.length))),
    [session.candles, candleCursor],
  )
  const atLatestCandle = candleCursor >= session.candles.length
  const maxSteps = session.max_steps || 0
  const stepsUsed = Math.max(0, session.steps_used || 0)
  const progressPct = maxSteps > 0 ? Math.min(100, Math.round((stepsUsed / maxSteps) * 100)) : 0
  const equity = session.equity
  const pnl = session.realized_pnl
  const unrealized = session.position?.unrealized_pnl ?? 0
  const playing = !isPaused && session.status === 'running'

  return (
    <div className="workbench-page">
      <header className="workbench-context">
        <div className="workbench-context-spacer" />
        <div className="instrument-context">
          <span className={'coin coin-' + symbol.slice(0, 3).toLowerCase()}>{symbol === 'XAUUSD' ? 'Au' : symbol.slice(0, 1)}</span>
          <strong>{symbol} · {session.instrument.market_type === 'gold-cfd' ? 'CFD' : '永续'}</strong>
          <ChevronDown size={15} />
        </div>
        <strong className="live-price">{formatPrice(current?.close || session.last_price, symbol)}</strong>
        <span className="price-change">{current ? formatPct((current.close - current.open) / Math.max(0.0001, current.open) * 100) : '—'}</span>
        <div className="workbench-header-metrics">
          <div className="metric-chip"><small>权益</small><strong>{equity.toFixed(2)}</strong></div>
          <div className="metric-chip"><small>可用</small><strong>{session.cash.toFixed(2)}</strong></div>
          <div className="metric-chip"><small>持仓盈亏</small><strong className={unrealized >= 0 ? 'positive' : 'negative'}>{unrealized.toFixed(2)}</strong></div>
          <div className="metric-chip"><small>已实现</small><strong className={pnl >= 0 ? 'positive' : 'negative'}>{pnl.toFixed(2)}</strong></div>
          <div className="metric-chip"><small>步数</small><strong>{stepsUsed}{maxSteps ? ` / ${maxSteps}` : ''}</strong></div>
        </div>
        {playing && <span className="playing-badge"><Play size={12} fill="currentColor" /> 自动播放</span>}
        <button className="end-training" onClick={completeTraining} disabled={completing}>{completing ? '结束中…' : '结束训练'}</button>
      </header>

      <div className="timeline-bar">
        <div className="speed-segment" role="group" aria-label="播放速度">
          {(['1s', '3s', '5s', '10s'] as const).map(item => (
            <button key={item} type="button" className={speed === item ? 'active' : ''} onClick={() => setSpeed(item)}>{item}</button>
          ))}
        </div>
        <div className="timeline-track" title={`训练进度 ${progressPct}%`}>
          <i style={{ width: `${progressPct}%` }} />
        </div>
        <div style={{ display: 'flex', gap: 8, alignItems: 'center' }}>
          <span style={{ color: 'var(--muted)', fontSize: 12 }}>可见 {Math.min(candleCursor, session.candles.length)} 根</span>
          <button className="ghost-btn compact" type="button" onClick={togglePause}>
            {isPaused ? <><Play size={14} /> 播放</> : <><Pause size={14} /> 暂停</>}
          </button>
          <button className="ghost-btn compact" type="button" onClick={advanceCandle} disabled={completing}>
            <SkipForward size={14} /> 下一根
          </button>
        </div>
      </div>

      <div className="workbench-body" style={{ gridTemplateColumns: `minmax(0, 1fr) 10px ${tradePanelWidth}px` }}>
        <section className="chart-column">
          <div className="chart-toolbar-row">
            <div className="timeframe-tabs">
              {TIMEFRAMES.map(timeframe => (
                <button key={timeframe} className={timeframe === session.timeframe ? 'selected' : ''} onClick={() => switchTimeframe(timeframe)} disabled={session.orders.length > 0 || Boolean(session.position?.quantity)}>
                  {timeframe}
                </button>
              ))}
            </div>
          </div>
          <div className="chart-and-tools">
            <div className="drawing-toolbar" aria-label="绘图工具">
              <ToolButton icon={<Crosshair />} label="十字线" active={drawingTool === 'crosshair'} onClick={() => selectTool('crosshair')} />
              <ToolButton icon={<span className="horizontal-icon" />} label="水平线" active={drawingTool === 'horizontal-line'} onClick={() => selectTool('horizontal-line')} />
              <ToolButton icon={<TrendingUp size={16} />} label="趋势线" active={drawingTool === 'trend-line'} onClick={() => selectTool('trend-line')} />
              <ToolButton icon={<Ruler size={16} />} label="平行通道" active={drawingTool === 'parallel-channel'} onClick={() => selectTool('parallel-channel')} />
              <ToolButton icon={<Square size={16} />} label="矩形" active={drawingTool === 'rectangle'} onClick={() => selectTool('rectangle')} />
              <ToolButton icon={<TrendingUp size={16} />} label="多头计划" active={drawingTool === 'long-position'} onClick={() => selectTool('long-position')} />
              <ToolButton icon={<TrendingDown size={16} />} label="空头计划" active={drawingTool === 'short-position'} onClick={() => selectTool('short-position')} />
              <ToolButton icon={<Magnet size={16} />} label="磁吸" active={magnetMode} onClick={() => setMagnetMode(v => !v)} />
              <ToolButton icon={<Trash2 size={16} />} label="清除绘图" onClick={clearDrawings} />
            </div>
            <div className="chart-host-wrap">
              <Chart
                sessionId={session.id}
                clearNonce={clearNonce}
                candles={visibleCandles}
                symbol={symbol}
                theme={theme}
                entryPrice={session.position?.avg_price || null}
                entrySide={session.position?.side || null}
                indicators={[]}
                activeTool={drawingTool}
                magnetMode={magnetMode}
                accountSize={session.equity}
                quantity={Number(session.position?.quantity) || Number(session.instrument.min_quantity)}
                savedDrawings={drawings}
                onMessage={(message) => onNotify(message, 'info')}
                onPositionPlan={(plan) => onPositionPlan(plan)}
                onDrawingsChange={(next) => saveDrawingState(drawingTool, next)}
                onDrawingComplete={finishDrawing}
              />
            </div>
          </div>
        </section>
        <div
          className="trade-panel-resizer"
          role="separator"
          aria-label="调整下单面板宽度"
          aria-orientation="vertical"
          aria-valuemin={TRADE_PANEL_MIN_WIDTH}
          aria-valuemax={TRADE_PANEL_MAX_WIDTH}
          aria-valuenow={tradePanelWidth}
          tabIndex={0}
          onPointerDown={startTradePanelResize}
          onDoubleClick={resetTradePanelWidth}
          title="拖拽调整下单面板宽度（双击复位）"
          onKeyDown={(event) => {
            if (event.key === 'ArrowLeft') nudgeTradePanelWidth(16)
            if (event.key === 'ArrowRight') nudgeTradePanelWidth(-16)
          }}
        />
        <TradePanel
          session={session}
          canTrade={atLatestCandle}
          orderSide={orderSide}
          setOrderSide={setOrderSide}
          chartPlan={chartPlan}
          onClearChartPlan={() => setChartPlan(null)}
          orderStatus={orderStatus}
          orderSubmitting={orderSubmitting}
          submitOrder={submitOrder}
          closePosition={closePosition}
          onNotify={onNotify}
        />
      </div>
    </div>
  )

}
function TradePanel({ session, canTrade, orderSide, setOrderSide, chartPlan, onClearChartPlan, orderStatus, orderSubmitting, submitOrder, closePosition, onNotify }: { session: Session; canTrade: boolean; orderSide: 'long' | 'short'; setOrderSide: (side: 'long' | 'short') => void; chartPlan: ChartPositionPlan | null; onClearChartPlan: () => void; orderStatus: 'idle' | 'success'; orderSubmitting: boolean; submitOrder: (draft: OrderDraft) => void; closePosition: () => void; onNotify: (message: string, kind?: ToastKind) => void }) {
  const price = session.last_price || session.candles[session.candles.length - 1]?.close || 0
  const precision = session.instrument.price_precision
  const displaySymbol = session.instrument.symbol
  const defaultStop = (price * (orderSide === 'long' ? 0.99 : 1.01)).toFixed(precision)
  const defaultTarget = (price * (orderSide === 'long' ? 1.02 : 0.98)).toFixed(precision)
  const [leverage, setLeverage] = useState(10)
  const [stopLoss, setStopLoss] = useState(defaultStop)
  const [takeProfit, setTakeProfit] = useState(defaultTarget)
  const [riskPercent, setRiskPercent] = useState('1')
  const [note, setNote] = useState('')
  const [tradeTab, setTradeTab] = useState<'order' | 'position' | 'orders'>('order')
  const riskDistance = Math.abs(price - Number(stopLoss))
  const rewardDistance = Math.abs(Number(takeProfit) - price)
  const rewardRisk = riskDistance > 0 && Number.isFinite(rewardDistance) ? (rewardDistance / riskDistance).toFixed(2) : '—'
  const riskPercentValue = Math.max(0, Number(riskPercent) || 0)
  const contractSize = Math.max(0.00000001, Number(session.instrument.contract_size) || 1)
  const feeRate = Math.max(0, Number(session.instrument.taker_fee_rate) || 0)
  const spread = session.instrument.spread_mode === 'percentage' ? price * (Number(session.instrument.spread_value) || 0) : (Number(session.instrument.spread_value) || 0)
  const slippage = session.instrument.slippage_mode === 'percentage' ? price * (Number(session.instrument.slippage_value) || 0) : (Number(session.instrument.slippage_value) || 0)
  const executionAdjustment = spread / 2 + slippage
  const entryFill = orderSide === 'long' ? price + executionAdjustment : price - executionAdjustment
  const stopPrice = Number(stopLoss)
  const stopFill = orderSide === 'long' ? stopPrice - executionAdjustment : stopPrice + executionAdjustment
  const riskPerUnit = Math.abs(entryFill - stopFill) * contractSize + Math.abs(entryFill * contractSize * feeRate) + Math.abs(stopFill * contractSize * feeRate)
  const riskBudget = Math.max(0, Number(session.equity) || Number(session.cash) || 0) * riskPercentValue / 100
  const riskQuantity = riskPerUnit > 0 ? riskBudget / riskPerUnit : 0
  const marginQuantity = price > 0 ? session.cash * leverage / (price * contractSize) : 0
  const rawQuantity = Math.min(riskQuantity, marginQuantity)
  const quantityStep = 10 ** -session.instrument.quantity_precision
  const calculatedQuantity = rawQuantity > 0 ? (Math.floor(rawQuantity / quantityStep) * quantityStep).toFixed(session.instrument.quantity_precision) : '0'
  const belowMinimum = Number(calculatedQuantity) > 0 && Number(calculatedQuantity) < Number(session.instrument.min_quantity)
  useEffect(() => { setStopLoss(defaultStop); setTakeProfit(defaultTarget); setLeverage(Math.min(10, session.instrument.leverage_max)); setNote('') }, [session.id, orderSide])
  useEffect(() => {
    if (!chartPlan) return
    setOrderSide(chartPlan.side)
    setStopLoss(chartPlan.stop.toFixed(precision))
    setTakeProfit(chartPlan.target.toFixed(precision))
  }, [chartPlan?.drawingId, chartPlan?.entry, chartPlan?.stop, chartPlan?.target, chartPlan?.side, precision, setOrderSide])
  useEffect(() => {
    if (orderStatus !== 'success') return
    setStopLoss(defaultStop)
    setTakeProfit(defaultTarget)
    setNote('')
  }, [orderStatus, defaultStop, defaultTarget])
  const chartPlanView = chartPlan ? <div className={`chart-order-bridge ${chartPlan.side}`}><div className="chart-order-bridge-head"><span><Target size={15} />图上计划已同步</span><button type="button" onClick={onClearChartPlan}>清除</button></div><div className="chart-order-levels"><span><small>入场参考</small><b>{formatPrice(chartPlan.entry, displaySymbol)}</b></span><span><small>止损</small><b>{formatPrice(chartPlan.stop, displaySymbol)}</b></span><span><small>止盈</small><b>{formatPrice(chartPlan.target, displaySymbol)}</b></span></div><p>确认下单后按当前行情执行，止损和止盈使用图上计划。</p></div> : <div className="chart-order-empty"><Target size={15} />在左侧选择多头/空头计划工具，点三次图表即可带入下单参数</div>
  const stickyRisk = (
    <div className="trade-risk-sticky">
      <div><span>风险额度</span><b>{riskBudget.toFixed(2)} USDT</b></div>
      <div><span>计划仓位</span><b>{calculatedQuantity}</b></div>
      <div><span>盈亏比</span><b>{rewardRisk}</b></div>
    </div>
  )
  const tabs = <><div className="trade-tabs"><button className={tradeTab === 'order' ? 'active' : ''} onClick={() => setTradeTab('order')}>下单</button><button className={tradeTab === 'position' ? 'active' : ''} onClick={() => setTradeTab('position')}>持仓({session.position?.quantity ? 1 : 0})</button><button className={tradeTab === 'orders' ? 'active' : ''} onClick={() => setTradeTab('orders')}>订单</button></div>{tradeTab === 'order' && chartPlanView}</>
  const orderView = <><TradeStep number="1" title="方向选择"><div className="side-switch"><button className={orderSide === 'long' ? 'active-long' : ''} onClick={() => setOrderSide('long')}>做多</button><button className={orderSide === 'short' ? 'active-short' : ''} onClick={() => setOrderSide('short')}>做空</button></div></TradeStep><TradeStep number="2" title="仓位大小" aside={`可用保证金 ${session.cash.toLocaleString(undefined, { maximumFractionDigits: 2 })} USDT`}><div className="number-input"><input className="fusion-field-input calculated-quantity" value={calculatedQuantity} readOnly aria-label="计算仓位" /><span>{displaySymbol === 'XAUUSD' ? '手' : displaySymbol.replace('USDT', '')}</span></div><div className="quantity-breakdown"><span>止损风险/单位 <b>{riskPerUnit > 0 ? riskPerUnit.toFixed(2) : '—'} USDT</b></span><span>保证金上限 <b>{marginQuantity > 0 ? marginQuantity.toFixed(session.instrument.quantity_precision) : '—'}</b></span></div><div className="risk-control"><div className="risk-control-head"><span>实际风险额度</span><strong>{riskBudget.toFixed(2)} USDT</strong></div><div className="risk-presets">{['0.25', '0.5', '1', '2'].map(value => <button type="button" key={value} className={riskPercent === value ? 'selected' : ''} onClick={() => setRiskPercent(value)}>{value}%</button>)}</div><div className="risk-input-row"><input className="fusion-small-input" value={riskPercent} onChange={event => setRiskPercent(event.target.value)} aria-label="风险比例" inputMode="decimal" /><span>% 自定义</span></div><small className="risk-hint">实际风险 = 当前权益 × 风险比例；仓位受止损距离和可用保证金限制</small>{belowMinimum && <small className="risk-hint negative">当前风险比例计算出的仓位低于最小下单量 {session.instrument.min_quantity}</small>}</div></TradeStep><TradeStep number="3" title="杠杆"><select value={`${leverage}x`} onChange={event => setLeverage(Number(event.target.value.replace('x', '')))} aria-label="杠杆倍数">{[1, 5, 10, 20, 30, 50].filter(value => value >= session.instrument.leverage_min && value <= session.instrument.leverage_max).map(value => <option key={value}>{value}x</option>)}</select></TradeStep><TradeStep number="4" title="止损止盈"><div className="field-line"><label>止损价</label><input className="fusion-field-input" value={stopLoss} onChange={event => setStopLoss(event.target.value)} /></div><div className="field-line"><label>止盈价</label><input className="fusion-field-input" value={takeProfit} onChange={event => setTakeProfit(event.target.value)} /></div></TradeStep><TradeStep number="5" title="风险 / 收益比"><strong className="ratio-value">{rewardRisk === '—' ? '—' : `1 : ${rewardRisk}`} <ChevronDown size={13} /></strong></TradeStep><TradeStep number="6" title="交易计划"><textarea className={note.trim() ? '' : 'plan-required'} value={note} maxLength={300} onChange={event => setNote(event.target.value)} aria-label="交易计划（必填）" placeholder="必填：记录入场依据、止损逻辑与风险点" /><small className="char-count">{note.length} / 300 · {note.trim() ? '已填写' : '下单前必须填写'}</small></TradeStep>{!canTrade && <div className="data-note trade-lock-note"><Info size={15} />当前正在回看已解锁行情，回到最新一根 K 线后才能交易。</div>}<button className={`confirm-order ${orderStatus === 'success' ? 'success' : ''}`} disabled={!canTrade || orderSubmitting || !note.trim() || calculatedQuantity === '0' || belowMinimum} onClick={() => submitOrder({ side: orderSide, quantity: calculatedQuantity, leverage, stopLoss, takeProfit, riskPercent, note })}>{orderStatus === 'success' ? <><Check size={19} />已提交订单</> : orderSubmitting ? <>提交中…</> : <>确认下单</>}</button>{session.position?.quantity ? <button className="close-position-btn" disabled={!canTrade} onClick={closePosition}><CircleX size={15} />平仓</button> : null}<div className="estimate">当前权益 <strong>{session.equity.toLocaleString(undefined, { maximumFractionDigits: 2 })} USDT</strong></div></>
  const position = session.position?.quantity ? session.position : null
  const positionView = position ? <div className="position-view"><DataSummary label="方向" value={position.side === 'long' ? '做多' : '做空'} icon={<TrendingUp />} /><div className="position-lines"><div><span>数量</span><b>{position.quantity} {displaySymbol.replace('USDT', '')}</b></div><div><span>均价</span><b>{formatPrice(position.avg_price, displaySymbol)}</b></div><div><span>止损 / 止盈</span><b>{position.stop_loss ? formatPrice(position.stop_loss, displaySymbol) : '—'} / {position.take_profit ? formatPrice(position.take_profit, displaySymbol) : '—'}</b></div><div><span>未实现盈亏</span><b className={position.unrealized_pnl >= 0 ? 'positive' : 'negative'}>{position.unrealized_pnl.toFixed(2)} USDT</b></div></div><button className="close-position-btn" disabled={!canTrade} onClick={closePosition}><CircleX size={15} />平仓</button>{!canTrade && <small className="risk-hint">回到最新一根 K 线后才能平仓。</small>}</div> : null
  const ordersView = session.orders.length ? <div className="table-wrap"><table><thead><tr><th>成交</th><th>价格</th><th>数量</th><th>手续费</th><th>获利</th></tr></thead><tbody>{session.orders.map(order => { const isClose = order.side === 'close'; const profit = typeof order.net_pnl === 'number' ? order.net_pnl : null; return <tr key={order.id}><td><span title={isClose ? order.reason || '平仓' : undefined} className={`order-kind ${isClose ? 'close' : order.side === 'short' ? 'short' : 'long'}`}>{isClose ? (order.reason?.includes('止盈') ? '止盈' : order.reason?.includes('止损') ? '止损' : '平仓') : order.side === 'short' ? '做空' : '做多'}</span></td><td>{formatPrice(order.price, displaySymbol)}</td><td>{order.quantity}</td><td>{order.fee.toFixed(4)}</td><td className={profit === null ? '' : profit >= 0 ? 'positive' : 'negative'}>{profit === null ? '—' : `${profit >= 0 ? '+' : ''}${profit.toFixed(2)} USDT`}</td></tr> })}</tbody></table></div> : <div className="data-note"><Info size={17} />本局还没有订单记录。</div>
  return <aside className="trade-panel">{tabs}{tradeTab === 'order' && stickyRisk}<div className="trade-scroll">{tradeTab === 'order' ? orderView : tradeTab === 'position' ? positionView : ordersView}</div></aside>
}

export default WorkbenchPage
