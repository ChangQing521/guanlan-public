import { useEffect, useRef } from 'react'
import { AreaSeries, ColorType, LineSeries, createChart } from 'lightweight-charts'

function EquityChart({ snapshots, area = false }: { snapshots: { cursor: number; equity: number }[]; area?: boolean }) {
  const ref = useRef<HTMLDivElement>(null)
  useEffect(() => {
    if (!ref.current || !snapshots.length) return
    const chart = createChart(ref.current, { height: 230, autoSize: true, layout: { background: { type: ColorType.Solid, color: 'transparent' }, textColor: '#8195aa', fontFamily: 'IBM Plex Sans, Noto Sans SC, sans-serif' }, grid: { vertLines: { color: 'rgba(54, 76, 96, .14)' }, horzLines: { color: 'rgba(54, 76, 96, .18)' } }, rightPriceScale: { borderVisible: false }, timeScale: { borderVisible: false, timeVisible: false } })
    const series = area ? chart.addSeries(AreaSeries, { lineColor: '#20c7aa', topColor: 'rgba(32,199,170,.35)', bottomColor: 'rgba(32,199,170,.02)' }) : chart.addSeries(LineSeries, { color: '#20c7aa', lineWidth: 3, crosshairMarkerRadius: 5 })
    series.setData(snapshots.map((item, index) => ({ time: (index + 1) as any, value: item.equity })))
    chart.timeScale().fitContent()
    return () => chart.remove()
  }, [snapshots, area])
  return <div className="equity-host" ref={ref}>{!snapshots.length && <span className="chart-empty">本局没有可用净值快照</span>}</div>
}

export default EquityChart
