import {
  drawControlPoints,
  HorizontalLine,
  LongPosition,
  ParallelChannel,
  Rectangle,
  ShortPosition,
  TrendLine,
  type Anchor,
  type DrawingStyle,
  type IDrawing,
  type SerializedDrawing,
  type Viewport,
} from 'lightweight-charts-drawing'
import type { IPrimitivePaneRenderer, IPrimitivePaneView } from 'lightweight-charts'

export type DrawingTool = 'crosshair' | 'horizontal-line' | 'trend-line' | 'parallel-channel' | 'rectangle' | 'long-position' | 'short-position'
export type ActiveDrawingTool = Exclude<DrawingTool, 'crosshair'>
const semiTransparentRectangleFill = 'rgba(42,157,143,0.14)'

const lineStyle: DrawingStyle = {
  lineColor: '#2a9d8f',
  lineWidth: 2,
  fillColor: '#2a9d8f',
  fillOpacity: 0.1,
  showLabels: true,
}

// Drawings are visual overlays, so their anchors must not become part of the
// price scale's autoscale range. Otherwise dragging a drawing vertically also
// changes the Y-axis range and makes the chart appear to zoom.
function keepPriceScaleStable<T extends IDrawing>(drawing: T): T {
  Object.defineProperty(drawing, 'autoscaleInfo', {
    configurable: true,
    value: () => null,
  })
  return drawing
}

function positionStyle(color: string): DrawingStyle {
  return {
    lineColor: color,
    lineWidth: 2,
    fillColor: color,
    fillOpacity: 0.12,
    showLabels: true,
  }
}

class VisibleHorizontalLine extends HorizontalLine {
  paneViews(): IPrimitivePaneView[] {
    return [{
      zOrder: () => 'normal' as const,
      renderer: () => ({
        draw: (target: any) => target.useBitmapCoordinateSpace((scope: any) => this.drawImpl(scope)),
      }),
    }]
  }

  private drawImpl(scope: any) {
    const { context, horizontalPixelRatio: ratio } = scope
    const viewport = this.getViewport()
    if (!viewport || !this.options.visible || !this.isValid()) return
    const anchor = this.anchors[0]
    const y = viewport.priceScale.priceToCoordinate(anchor.price)
    if (y === null) return

    context.save()
    context.strokeStyle = this.style.lineColor
    context.lineWidth = (this.style.lineWidth ?? 1) * ratio
    context.beginPath()
    context.moveTo(0, y * ratio)
    context.lineTo(viewport.width * ratio, y * ratio)
    context.stroke()

    if (this.horizontalLineOptions.showPrice) {
      const label = this.horizontalLineOptions.labelText || anchor.price.toFixed(2)
      const font = this.style.labelFont || '12px sans-serif'
      const padding = 4 * ratio
      const fontSize = Number(font.match(/(\d+(?:\.\d+)?)px/)?.[1] ?? 12)
      context.font = font.replace(/(\d+(?:\.\d+)?)px/, `${fontSize * ratio}px`)
      const textWidth = context.measureText(label).width
      const right = viewport.width * ratio - padding
      const left = right - textWidth - padding * 2
      context.fillStyle = `${this.style.lineColor}CC`
      context.beginPath()
      context.roundRect(left, y * ratio - fontSize * ratio / 2 - padding, textWidth + padding * 2, fontSize * ratio + padding * 2, 3 * ratio)
      context.fill()
      context.fillStyle = '#ffffff'
      context.textAlign = 'left'
      context.textBaseline = 'middle'
      context.fillText(label, left + padding, y * ratio)
    }

    if (this.state === 'selected' || this.state === 'editing') {
      drawControlPoints(context, this.getControlPoints(viewport), null, ratio, '#2196F3')
    }
    context.restore()
  }
}

type PositionDrawing = LongPosition | ShortPosition
type PositionSide = 'long' | 'short'
type PositionPixels = {
  entry: { x: number; y: number }
  stop: { x: number; y: number }
  target: { x: number; y: number }
  left: number
  edge: number
  width: number
  direction: 1 | -1
}

function positionPixels(drawing: PositionDrawing, viewport: Viewport): PositionPixels | null {
  if (drawing.anchors.length < 3) return null
  const entry = drawing.anchorToPixel(drawing.anchors[0], viewport)
  const stop = drawing.anchorToPixel(drawing.anchors[1], viewport)
  const target = drawing.anchorToPixel(drawing.anchors[2], viewport)
  if (!entry || !stop || !target) return null
  const edge = (stop.x + target.x) / 2
  const direction: 1 | -1 = edge >= entry.x ? 1 : -1
  return {
    entry,
    stop,
    target,
    left: Math.min(entry.x, edge),
    edge,
    width: Math.max(1, Math.abs(edge - entry.x)),
    direction,
  }
}

/**
 * The upstream position renderer uses a fixed 200px width. That makes its
 * control points drift after a chart zoom and prevents the user from changing
 * the covered time range. This local renderer uses the stop/target x anchors
 * as the right edge, so the drawing stays attached to the chart's time scale.
 */
class ResizablePositionPaneView implements IPrimitivePaneView {
  private readonly view: IPrimitivePaneRenderer

  constructor(private readonly drawing: PositionDrawing, private readonly side: PositionSide) {
    this.view = {
      draw: (target: any) => target.useBitmapCoordinateSpace((scope: any) => this.drawImpl(scope)),
    }
  }

  zOrder(): 'normal' { return 'normal' }
  renderer(): IPrimitivePaneRenderer { return this.view }

  private drawImpl(scope: any) {
    const { context, horizontalPixelRatio: ratio } = scope
    const viewport = this.drawing.getViewport()
    if (!viewport || !this.drawing.options.visible || !this.drawing.isValid()) return
    const pixels = positionPixels(this.drawing, viewport)
    if (!pixels) return
    const info = this.drawing.getPositionInfo()
    const entryY = pixels.entry.y
    const drawZone = (priceY: number, fill: string, stroke: string, dashed = false) => {
      const top = Math.min(entryY, priceY)
      const height = Math.abs(priceY - entryY)
      context.fillStyle = fill
      context.fillRect(pixels.left * ratio, top * ratio, pixels.width * ratio, height * ratio)
      context.strokeStyle = stroke
      context.lineWidth = ratio
      if (dashed) context.setLineDash([5 * ratio, 3 * ratio])
      context.strokeRect(pixels.left * ratio, top * ratio, pixels.width * ratio, height * ratio)
      context.setLineDash([])
    }
    const drawLine = (startX: number, startY: number, endX: number, endY: number, color: string, dashed = false) => {
      context.strokeStyle = color
      context.lineWidth = 2 * ratio
      if (dashed) context.setLineDash([5 * ratio, 3 * ratio])
      context.beginPath()
      context.moveTo(startX * ratio, startY * ratio)
      context.lineTo(endX * ratio, endY * ratio)
      context.stroke()
      context.setLineDash([])
    }

    context.save()
    drawZone(pixels.stop.y, 'rgba(239, 83, 80, 0.30)', '#ef5350', true)
    drawZone(pixels.target.y, 'rgba(38, 166, 154, 0.30)', '#26a69a')
    drawLine(pixels.entry.x, pixels.entry.y, pixels.edge, pixels.entry.y, '#2196F3')
    drawLine(pixels.entry.x, pixels.stop.y, pixels.edge, pixels.stop.y, '#ef5350', true)
    drawLine(pixels.entry.x, pixels.target.y, pixels.edge, pixels.target.y, '#26a69a', true)

    const labelX = pixels.edge + 5 * pixels.direction
    context.textAlign = pixels.direction === 1 ? 'left' : 'right'
    context.textBaseline = 'middle'
    context.font = `${11 * ratio}px sans-serif`
    const priceText = (label: string, price: number, color: string, percent: number, sign: '+' | '-', y: number) => {
      let text = label
      if (this.drawing.positionOptions.showPrices) text += `: $${price.toFixed(2)}`
      if (this.drawing.positionOptions.showPercentage) text += ` (${sign}${percent.toFixed(2)}%)`
      context.fillStyle = color
      context.fillText(text, labelX * ratio, y * ratio)
    }
    context.fillStyle = '#2196F3'
    let entryLabel = 'Entry'
    if (this.drawing.positionOptions.showPrices) entryLabel += `: $${info.entry.toFixed(2)}`
    context.fillText(entryLabel, labelX * ratio, pixels.entry.y * ratio)
    priceText('Stop', info.stopLoss, '#ef5350', info.riskPercent, '-', pixels.stop.y)
    priceText('Target', info.takeProfit, '#26a69a', info.rewardPercent, '+', pixels.target.y)
    context.fillStyle = '#ffffff'
    if (this.drawing.positionOptions.showRiskReward) context.fillText(`R:R = 1:${info.riskRewardRatio.toFixed(2)}`, (pixels.entry.x + 10 * pixels.direction) * ratio, ((pixels.entry.y + pixels.target.y) / 2) * ratio)
    context.fillStyle = this.side === 'long' ? '#26a69a' : '#ef5350'
    context.font = `bold ${14 * ratio}px sans-serif`
    context.fillText(this.side === 'long' ? 'LONG' : 'SHORT', (pixels.entry.x + 10 * pixels.direction) * ratio, (pixels.entry.y + (this.side === 'long' ? -15 : 15)) * ratio)
    context.restore()

    if (this.drawing.state === 'selected' || this.drawing.state === 'editing') {
      const controls = this.drawing.getControlPoints(viewport)
      drawControlPoints(context, controls, null, ratio, '#2196F3')
    }
  }
}

class ResizableLongPosition extends LongPosition {
  paneViews(): IPrimitivePaneView[] { return [new ResizablePositionPaneView(this, 'long')] }
  computeGeometry(viewport: Viewport): any[] {
    const pixels = positionPixels(this, viewport)
    if (!pixels) return []
    return [
      { type: 'rectangle', topLeft: { x: pixels.left, y: Math.min(pixels.entry.y, pixels.stop.y) }, width: pixels.width, height: Math.abs(pixels.stop.y - pixels.entry.y) },
      { type: 'rectangle', topLeft: { x: pixels.left, y: Math.min(pixels.entry.y, pixels.target.y) }, width: pixels.width, height: Math.abs(pixels.target.y - pixels.entry.y) },
    ]
  }
  testHit(point: { x: number; y: number }, viewport: Viewport): boolean {
    const pixels = positionPixels(this, viewport)
    if (!pixels) return false
    return point.x >= pixels.left && point.x <= pixels.left + pixels.width && point.y >= Math.min(pixels.stop.y, pixels.target.y, pixels.entry.y) && point.y <= Math.max(pixels.stop.y, pixels.target.y, pixels.entry.y)
  }
  clone(newId: string): IDrawing { return new ResizableLongPosition(newId, [...this.anchors], { ...this.style }, { ...this.positionOptions }) }
}

class ResizableShortPosition extends ShortPosition {
  paneViews(): IPrimitivePaneView[] { return [new ResizablePositionPaneView(this, 'short')] }
  computeGeometry(viewport: Viewport): any[] {
    const pixels = positionPixels(this, viewport)
    if (!pixels) return []
    return [
      { type: 'rectangle', topLeft: { x: pixels.left, y: Math.min(pixels.entry.y, pixels.stop.y) }, width: pixels.width, height: Math.abs(pixels.stop.y - pixels.entry.y) },
      { type: 'rectangle', topLeft: { x: pixels.left, y: Math.min(pixels.entry.y, pixels.target.y) }, width: pixels.width, height: Math.abs(pixels.target.y - pixels.entry.y) },
    ]
  }
  testHit(point: { x: number; y: number }, viewport: Viewport): boolean {
    const pixels = positionPixels(this, viewport)
    if (!pixels) return false
    return point.x >= pixels.left && point.x <= pixels.left + pixels.width && point.y >= Math.min(pixels.stop.y, pixels.target.y, pixels.entry.y) && point.y <= Math.max(pixels.stop.y, pixels.target.y, pixels.entry.y)
  }
  clone(newId: string): IDrawing { return new ResizableShortPosition(newId, [...this.anchors], { ...this.style }, { ...this.positionOptions }) }
}

export function createDrawing(
  tool: ActiveDrawingTool,
  id: string,
  anchors: Anchor[],
  accountSize: number,
  quantity: number,
): IDrawing {
  if (tool === 'horizontal-line') {
    return keepPriceScaleStable(new VisibleHorizontalLine(id, anchors, { ...lineStyle, lineColor: '#e2a33d' }, { showPrice: true, showLabel: false }))
  }
  if (tool === 'trend-line') return keepPriceScaleStable(new TrendLine(id, anchors, lineStyle, { showPriceChange: true, showPercentChange: true }))
  if (tool === 'parallel-channel') return keepPriceScaleStable(new ParallelChannel(id, anchors, lineStyle, { filled: false, showMiddleLine: false, extendLines: false }))
  // Keep the hit area filled so the whole rectangle can be dragged from its
  // interior, while the transparent fill keeps the candles unobstructed.
  if (tool === 'rectangle') return keepPriceScaleStable(new Rectangle(id, anchors, { ...lineStyle, fillColor: semiTransparentRectangleFill, fillOpacity: 0.14 }, { filled: true, showDimensions: true }))

  const options = {
    showPrices: true,
    showPercentage: true,
    showRiskReward: true,
    showPnL: true,
    quantity: Math.max(quantity, 0.00000001),
    accountSize: Math.max(accountSize, 0.00000001),
  }
  return keepPriceScaleStable(tool === 'long-position'
    ? new ResizableLongPosition(id, anchors, positionStyle('#2a9d8f'), options)
    : new ResizableShortPosition(id, anchors, positionStyle('#d9655c'), options))
}

export function drawingFromJSON(
  data: SerializedDrawing,
  accountSize: number,
  quantity: number,
): IDrawing | null {
  const anchors = data.anchors ?? []
  switch (data.type) {
    case 'horizontal-line':
      // Horizontal lines are defined by one price anchor, unlike two-point lines.
      return keepPriceScaleStable(new VisibleHorizontalLine(data.id, anchors.slice(0, 1), data.style, data.options))
    case 'trend-line':
      return keepPriceScaleStable(new TrendLine(data.id, anchors, data.style, data.options))
    case 'parallel-channel':
      return keepPriceScaleStable(new ParallelChannel(data.id, anchors, data.style, data.options))
    case 'rectangle':
      // Keep rectangles hollow even when they were saved with the old filled setting.
      return keepPriceScaleStable(new Rectangle(data.id, anchors, { ...data.style, fillColor: semiTransparentRectangleFill, fillOpacity: 0.14 }, { ...data.options, filled: true }))
    case 'long-position':
      return keepPriceScaleStable(new ResizableLongPosition(data.id, anchors, data.style, {
        ...data.options,
        showPrices: true,
        showPercentage: true,
        showRiskReward: true,
        showPnL: true,
        quantity: Math.max(quantity, 0.00000001),
        accountSize: Math.max(accountSize, 0.00000001),
      }))
    case 'short-position':
      return keepPriceScaleStable(new ResizableShortPosition(data.id, anchors, data.style, {
        ...data.options,
        showPrices: true,
        showPercentage: true,
        showRiskReward: true,
        showPnL: true,
        quantity: Math.max(quantity, 0.00000001),
        accountSize: Math.max(accountSize, 0.00000001),
      }))
    default:
      return null
  }
}
