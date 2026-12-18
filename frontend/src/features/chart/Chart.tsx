import { useEffect, useRef, useState } from 'react'
import type { PointerEvent as ReactPointerEvent } from 'react'
import { Lock, Target, Trash2, Unlock } from 'lucide-react'
import { CandlestickSeries, ColorType, CrosshairMode, HistogramSeries, LineSeries, LineStyle, createChart, createSeriesMarkers } from 'lightweight-charts'
import { DrawingManager, type Anchor, type SerializedDrawing } from 'lightweight-charts-drawing'
import { createDrawing, drawingFromJSON, type ActiveDrawingTool, type DrawingTool } from '../../drawing-tools'
import type { Candle } from '../../api'
import { DRAWING_FUTURE_BARS, DRAWING_VISIBLE_FUTURE_BARS, LEGACY_POSITION_WIDTH_PX } from '../../config/nav'
import { drawingTypeLabel } from '../../lib/format'
import { indicatorData } from '../../lib/indicators'
import type { ChartPositionPlan, IndicatorConfig, Theme } from '../../types/ui'

type PendingPlacement = { id: string; tool: ActiveDrawingTool; anchorIndex: number; clickStarted?: boolean }

function Chart({ sessionId, clearNonce, candles, symbol, theme, entryPrice, entrySide, indicators, activeTool, magnetMode, accountSize, quantity, savedDrawings, onMessage, onPositionPlan, onDrawingsChange, onDrawingComplete }: { sessionId: string; clearNonce: number; candles: Candle[]; symbol: string; theme: Theme; entryPrice: number | null; entrySide: 'long' | 'short' | null; indicators: IndicatorConfig[]; activeTool: DrawingTool; magnetMode: boolean; accountSize: number; quantity: number; savedDrawings: Record<string, unknown>[]; onMessage: (message: string) => void; onPositionPlan: (plan: ChartPositionPlan, announce?: boolean) => void; onDrawingsChange: (drawings: Record<string, unknown>[]) => void; onDrawingComplete: () => void }) {
  const wrapperRef = useRef<HTMLDivElement>(null)
  const hostRef = useRef<HTMLDivElement>(null)
  const chartRef = useRef<any>(null)
  const seriesRef = useRef<any>(null)
  const volumeRef = useRef<any>(null)
  const managerRef = useRef<DrawingManager | null>(null)
  const entryLineRef = useRef<any>(null)
  const indicatorSeriesRef = useRef<Record<string, any>>({})
  const indicatorDataRef = useRef<Record<string, ReturnType<typeof indicatorData>>>({})
  const markersRef = useRef<any>(null)
  const candleDataRef = useRef<Candle[]>([])
  const pendingRef = useRef<PendingPlacement | null>(null)
  const movingRef = useRef<{ id: string; start: Anchor; anchors: Anchor[]; startX?: number; anchorIndex?: number } | null>(null)
  const importedPositionIdsRef = useRef(new Set<string>())
  const [selectedDrawing, setSelectedDrawing] = useState<{ id: string; type: string; locked: boolean } | null>(null)
  const activeToolRef = useRef(activeTool)
  const magnetModeRef = useRef(magnetMode)
  const messageRef = useRef(onMessage)
  const drawingsChangeRef = useRef(onDrawingsChange)
  activeToolRef.current = activeTool
  magnetModeRef.current = magnetMode
  messageRef.current = onMessage
  drawingsChangeRef.current = onDrawingsChange
  const setDrawingCursor = (cursor: string) => { if (wrapperRef.current) wrapperRef.current.style.cursor = cursor }

  const timeFromCoordinate = (x: number): Anchor['time'] | null => {
    const chart = chartRef.current
    if (!chart) return null
    const timeScale = chart.timeScale()
    let time = timeScale.coordinateToTime(x)
    // Coordinates beyond the materialized series can still be used by the
    // drawing layer. Derive their timestamp from the logical index, just as
    // pointFromEvent does for future whitespace.
    if (time === null && candles.length) {
      const logical = timeScale.coordinateToLogical?.(x)
      const last = candles[candles.length - 1]
      const interval = candles.length > 1 ? Math.max(1, Number(last.time) - Number(candles[candles.length - 2].time)) : 60
      if (logical !== null && logical !== undefined) {
        time = Math.round(Number(last.time) + (Number(logical) - (candles.length - 1)) * interval) as any
      }
    }
    return time
  }

  const legacyPositionEdgeTime = (entryTime: Anchor['time']): Anchor['time'] | null => {
    const chart = chartRef.current
    if (!chart) return null
    const entryX = chart.timeScale().timeToCoordinate(entryTime)
    return entryX === null ? null : timeFromCoordinate(entryX + LEGACY_POSITION_WIDTH_PX)
  }

  const notifyDrawingUpdated = (drawing: any) => {
    ;(managerRef.current as any)?.emit?.('drawing:updated', { drawingId: drawing.id, drawing })
  }

  const normalizePositionAnchors = (drawing: any) => {
    if (!drawing || (drawing.type !== 'long-position' && drawing.type !== 'short-position') || drawing.anchors.length < 3) return
    const rightEdgeTime = legacyPositionEdgeTime(drawing.anchors[0].time)
    if (rightEdgeTime === null) return
    const anchors = drawing.anchors.map((anchor: Anchor, index: number) => index === 0 ? anchor : { ...anchor, time: rightEdgeTime })
    const changed = anchors.some((anchor: Anchor, index: number) => String(anchor.time) !== String(drawing.anchors[index].time))
    if (changed) {
      drawing.setAnchors(anchors)
      notifyDrawingUpdated(drawing)
    }
  }

  const snapPointToCandle = (point: Anchor, x: number, y: number): Anchor => {
    if (!magnetModeRef.current || !candles.length) return point
    const chart = chartRef.current
    const series = seriesRef.current
    if (!chart || !series) return point
    const timeScale = chart.timeScale()
    const logical = timeScale.coordinateToLogical?.(x)
    let index = logical === null || logical === undefined ? -1 : Math.round(Number(logical))
    if (index < 0 || index >= candles.length) {
      let nearestDistance = Number.POSITIVE_INFINITY
      candles.forEach((candle, candleIndex) => {
        const distance = Math.abs(Number(candle.time) - Number(point.time))
        if (distance < nearestDistance) { nearestDistance = distance; index = candleIndex }
      })
    }
    const candle = candles[index]
    if (!candle) return point
    const candleX = timeScale.timeToCoordinate(candle.time as any)
    const snapped: Anchor = { ...point }
    if (candleX !== null && Math.abs(Number(candleX) - x) <= 18) snapped.time = candle.time as Anchor['time']
    const candidates = [candle.open, candle.high, candle.low, candle.close]
    let nearestPrice = point.price
    let nearestPriceDistance = Number.POSITIVE_INFINITY
    candidates.forEach(price => {
      const priceY = series.priceToCoordinate(price)
      if (priceY === null) return
      const distance = Math.abs(Number(priceY) - y)
      if (distance < nearestPriceDistance) { nearestPriceDistance = distance; nearestPrice = price }
    })
    if (nearestPriceDistance <= 14) snapped.price = nearestPrice
    return snapped
  }

  const pointFromEvent = (event: { clientX: number; clientY: number }): Anchor | null => {
    const wrapper = wrapperRef.current
    const series = seriesRef.current
    if (!wrapper || !series) return null
    const rect = wrapper.getBoundingClientRect()
    const x = event.clientX - rect.left
    const y = event.clientY - rect.top
    const time = timeFromCoordinate(x)
    const price = series.coordinateToPrice(y)
    return time !== null && typeof price === 'number' ? snapPointToCandle({ time, price }, x, y) : null
  }

  useEffect(() => {
    const host = hostRef.current
    const wrapper = wrapperRef.current
    if (!host || !wrapper) return
    const chart = createChart(host, { layout: { background: { type: ColorType.Solid, color: '#fffefa' }, textColor: '#687586', fontFamily: 'Cascadia Mono, Consolas, monospace', fontSize: 12 }, grid: { vertLines: { color: '#eceeea' }, horzLines: { color: '#eceeea' } }, crosshair: { mode: CrosshairMode.Normal, vertLine: { color: '#9bbeba', width: 1, style: 3 }, horzLine: { color: '#9bbeba', width: 1, style: 3 } }, rightPriceScale: { borderColor: '#dfe4df', minimumWidth: 92, alignLabels: true, entireTextOnly: true, scaleMargins: { top: 0.08, bottom: 0.14 } }, timeScale: { borderColor: '#dfe4df', timeVisible: true, secondsVisible: false, rightOffset: 4 } })
    const series = chart.addSeries(CandlestickSeries, { upColor: '#2a9d8f', downColor: '#d9655c', borderUpColor: '#2a9d8f', borderDownColor: '#d9655c', wickUpColor: '#2a9d8f', wickDownColor: '#d9655c' })
    const volume = symbol === 'XAUUSD' ? null : chart.addSeries(HistogramSeries, { priceFormat: { type: 'volume' }, priceScaleId: 'volume', color: '#78bcb2' })
    if (volume) volume.priceScale().applyOptions({ scaleMargins: { top: 0.86, bottom: 0 } })
    const manager = new DrawingManager()
    manager.attach(chart, series, wrapper)
    chartRef.current = chart
    seriesRef.current = series
    volumeRef.current = volume
    managerRef.current = manager
    indicatorSeriesRef.current = {}
    markersRef.current = createSeriesMarkers(series, [])

    try {
      const localSaved = localStorage.getItem('kline-drawing-library:' + sessionId)
      const saved = (localSaved ? JSON.parse(localSaved) : savedDrawings) as SerializedDrawing[]
      importedPositionIdsRef.current = new Set(saved.filter(item => item.type === 'long-position' || item.type === 'short-position').map(item => item.id))
      manager.importDrawings(saved, (_type, data) => drawingFromJSON(data, accountSize, quantity))
    } catch {
      importedPositionIdsRef.current.clear()
      // Ignore malformed local drawing data and keep the chart usable.
    }

    const persist = () => {
      const exported = manager.exportDrawings()
      try { localStorage.setItem('kline-drawing-library:' + sessionId, JSON.stringify(exported)) } catch { /* optional */ }
      drawingsChangeRef.current(exported as unknown as Record<string, unknown>[])
    }
    const unsubscribe = (['drawing:added', 'drawing:removed', 'drawing:updated', 'drawing:cleared'] as const).map(event => manager.on(event, persist))
    const syncSelection = () => {
      const drawing = manager.getSelectedDrawing()
      setSelectedDrawing(drawing ? { id: drawing.id, type: drawing.type, locked: Boolean(drawing.options.locked) } : null)
    }
    const unsubscribeSelection = (['drawing:selected', 'drawing:deselected', 'drawing:removed'] as const).map(event => manager.on(event, syncSelection))
    const resize = () => chart.applyOptions({ width: host.clientWidth || 600, height: host.clientHeight || 500 })
    const observer = new ResizeObserver(resize)
    observer.observe(host)
    resize()

    return () => {
      pendingRef.current = null
      movingRef.current = null
      unsubscribe.forEach(remove => remove())
      unsubscribeSelection.forEach(remove => remove())
      setSelectedDrawing(null)
      observer.disconnect()
      manager.detach()
      chart.remove()
      chartRef.current = null
      seriesRef.current = null
      volumeRef.current = null
      managerRef.current = null
      markersRef.current = null
      candleDataRef.current = []
    }
  }, [sessionId, symbol])

  useEffect(() => {
    const manager = managerRef.current
    if (!manager) return
    const pending = pendingRef.current
    if (pending && (activeTool === 'crosshair' || pending.tool !== activeTool)) {
      manager.removeDrawing(pending.id)
      pendingRef.current = null
    }
    manager.setActiveTool(activeTool === 'crosshair' ? null : activeTool)
  }, [activeTool])

  useEffect(() => {
    if (clearNonce === 0) return
    pendingRef.current = null
    const manager = managerRef.current
    manager?.getAllDrawings().forEach(drawing => manager.removeDrawing(drawing.id))
  }, [clearNonce])

  useEffect(() => {
    const manager = managerRef.current
    if (!manager) return
    manager.getAllDrawings().forEach(drawing => {
      if (drawing.type === 'long-position' || drawing.type === 'short-position') {
        ;(drawing as any).setPositionOptions({ accountSize: Math.max(accountSize, 0.00000001), quantity: Math.max(quantity, 0.00000001) })
      }
    })
  }, [accountSize, quantity])

  const toggleSelectedLock = () => {
    const manager = managerRef.current
    const drawing = manager?.getSelectedDrawing()
    if (!drawing) return
    const locked = !Boolean(drawing.options.locked)
    drawing.updateOptions({ locked })
    setSelectedDrawing({ id: drawing.id, type: drawing.type, locked })
    messageRef.current(locked ? '绘图已锁定' : '绘图已解锁')
  }

  const deleteSelectedDrawing = () => {
    const manager = managerRef.current
    const drawing = manager?.getSelectedDrawing()
    if (!manager || !drawing) return
    manager.removeDrawing(drawing.id)
    messageRef.current('已删除选中的绘图')
  }

  const syncPositionDrawing = (drawing: any, announce = false) => {
    if (!drawing || (drawing.type !== 'long-position' && drawing.type !== 'short-position') || drawing.anchors.length < 3) return
    onPositionPlan({ drawingId: drawing.id, entry: drawing.anchors[0].price, stop: drawing.anchors[1].price, target: drawing.anchors[2].price, side: drawing.type === 'long-position' ? 'long' : 'short' }, announce)
  }

  useEffect(() => {
    const chart = chartRef.current
    const series = seriesRef.current
    const volume = volumeRef.current
    if (!chart || !series) return
    const dark = theme === 'dark'
    const colors = dark ? { background: '#151c25', text: '#aab7c5', grid: '#2a3440', border: '#354352', crosshair: '#6faea4', volumeUp: 'rgba(66,195,176,.32)', volumeDown: 'rgba(238,119,119,.28)' } : { background: '#fffefa', text: '#687586', grid: '#eceeea', border: '#dfe4df', crosshair: '#9bbeba', volumeUp: 'rgba(22,184,166,.35)', volumeDown: 'rgba(239,106,106,.28)' }
    chart.applyOptions({ layout: { background: { type: ColorType.Solid, color: colors.background }, textColor: colors.text }, grid: { vertLines: { color: colors.grid }, horzLines: { color: colors.grid } }, crosshair: { vertLine: { color: colors.crosshair }, horzLine: { color: colors.crosshair } }, rightPriceScale: { borderColor: colors.border, minimumWidth: 92, alignLabels: true, entireTextOnly: true }, timeScale: { borderColor: colors.border } })
    series.applyOptions({ upColor: '#2a9d8f', downColor: '#d9655c', borderUpColor: '#2a9d8f', borderDownColor: '#d9655c', wickUpColor: '#2a9d8f', wickDownColor: '#d9655c' })
    if (volume && symbol !== 'XAUUSD') volume.applyOptions({ color: colors.volumeUp })
  }, [theme, symbol])

  useEffect(() => {
    const series = seriesRef.current
    if (!series) return
    if (entryLineRef.current) { series.removePriceLine(entryLineRef.current); entryLineRef.current = null }
    if (entryPrice && entryPrice > 0 && entrySide) entryLineRef.current = series.createPriceLine({ price: entryPrice, color: entrySide === 'long' ? '#2a9d8f' : '#d9655c', lineWidth: 2, lineStyle: LineStyle.Dashed, axisLabelVisible: true, title: '开仓 ' + (entrySide === 'long' ? '多' : '空') })
    return () => { if (entryLineRef.current && seriesRef.current === series) { series.removePriceLine(entryLineRef.current); entryLineRef.current = null } }
  }, [entryPrice, entrySide, symbol])

  useEffect(() => {
    const chart = chartRef.current
    if (!chart) return
    const active = new Set(indicators.map(item => item.id))
    Object.keys(indicatorSeriesRef.current).forEach(id => { if (!active.has(id)) { chart.removeSeries(indicatorSeriesRef.current[id]); delete indicatorSeriesRef.current[id] } })
    indicators.forEach(item => {
      let series = indicatorSeriesRef.current[item.id]
      if (!series) {
        series = chart.addSeries(LineSeries, { color: item.color, lineWidth: 2, priceLineVisible: false, lastValueVisible: false })
        indicatorSeriesRef.current[item.id] = series
        series.setData(indicatorData(candles, item))
        return
      }
      // Incremental update when only new bars were appended.
      const previous = indicatorDataRef.current[item.id]
      if (previous && candles.length >= previous.length && candles.length - previous.length <= 5) {
        const tail = indicatorData(candles, item).slice(previous.length)
        if (tail.length) {
          tail.forEach(point => series!.update(point as any))
          indicatorDataRef.current[item.id] = indicatorData(candles, item)
          return
        }
      }
      const data = indicatorData(candles, item)
      series.setData(data)
      indicatorDataRef.current[item.id] = data
    })
  }, [candles, indicators])

  useEffect(() => {
    const chart = chartRef.current
    const series = seriesRef.current
    const volume = volumeRef.current
    const host = hostRef.current
    if (!chart || !series) return
    const previous = candleDataRef.current
    const previousLast = previous[previous.length - 1]
    const last = candles[candles.length - 1]
    const sameData = previous.length === candles.length && previousLast?.time === last?.time && previousLast?.close === last?.close && previousLast?.volume === last?.volume
    const appendOnly = previous.length > 0 && candles.length === previous.length + 1 && candles[0]?.time === previous[0]?.time && previousLast?.time === candles[previous.length - 1]?.time
    const interval = candles.length > 1 ? Math.max(1, Number(candles[candles.length - 1].time) - Number(candles[candles.length - 2].time)) : 60
    const futureWhitespace = last ? Array.from({ length: DRAWING_FUTURE_BARS }, (_, index) => ({ time: (Number(last.time) + interval * (index + 1)) as any })) : []
    const visibleData = [...candles.map(x => ({ time: x.time as any, open: x.open, high: x.high, low: x.low, close: x.close })), ...futureWhitespace]
    const exportedBefore = managerRef.current?.exportDrawings?.() as SerializedDrawing[] | undefined
    const preservedDrawings = exportedBefore?.length ? exportedBefore : savedDrawings as unknown as SerializedDrawing[]
    const keepTradingWindow = () => {
      if (!host || !candles.length) return
      const visibleBars = Math.max(60, Math.ceil(host.clientWidth / 8))
      const to = candles.length + Math.min(DRAWING_VISIBLE_FUTURE_BARS, DRAWING_FUTURE_BARS)
      chart.timeScale().setVisibleLogicalRange({ from: Math.max(0, to - visibleBars), to })
    }
    // Append-only fast path: one new monotonic candle. series.update() replaces
    // the first synthetic future-whitespace bar (same timestamp) and leaves the
    // remaining whitespace intact — do not update whitespace bars individually.
    const monotonicAppend = Boolean(
      appendOnly && last && previousLast && Number(last.time) > Number(previousLast.time)
    )
    if (monotonicAppend && last) {
      series.update({ time: last.time as any, open: last.open, high: last.high, low: last.low, close: last.close })
      volume?.update({ time: last.time as any, value: last.volume, color: last.close >= last.open ? 'rgba(22,184,166,.35)' : 'rgba(239,106,106,.28)' })
    } else if (!sameData) {
      // Keep future whitespace in the series so drawing anchors remain valid
      // after the last real candle. Rebuilding the small client-side series
      // also prevents `update()` from colliding with those future points.
      series.setData(visibleData)
      volume?.setData(candles.map(x => ({ time: x.time as any, value: x.volume, color: x.close >= x.open ? 'rgba(22,184,166,.35)' : 'rgba(239,106,106,.28)' })))
      if (preservedDrawings.length && managerRef.current && managerRef.current.getAllDrawings().length === 0) {
        managerRef.current.importDrawings(preservedDrawings, (_type, data) => drawingFromJSON(data, accountSize, quantity))
      }
      if (!appendOnly) { chart.timeScale().fitContent(); keepTradingWindow() }
    }
    // Normalize only drawings loaded from the old fixed-width renderer. New
    // drawings retain their user-selected coverage range across zooms.
    if (importedPositionIdsRef.current.size) {
      managerRef.current?.getAllDrawings().filter(drawing => importedPositionIdsRef.current.has(drawing.id)).forEach(normalizePositionAnchors)
      importedPositionIdsRef.current.clear()
    }
    markersRef.current?.setMarkers(candles.length && last ? [{ time: last.time as any, position: 'aboveBar' as const, color: '#e9b35d', shape: 'circle' as const, text: 'NOW' }] : [])
    candleDataRef.current = candles
  }, [candles])

  const onPointerDown = (event: React.PointerEvent<HTMLDivElement>) => {
    const tool = activeToolRef.current
    const manager = managerRef.current
    const point = pointFromEvent(event)
    if (!manager || !point) return
    const rect = wrapperRef.current?.getBoundingClientRect()
    const pointerX = event.clientX - (rect?.left || 0)
    const pending = pendingRef.current
    if (pending) {
      event.preventDefault()
      const isPosition = pending.tool === 'long-position' || pending.tool === 'short-position'
      if (isPosition) {
        const drawing = manager.getDrawing(pending.id)
        if (!drawing) return
        // Position drawings are intentionally click-based: entry, stop, then
        // target. Store each selected price on pointer-down and wait for the
        // matching pointer-up to advance the three-step state machine.
        if (pending.anchorIndex === 0) {
          drawing.updateAnchor(0, point)
        } else {
          // Stop and target share the same x coordinate. The second and
          // third clicks both define the coverage edge; the active click
          // supplies the price for its own level.
          drawing.setAnchors(drawing.anchors.map((anchor: Anchor, index: number) => index === pending.anchorIndex
            ? point
            : index > 0 ? { ...anchor, time: point.time } : anchor))
        }
        notifyDrawingUpdated(drawing)
        manager.selectDrawing(pending.id)
        pendingRef.current = { ...pending, clickStarted: true }
        setDrawingCursor('crosshair')
        return
      }
      setDrawingCursor('crosshair')
      event.currentTarget.setPointerCapture(event.pointerId)
      return
    }

    const pixelPoint = { x: pointerX, y: event.clientY - (rect?.top || 0) }
    const hit = manager.hitTest(pixelPoint)
    if (hit) {
      manager.selectDrawing(hit.id)
      if (hit.options.locked) {
        event.preventDefault()
        setDrawingCursor('default')
        return
      }
      const anchorIndex = manager.hitTestAnchor(pixelPoint)
      if (anchorIndex === null) {
        movingRef.current = { id: hit.id, start: point, anchors: hit.anchors.map(anchor => ({ ...anchor })), startX: pointerX }
        event.preventDefault()
        setDrawingCursor('grabbing')
        event.currentTarget.setPointerCapture(event.pointerId)
      } else {
        // Keep endpoint editing inside the drawing layer. Without pointer
        // capture, Lightweight Charts interprets the same gesture as a pan.
        movingRef.current = { id: hit.id, start: point, anchors: hit.anchors.map(anchor => ({ ...anchor })), startX: pointerX, anchorIndex }
        event.preventDefault()
        setDrawingCursor('grabbing')
        event.currentTarget.setPointerCapture(event.pointerId)
        manager.getDrawing(hit.id)?.setState('editing')
      }
      return
    }

    if (tool === 'crosshair') return

    event.preventDefault()
    setDrawingCursor('crosshair')
    manager.deselectAll()
    const id = crypto.randomUUID()
    const anchors = tool === 'horizontal-line' ? [point] : tool === 'long-position' || tool === 'short-position' || tool === 'parallel-channel' ? [point, point, point] : [point, point]
    manager.addDrawing(createDrawing(tool, id, anchors, accountSize, quantity))
    if (tool === 'horizontal-line') {
      manager.selectDrawing(id)
      messageRef.current('水平线已添加')
      onDrawingComplete()
      return
    }
    if (tool === 'long-position' || tool === 'short-position') {
      manager.selectDrawing(id)
      // The first click is the entry point. The next two clicks set stop and
      // target; only the third click completes the drawing.
      pendingRef.current = { id, tool, anchorIndex: 1, clickStarted: false }
      return
    }
    if (tool === 'parallel-channel') {
      manager.selectDrawing(id)
      pendingRef.current = { id, tool, anchorIndex: 1 }
      messageRef.current('请先拖出平行线的基准线，再点击通道宽度')
      event.currentTarget.setPointerCapture(event.pointerId)
      return
    }
    pendingRef.current = { id, tool, anchorIndex: 1 }
    event.currentTarget.setPointerCapture(event.pointerId)
  }

  const onPointerMove = (event: React.PointerEvent<HTMLDivElement>) => {
    const moving = movingRef.current
    const manager = managerRef.current
    const point = pointFromEvent(event)
    if (moving && manager && point) {
      setDrawingCursor('grabbing')
      const drawing = manager.getDrawing(moving.id)
      if (drawing) {
        const rect = wrapperRef.current?.getBoundingClientRect()
        const currentX = event.clientX - (rect?.left || 0)
        const pixelDelta = moving.startX === undefined ? 0 : currentX - moving.startX
        const timeScale = chartRef.current?.timeScale()
        const translateTime = (anchor: Anchor): Anchor['time'] => {
          const anchorX = timeScale?.timeToCoordinate(anchor.time as any)
          const translated = anchorX === null || anchorX === undefined ? null : timeFromCoordinate(Number(anchorX) + pixelDelta)
          return translated ?? anchor.time
        }
        if (moving.anchorIndex !== undefined) {
          if (drawing.type === 'long-position' || drawing.type === 'short-position') {
            if (moving.anchorIndex === 0) {
              // Move the entry in price while translating the complete
              // drawing in pixels. This preserves its width and opening side
              // even when anchors use non-numeric chart times.
              drawing.setAnchors(drawing.anchors.map((anchor: Anchor, index: number) => index === 0
                ? point
                : { ...moving.anchors[index], time: translateTime(moving.anchors[index]) }))
            } else {
              // Dragging either right-side anchor changes the coverage range.
              // Keep both levels on that edge while changing only the active
              // level's price.
              drawing.setAnchors(drawing.anchors.map((anchor: Anchor, index: number) => index === moving.anchorIndex
                ? point
                : index > 0 ? { ...anchor, time: point.time } : anchor))
            }
          } else {
            drawing.updateAnchor(moving.anchorIndex, point)
          }
        } else {
          moving.anchors.forEach((anchor, index) => drawing.updateAnchor(index, { time: translateTime(anchor), price: anchor.price + (point.price - moving.start.price) }))
        }
        ;(manager as any).emit?.('drawing:updated', { drawingId: drawing.id, drawing })
      }
      return
    }
    const pending = pendingRef.current
    if (!pending || !point) return
    if (pending.tool === 'long-position' || pending.tool === 'short-position') return
    setDrawingCursor('crosshair')
    managerRef.current?.getDrawing(pending.id)?.updateAnchor(pending.anchorIndex, point)
  }

  const onPointerUp = (event: React.PointerEvent<HTMLDivElement>) => {
    const moving = movingRef.current
    if (moving) {
      movingRef.current = null
      const movedDrawing = managerRef.current?.getDrawing(moving.id)
      movedDrawing?.setState('selected')
      syncPositionDrawing(movedDrawing, false)
      setDrawingCursor('crosshair')
      if (event.currentTarget.hasPointerCapture(event.pointerId)) event.currentTarget.releasePointerCapture(event.pointerId)
      return
    }
    const pending = pendingRef.current
    const point = pointFromEvent(event)
    if (!pending || !point) return
    const isPosition = pending.tool === 'long-position' || pending.tool === 'short-position'
    if (isPosition) {
      if (!pending.clickStarted) {
        messageRef.current('入场点已设置，请点击止损价')
        setDrawingCursor('crosshair')
        return
      }
      const drawing = managerRef.current?.getDrawing(pending.id)
      if (pending.anchorIndex === 1) {
        pendingRef.current = { ...pending, anchorIndex: 2, clickStarted: false }
        messageRef.current('止损已设置，请点击止盈价')
        setDrawingCursor('crosshair')
        return
      }
      pendingRef.current = null
      managerRef.current?.selectDrawing(pending.id)
      if (drawing) {
        const anchors = drawing.anchors
        const side = pending.tool === 'long-position' ? 'long' : 'short'
        if (anchors.length >= 3) onPositionPlan({ drawingId: pending.id, entry: anchors[0].price, stop: anchors[1].price, target: anchors[2].price, side }, true)
      }
      messageRef.current('多空盈亏比绘图已添加')
      onDrawingComplete()
      setDrawingCursor('crosshair')
      return
    }
    if (pending.tool === 'parallel-channel') {
      const drawing = managerRef.current?.getDrawing(pending.id)
      drawing?.updateAnchor(pending.anchorIndex, point)
      if (drawing) notifyDrawingUpdated(drawing)
      if (pending.anchorIndex === 1) {
        pendingRef.current = { ...pending, anchorIndex: 2 }
        messageRef.current('基准线已设置，请拖动并点击平行线宽度')
        if (event.currentTarget.hasPointerCapture(event.pointerId)) event.currentTarget.releasePointerCapture(event.pointerId)
        setDrawingCursor('crosshair')
        return
      }
      pendingRef.current = null
      managerRef.current?.selectDrawing(pending.id)
      messageRef.current('平行线已添加')
      onDrawingComplete()
      if (event.currentTarget.hasPointerCapture(event.pointerId)) event.currentTarget.releasePointerCapture(event.pointerId)
      setDrawingCursor('crosshair')
      return
    }
    const drawing = managerRef.current?.getDrawing(pending.id)
    drawing?.updateAnchor(pending.anchorIndex, point)
    pendingRef.current = null
    managerRef.current?.selectDrawing(pending.id)
    messageRef.current('绘图已添加')
    onDrawingComplete()
    if (event.currentTarget.hasPointerCapture(event.pointerId)) event.currentTarget.releasePointerCapture(event.pointerId)
    setDrawingCursor('crosshair')
  }

  const onPointerCancel = (event: React.PointerEvent<HTMLDivElement>) => {
    movingRef.current = null
    pendingRef.current = null
    setDrawingCursor('crosshair')
    if (event.currentTarget.hasPointerCapture(event.pointerId)) event.currentTarget.releasePointerCapture(event.pointerId)
  }

  const onContextMenu = (event: React.MouseEvent<HTMLDivElement>) => {
    event.preventDefault()
    const manager = managerRef.current
    const point = pointFromEvent(event)
    if (!manager || !point) return
    const rect = wrapperRef.current?.getBoundingClientRect()
    const hit = manager.hitTest({ x: event.clientX - (rect?.left || 0), y: event.clientY - (rect?.top || 0) })
    if (hit) { manager.removeDrawing(hit.id); messageRef.current('已删除右键选中的绘图') }
  }

  const applySelectedPositionPlan = () => {
    const drawing = managerRef.current?.getSelectedDrawing()
    if (!drawing || (drawing.type !== 'long-position' && drawing.type !== 'short-position')) return
    syncPositionDrawing(drawing, true)
    messageRef.current('已将图上计划带入右侧下单面板')
  }

  return <div className="chart-shell">{selectedDrawing && <div className="drawing-context-bar" role="toolbar" aria-label="选中绘图操作"><span className="drawing-context-label"><i />{drawingTypeLabel(selectedDrawing.type)}</span>{(selectedDrawing.type === 'long-position' || selectedDrawing.type === 'short-position') && <button type="button" className="drawing-context-apply" onClick={applySelectedPositionPlan}><Target size={14} />以此计划下单</button>}<button type="button" aria-label={selectedDrawing.locked ? '解锁绘图' : '锁定绘图'} title={selectedDrawing.locked ? '解锁绘图' : '锁定绘图'} onClick={toggleSelectedLock}>{selectedDrawing.locked ? <Unlock size={15} /> : <Lock size={15} />}</button><button type="button" className="drawing-context-delete" aria-label="删除选中的绘图" title="删除选中的绘图" onClick={deleteSelectedDrawing}><Trash2 size={15} /></button></div>}<div className="chart-canvas-wrap" ref={wrapperRef} onPointerDown={onPointerDown} onPointerMove={onPointerMove} onPointerUp={onPointerUp} onPointerCancel={onPointerCancel} onContextMenu={onContextMenu}><div className="chart-canvas" ref={hostRef} /><div className="drawing-interaction-layer" aria-hidden="true" /></div></div>
}

export default Chart
